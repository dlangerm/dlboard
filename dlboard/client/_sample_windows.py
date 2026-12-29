"""
A run's samples on their way to the server: taken often, and logged as what each window of minutes held.

They are its system metrics, and whatever the script gives `Run.log_samples`: each in a window of its own.

The samples cross to the metrics shipping process as they are taken, in a queue of their own, and the open
window is held there: a training process killed mid-window (out of memory, above all) takes nothing with it
that was not sampled in its last moment. A shipping process whose training process is gone ships what it has
and exits (`UntilParentGone`).
"""

from __future__ import annotations

import math
import multiprocessing
import os
import threading
import time
from array import array
from collections import deque
from dataclasses import dataclass, field
from queue import Empty, Full
from typing import TYPE_CHECKING, Final, Generic, NamedTuple, TypeVar

import numpy as np
import pendulum
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from dlboard._compat import StrEnum
from dlboard._mp_context import SPAWN_CONTEXT
from dlboard.models import ExperimentId, LoggedMetrics, RunId, WindowStatistic

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from multiprocessing import Queue
    from multiprocessing.synchronize import Event as MPEvent

    from dlboard._batching import Receiver

T = TypeVar("T")
"""Pre-3.12 `TypeVar` style (the client's floor is 3.10): the kind of item a shipping process receives."""

_MOST_QUEUED: Final = 2_000
"""
How many `Samples` wait for a shipping process that is not reading (it waits between tries of a server that is
down).
"""

_HELD_SEC: Final = 1.0
"""How long a `SampleBuffer` holds samples to send together: what is lost of them if the process is killed."""

_LAST_SAMPLES_SEC: Final = 5.0
"""How long the end of a window waits for the next of the samples on their way."""

_ORPHAN_SHIPS_SEC: Final = 60.0
"""How long a shipping process whose training process is gone goes on trying the server."""

_FIRST_WINDOW_SEC: Final = 10.0
"""How long a run's first windows are, unless they are set to be shorter still."""

_WINDOW_OF_RUN: Final = 0.25
"""
How much of the time sampled so far a window may take, while that is less than its whole length: see
`SampleWindow`.
"""


def window_metrics(samples: Mapping[str, Sequence[float]]) -> dict[str, float]:
    """What a window of each metric's `samples` is logged as: their mean, under its name, and each `WindowStatistic`."""
    quantiles = [statistic.quantile for statistic in WindowStatistic]
    logged = dict[str, float]()
    for key, values in samples.items():
        logged[key] = sum(values) / len(values)
        spread: list[float] = np.quantile(values, quantiles, method="inverted_cdf").tolist()
        logged.update(
            (statistic.key_of(key), value) for statistic, value in zip(WindowStatistic, spread, strict=True)
        )
    return logged


class SampledBy(StrEnum):
    """Who takes the samples of a window: each has its own, of its own length."""

    SYSTEM = "system"
    """The run's own samplers: its system metrics."""
    SCRIPT = "script"
    """`Run.log_samples`."""


class SampleSettings(BaseSettings):
    """How `Run.log_samples` logs what it is given (`DLBOARD_SAMPLES_*`)."""

    model_config = SettingsConfigDict(env_prefix="DLBOARD_SAMPLES_", frozen=True)

    window_s: float = Field(default=300.0, ge=1.0)
    """
    Seconds of samples logged at once: their mean, their lowest and highest, and their quartiles.

    What a run logs, and a page reads, is those six values of a metric per window, however many samples there were.
    """


class Samples(NamedTuple):
    """Samples of a run's metrics taken together, or within a second of one another."""

    step: int
    at: float
    """Seconds since the epoch, when the last was taken."""
    values: Mapping[str, Sequence[float]]


class WindowEnd(NamedTuple):
    """Says that the open windows of `takers` are to be closed: their samples up to here were all sent before it."""

    takers: frozenset[SampledBy]


class SampleBuffer:
    """
    What `Run.log_samples` has been given and not sent: held for `_HELD_SEC`, as columns of numbers.

    So a training loop pays for a queue's item once a second, not on every step, and a server that is down for
    minutes costs it 8 bytes a sample meanwhile.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._began = 0.0
        self._step, self._last = 0, 0.0
        self._values: dict[str, array[float]] = {}

    def add(self, step: int, at: float, values: Mapping[str, float | None]) -> Samples | None:
        """Hold `values`, returning everything held if it is due to be sent."""
        with self._lock:
            if not self._values:
                self._began = at
            self._step, self._last = step, at
            for key, value in values.items():
                if value is not None:
                    self._values.setdefault(key, array("d")).append(value)
            return self._taken() if abs(at - self._began) >= _HELD_SEC else None

    def take(self) -> Samples | None:
        """Everything held, if anything is."""
        with self._lock:
            return self._taken()

    def _taken(self) -> Samples | None:
        values = self._values
        self._values = {}
        return Samples(self._step, self._last, values) if values else None


@dataclass(frozen=True, slots=True)
class SampleChannel:
    """The samples on their way from the training process to its metrics shipping process."""

    queue: Queue[tuple[SampledBy, Samples] | WindowEnd] = field(
        default_factory=lambda: SPAWN_CONTEXT.Queue(maxsize=_MOST_QUEUED)
    )
    ending: MPEvent = field(default_factory=SPAWN_CONTEXT.Event)
    """
    Set from `end` until the shipping process has closed the windows for it, so a flush after it waits for
    that.
    """

    def send(self, by: SampledBy, samples: Samples) -> bool:
        """Send `samples` to the window of `by`; `False` if too many are waiting, and they are dropped."""
        try:
            self.queue.put_nowait((by, samples))
        except Full:
            return False
        return True

    def end(self, takers: frozenset[SampledBy]) -> None:
        """Have the next flush close the open windows of `of`, with every sample sent before this."""
        self.ending.set()
        try:
            self.queue.put_nowait(WindowEnd(takers))
        except Full:  # `_LAST_SAMPLES_SEC` after the last of them, every window is closed anyway
            return

    def let_go(self) -> None:
        """Let go of the queue, without waiting on what it still held."""
        self.queue.cancel_join_thread()
        self.queue.close()


@dataclass(slots=True)
class SampleWindow:
    """
    The samples of the open window, which starts at its first, and is `window_s` seconds long once the run is old.

    Until then it is a quarter of what was sampled before it, and never under ten seconds, so that a run of a
    minute has a few points and one of five a dozen, not one. A run is there after four windows' time, and has
    logged some 15 values of each metric more than it would have, however long it goes on.
    """

    window_s: float
    experiment_id: ExperimentId
    run_id: RunId
    _began: float = field(default=0.0, init=False)
    _length: float = field(default=0.0, init=False)
    _covered: float = field(default=0.0, init=False)
    """
    How many seconds the windows closed so far spanned, which a clock set back or forward does not change.
    """
    _step: int = field(default=0, init=False)
    _last: float = field(default=0.0, init=False)
    _values: dict[str, array[float]] = field(default_factory=dict, init=False)

    def add(self, samples: Samples) -> LoggedMetrics | None:
        """Take `samples` in, returning the window it closes: one a window's length older, by the samples' own clock."""
        # `abs`: a clock set back must not hold a window open for as long as it was set back by.
        closed = None
        if self._values and abs(samples.at - self._began) >= self._length:
            closed = self.close()
            self._covered += self._length
        if not self._values:
            self._began = samples.at
            self._length = min(self.window_s, max(_FIRST_WINDOW_SEC, _WINDOW_OF_RUN * self._covered))
        self._step, self._last = samples.step, samples.at
        for key, taken in samples.values.items():
            if readings := array("d", filter(math.isfinite, taken)):  # NaN is a reading there was none of
                self._values.setdefault(key, array("d")).extend(readings)
        return closed

    def close(self) -> LoggedMetrics | None:
        """
        What the window is logged as, if it has a sample, leaving it empty (`window_metrics`).

        It is at the step and time of its last sample: a run that logs once an epoch logs an epoch's windows
        at one step, and a band of every value puts them together.
        """
        if not self._values:
            return None
        values = self._values
        self._values = {}
        return LoggedMetrics(
            metrics=window_metrics(values),
            step=self._step,
            experiment_id=self.experiment_id,
            run_id=self.run_id,
            timestamp_utc=pendulum.from_timestamp(self._last),
        )


def _parent_is_gone() -> bool:
    """
    Whether the process that started this one has ended without ending it, as a killed one does.

    By the parent's id, which changes as the system adopts an orphan. Where it does not (Windows), by the
    parent itself, which elsewhere would seem alive for as long as any process it had forked (a data loader's
    worker) is.
    """
    parent = multiprocessing.parent_process()
    return parent is not None and (os.getppid() != parent.pid or not parent.is_alive())


@dataclass(slots=True)
class UntilParentGone(Generic[T]):
    """
    A shipping process's queue, for `ship_batches`, that ends once the training process is gone.

    A daemon is stopped by its parent's exit, not by its being killed: then, with the queue empty, this asks
    for a last flush and once that is `flushed`, or `_ORPHAN_SHIPS_SEC` later, says the queue is closed, which
    ends `ship_batches`.
    """

    queue: Receiver[T | None]
    flushed: MPEvent
    _until: float | None = field(default=None, init=False)

    @property
    def orphaned(self) -> bool:
        """Whether the last flush is asked for."""
        return self._until is not None

    def get(self, block: bool = True, timeout: float | None = None) -> T | None:  # noqa: FBT001, FBT002 -- `Queue.get`'s
        """The next item, or `None` for a flush; `OSError` when it is over."""
        if self._until is not None and (self.flushed.is_set() or time.monotonic() > self._until):
            msg = "the training process is gone"
            raise OSError(msg)
        try:
            return self.queue.get(block, timeout)
        except Empty:
            if self._until is not None or not _parent_is_gone():
                raise
        self.flushed.clear()
        self._until = time.monotonic() + _ORPHAN_SHIPS_SEC
        return None


@dataclass(slots=True)
class WithSamples:
    """The metrics queue, for `ship_batches`, with each window of the `channel`'s samples put in as it closes."""

    queue: UntilParentGone[LoggedMetrics]
    channel: SampleChannel
    windows: Mapping[SampledBy, SampleWindow]
    _ready: deque[LoggedMetrics | None] = field(default_factory=deque, init=False)

    def get(self, block: bool = True, timeout: float | None = None) -> LoggedMetrics | None:  # noqa: FBT001, FBT002 -- `Queue.get`'s
        """The next closed window, or whatever is next in the queue: a flush comes after the windows that end with it."""
        self._take_in(0.0)
        if not self._ready:
            item = self.queue.get(block, timeout)
            ending = self.channel.ending.is_set()
            if item is not None or not (ending or self.queue.orphaned):
                return item
            self._take_in(_LAST_SAMPLES_SEC if ending else 0.0)
            # Every window at the end of all, and where which are to end was not heard: else each goes on
            # until its own end.
            if self.queue.orphaned or self.channel.ending.is_set():
                self._close(self.windows)
                self.channel.ending.clear()
            self._ready.append(None)
        return self._ready.popleft()

    def _take_in(self, wait_sec: float) -> None:
        """Take in the samples that have come, waiting up to `wait_sec` for each, until their end if it has."""
        try:
            while not isinstance(sent := self.channel.queue.get(timeout=wait_sec), WindowEnd):
                by, samples = sent
                self._log(self.windows[by].add(samples))
        except Empty:
            pass
        else:
            self._close(sent.takers)
            self.channel.ending.clear()

    def _close(self, windows: Iterable[SampledBy]) -> None:
        for by in windows:
            self._log(self.windows[by].close())

    def _log(self, closed: LoggedMetrics | None) -> None:
        if closed is not None:
            self._ready.append(closed)
