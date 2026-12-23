"""A run's samples, its system metrics' and its script's, taken often and logged a window at a time: what a window says, and what a killed run keeps."""

from __future__ import annotations

import itertools
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pendulum
import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import TypeAdapter

from dlboard._telemetry.system import SystemMetricsSettings
from dlboard.client import _sample_windows, run
from dlboard.client._sample_windows import (
    SampleBuffer,
    SampleChannel,
    SampledBy,
    Samples,
    SampleWindow,
    UntilParentGone,
    WithSamples,
)
from dlboard.models import LoggedMetrics, SampleSummary

if TYPE_CHECKING:
    from collections.abc import Iterator

_KEY = "system/cpu.utilization"


def _window(window_s: float = 60.0) -> SampleWindow:
    return SampleWindow(window_s, experiment_id=2, run_id=99)


def _sample(at: float, value: float = 1.0, step: int = 0) -> Samples:
    return Samples(step, at, {_KEY: [value]})


@given(st.lists(st.floats(0.1, 200.0), min_size=1, max_size=60), st.floats(1.0, 300.0))
def test_every_sample_is_in_one_window_and_none_spans_more_than_its_length(
    gaps: list[float], window_s: float
) -> None:
    """How many windows a run logs is how long it ran, not how often it sampled."""
    window = _window(window_s)
    at = [sum(gaps[: i + 1]) for i in range(len(gaps))]

    closed = [window.add(_sample(moment, step=i)) for i, moment in enumerate(at)]
    logged = [metrics for metrics in [*closed, window.close()] if metrics is not None]

    # Each is at the step of its last sample, so the steps say which samples each held.
    lasts = [metrics.step for metrics in logged]
    firsts = [0, *(last + 1 for last in lasts[:-1])]
    held = [sum(m.summaries[_KEY].counts) for m in logged]
    assert held == [last - first + 1 for first, last in zip(firsts, lasts, strict=True)]
    assert lasts[-1] == len(gaps) - 1
    assert all(at[last] - at[first] < window_s for first, last in zip(firsts, lasts, strict=True))
    assert window.close() is None


def test_a_window_is_logged_as_the_mean_of_its_samples_with_their_summary_beside_it() -> None:
    window = _window()
    window.add(Samples(3, 1_000.0, {_KEY: [0.0], "system/gone": [5.0], "system/unread": [math.nan]}))
    window.add(Samples(7, 1_020.0, {_KEY: [0.5, math.inf, 1.0]}))

    assert window.close() == LoggedMetrics(
        metrics={_KEY: 0.5, "system/gone": 5.0},
        summaries={
            _KEY: SampleSummary(values=[0.0, 0.5, 1.0], counts=[1, 1, 1]),
            "system/gone": SampleSummary(values=[5.0], counts=[1]),
        },
        step=7,
        experiment_id=2,
        run_id=99,
        timestamp_utc=pendulum.from_timestamp(1_020.0),
    )


def test_a_clock_set_back_does_not_hold_a_window_open() -> None:
    window = _window(60.0)
    window.add(_sample(10_000.0))

    assert window.add(_sample(100.0)) is not None


def _channel() -> SampleChannel:
    """A channel within the test's process: the same methods as a `multiprocessing` one's."""
    return SampleChannel(
        queue.Queue(),  # pyrefly: ignore [bad-argument-type]
        threading.Event(),  # pyrefly: ignore [bad-argument-type]
    )


def _receiver(items: queue.Queue[LoggedMetrics | None], channel: SampleChannel) -> WithSamples:
    flushed: Any = threading.Event()
    return WithSamples(UntilParentGone(items, flushed), channel, {by: _window() for by in SampledBy})


def _logged(step: int) -> LoggedMetrics:
    return LoggedMetrics(
        metrics={"loss": 1.0}, step=step, experiment_id=2, run_id=99, timestamp_utc=pendulum.now()
    )


def test_a_flush_ships_the_windows_closed_and_leaves_the_open_one_until_the_samples_end() -> None:
    """A run flushed in the middle of a window (every epoch, say) does not cut its windows short."""
    items: queue.Queue[LoggedMetrics | None] = queue.Queue()
    channel = _channel()
    receiver = _receiver(items, channel)
    for at in (0.0, 30.0, 61.0, 62.0):
        channel.send(SampledBy.SYSTEM, _sample(at))
    items.put(_logged(5))
    items.put(None)

    flushed = [receiver.get(timeout=0) for _ in range(3)]

    assert [None if item is None else set(item.metrics) for item in flushed] == [{_KEY}, {"loss"}, None]
    with pytest.raises(queue.Empty):
        receiver.get(timeout=0)

    channel.end(frozenset({SampledBy.SYSTEM}))
    items.put(None)

    last = receiver.get(timeout=0)
    assert last is not None
    assert last.summaries[_KEY].counts == [2]
    assert receiver.get(timeout=0) is None
    # The run goes on after that (a test stage after a fit), and a flush of it waits for no more samples.
    items.put(None)
    assert receiver.get(timeout=0) is None


def test_the_scripts_window_is_closed_apart_from_the_systems() -> None:
    items: queue.Queue[LoggedMetrics | None] = queue.Queue()
    channel = _channel()
    receiver = _receiver(items, channel)
    channel.send(SampledBy.SYSTEM, _sample(0.0))
    channel.send(SampledBy.SCRIPT, Samples(3, 1.0, {"loss": [4.0, 2.0]}))
    channel.end(frozenset({SampledBy.SCRIPT}))
    items.put(None)

    window = receiver.get(timeout=0)

    assert window is not None
    assert (window.step, window.metrics) == (3, {"loss": 3.0})
    assert receiver.get(timeout=0) is None
    with pytest.raises(queue.Empty):
        receiver.get(timeout=0)


@given(
    st.lists(
        st.tuples(st.floats(0.0, 0.7), st.dictionaries(st.sampled_from("ab"), st.integers(0, 9).map(float))),
        max_size=30,
    )
)
def test_a_buffer_sends_every_sample_once_in_order_about_once_a_second(
    taken: list[tuple[float, dict[str, float]]],
) -> None:
    buffer = SampleBuffer()
    at, sent, moments = 100.0, list[Samples](), list[float]()
    for step, (gap, values) in enumerate(taken):
        at += gap
        moments.append(at)
        if (due := buffer.add(step, at, values)) is not None:
            sent.append(due)

    assert all(later.at - earlier.at > 1.0 for earlier, later in itertools.pairwise(sent))
    assert all(due.at == moments[due.step] for due in sent)
    everything = [*sent, *([last] if (last := buffer.take()) is not None else [])]
    for key in "ab":
        assert [value for due in everything for value in due.values.get(key, [])] == [
            values[key] for _, values in taken if key in values
        ]
    assert buffer.take() is None


def test_samples_nothing_takes_in_are_dropped_not_waited_for(monkeypatch: pytest.MonkeyPatch) -> None:
    """A shipping process waiting out a server that is down must not hold up the sampler, nor the run's end."""
    monkeypatch.setattr(_sample_windows, "_LAST_SAMPLES_SEC", 0.01)
    small: Any = queue.Queue(maxsize=2)
    ending: Any = threading.Event()
    channel = SampleChannel(small, ending)
    items: queue.Queue[LoggedMetrics | None] = queue.Queue()

    for at in range(5):
        channel.send(SampledBy.SYSTEM, _sample(float(at)))
    channel.end(frozenset({SampledBy.SYSTEM}))
    items.put(None)

    receiver = _receiver(items, channel)
    window = receiver.get(timeout=0)
    assert window is not None
    assert window.summaries[_KEY].counts == [2]
    assert receiver.get(timeout=0) is None


_TRAINING = """
import os, signal, sys, time
from pathlib import Path

if __name__ == "__main__":
    from dlboard._telemetry.system import SystemMetricsSettings
    from dlboard.client import run as dlboard

    folder, killed = sys.argv[1], sys.argv[2] == "killed"
    sampling = SystemMetricsSettings(enabled=True, interval_s=0.1, window_s=3600)
    settings = dlboard.RunSettings(system_metrics=sampling)
    run = dlboard.init("p", server_url=f"file://{folder}", settings=settings)
    run.log_metrics({"loss": 1.0}, step=7)
    shipping = (run._shipping.metrics.worker, run._shipping.artifacts.worker)
    Path(folder, "pids").write_text(" ".join(str(worker.process.pid) for worker in shipping))
    time.sleep(1.5)
    if killed:
        if os.fork() == 0:  # a data loader's worker, say: it outlives the training, holding every pipe it had open
            time.sleep(10)
            os._exit(0)
        os.kill(os.getpid(), signal.SIGKILL)
    run.finish()
"""


def _alive(pid: int) -> bool:
    try:
        return "Z" not in Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except FileNotFoundError:
        return False


def _values(folder: Path) -> Iterator[LoggedMetrics]:
    """Everything the run's processes wrote to its folder as metrics."""
    for segment in folder.rglob("*.jsonl"):
        for line in segment.read_text().splitlines():
            call: dict[str, Any] = json.loads(line)
            if call["call"] == "metrics":
                yield from TypeAdapter(list[LoggedMetrics]).validate_python(call["body"])


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
@pytest.mark.parametrize("ended", ["finished", "killed"])
def test_a_run_keeps_its_open_window_however_its_training_process_ended(tmp_path: Path, ended: str) -> None:
    """
    Killed for its memory, above all: what the memory was up to then is what its system metrics are for.

    And its shipping processes end with it: a daemon is stopped by its parent's exit, which a killed one never gets to.
    """
    script = tmp_path / "train.py"
    script.write_text(_TRAINING)
    folder = tmp_path / "runs"

    subprocess.run(
        [sys.executable, str(script), str(folder), ended],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[3])},
        timeout=60,
        check=False,
    )
    shipping = [int(pid) for pid in (folder / "pids").read_text().split()]
    deadline = time.monotonic() + 40
    while any(map(_alive, shipping)) and time.monotonic() < deadline:
        time.sleep(0.1)

    assert not [pid for pid in shipping if _alive(pid)]
    (window,) = [metrics for metrics in _values(folder) if metrics.summaries]
    assert window.step == 7
    assert sum(window.summaries["system/dlboard.metrics.queue_depth"].counts) >= 5


@pytest.mark.filterwarnings("ignore:dlboard's logging worker processes took")  # on a busy machine
def test_a_script_logs_each_window_of_its_samples_as_one_value_without_any_system_metrics(
    tmp_path: Path,
) -> None:
    """Through its own shipping process: every sample is in a window, and a flush ships the one that is open."""
    settings = run.RunSettings(system_metrics=SystemMetricsSettings(enabled=False))
    logging = run.init("p", server_url=f"file://{tmp_path}", settings=settings)
    for step in range(500):
        logging.log_samples({"loss": float(step)}, step)
    assert logging.unflushed
    assert logging.flush()
    logging.log_samples({"loss": 7.0}, 500)
    with pytest.raises(ValueError, match="reserved"):
        logging.log_samples({"step": 1.0}, 501)
    logging.finish()

    first, last = _values(tmp_path)
    assert (first.step, first.metrics) == (499, {"loss": 249.5})
    held = first.summaries["loss"]
    assert (held.values[0], held.values[-1], sum(held.counts)) == (0.0, 499.0, 500)
    assert (last.step, last.summaries) == (500, {"loss": SampleSummary(values=[7.0], counts=[1])})
