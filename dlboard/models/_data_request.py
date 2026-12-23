"""`DataRequest`: everything a chart reads, which is what its panel fetches for it."""

from __future__ import annotations

import bisect
import dataclasses
import typing

from dlboard._compat import StrEnum
from dlboard.models._data_store import StepRange
from dlboard.models._key_patterns import KeyPatterns
from dlboard.models._metric import MetricReductions

if typing.TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from dlboard.models._panel_frame import SampleSpreadRequest, SeriesBandRequest

EVERY_KEY: typing.Final = frozenset({"*"})
"""As a request's patterns: every key of that kind, however many were logged (see `KeyPatterns.everything`)."""

EVERY_STEP: typing.Final = MetricReductions()
"""Every metric read whole, a row per step: what a chart that draws its series reads."""


class WindowAt(StrEnum):
    """Which of the steps a key logged a window reads the artifacts of."""

    FIRST = "first"
    """The first `steps` steps any run logged: where a slider starts. The chart reads the next as it moves past them."""
    LATEST = "latest"
    """Each run's latest step."""
    EARLIEST = "earliest"
    """Each run's earliest step: its own, where `FIRST` is of the steps any run logged."""
    THINNED = "thinned"
    """About `steps` of each run's steps: every 2nd, 4th, ... one from its first, and always its latest (`thinned`)."""


def thinned(steps: list[int], most: int) -> list[int]:
    """
    About `most` of `steps` (sorted): every `stride`-th from the first, and always the last.

    `stride` is the least power of two that fits, so the steps kept stay put as a run logs more, until it doubles,
    rather than shifting at every refresh (as `fetch_histograms` thins).
    """
    stride = 1
    while -(-len(steps) // stride) > most:
        stride *= 2
    kept = steps[::stride]
    return kept if kept[-1] == steps[-1] else [*kept, steps[-1]]


def opening_span(logged: Iterable[int], steps: int) -> StepRange | None:
    """The first `steps` of the steps `logged` (any run's), as a range: where a slider starts (`WindowAt.FIRST`)."""
    every = sorted(set(logged))
    return StepRange(every[0], every[min(steps, len(every)) - 1]) if every else None


def steps_around(logged: Mapping[int, Sequence[int]], span: StepRange) -> dict[int, set[int]]:
    """
    The steps of each run of `logged` (in order, by run) whose artifact a slider anywhere in `span` shows.

    A run shows its latest step at or before the slider, or its first while it has none: so its own steps in `span`, and
    the one it shows at the start of it, which a run that logs less often than the others has before `span`.
    """
    around: dict[int, set[int]] = {}
    for run, steps in logged.items():
        if steps:
            after = bisect.bisect_right(steps, span.first)
            within = steps[after : bisect.bisect_right(steps, span.last)]
            around[run] = {steps[after - 1] if after else steps[0], *within}
    return around


@dataclasses.dataclass(frozen=True)
class ArtifactWindow:
    """
    The artifacts under `key`, `with_keys` and `with_prefixes`, read at only some of the steps `key` logged (`at`).

    For a chart whose read would otherwise grow with the steps logged (an image chart's slider, a Plotly template's
    data): its panel lists every step `key` logged, by run, without their artifacts, and reads the artifacts of the
    window's steps alone. A step is two numbers, not an artifact. A window at each run's first or latest step (`at_an_end`)
    needs only those two found.
    """

    key: str
    steps: int
    at: WindowAt = WindowAt.FIRST
    with_keys: frozenset[str] = frozenset()
    """Other keys read at the window's steps (an image's layers)."""
    with_prefixes: frozenset[str] = frozenset()
    """Keys starting with these, read at the window's steps (the overlays logged over an image)."""

    @property
    def at_an_end(self) -> bool:
        """Whether a run's first and last step are all the window needs of the steps logged."""
        return self.at in {WindowAt.LATEST, WindowAt.EARLIEST}

    def selected(self, logged: dict[int, list[int]]) -> dict[int, set[int]]:
        """The steps of each run the window reads, of the ones each `logged` (in order, by run)."""
        match self.at:
            case WindowAt.FIRST:
                span = opening_span((step for steps in logged.values() for step in steps), self.steps)
                return steps_around(logged, span) if span is not None else {}
            case WindowAt.LATEST:
                return {run: {steps[-1]} for run, steps in logged.items() if steps}
            case WindowAt.EARLIEST:
                return {run: {steps[0]} for run, steps in logged.items() if steps}
            case WindowAt.THINNED:
                return {run: set(thinned(steps, self.steps)) for run, steps in logged.items() if steps}


class ArtifactReading(StrEnum):
    """How much of the artifacts a chart asks for it is handed."""

    EVERY = "every"
    """Every one, at the step it was logged at."""
    LATEST = "latest"
    """
    Each run's latest under each key, with what else asked for was logged at its step (its overlays): for a chart that shows
    a run's file, not its history.
    """
    LISTED = "listed"
    """
    Every one, as a `ListedArtifact` in one column (`artifact_list_column`): only what orders, filters and links it, for a
    chart of every file a run logged that shows a page of them.
    """


@dataclasses.dataclass(frozen=True)
class DataRequest:
    """
    Everything a chart reads, from its settings: what its panel fetches for it, and all the chart is handed.

    A chart asks for nothing it does not draw, so its panel reads no more than the charts on screen need. A kind of data
    it leaves out is not read for it at all. Names and patterns are apart because a name is literal: a metric called
    `top#1` is that metric, not a pattern over digits.
    """

    metrics: frozenset[str] = frozenset()
    """The metrics drawn, by name: `loss`, and `step` or `timestamp_utc` for an x-axis."""

    metric_patterns: frozenset[str] = frozenset()
    """
    The metrics drawn, by pattern (`layer_*/grad_norm`, see `KeyPatterns`), matched against the names logged when the
    panel is drawn, so metrics logged later are included; `EVERY_KEY` for every metric.

    A pattern over thousands of metrics must not read their whole history (a column for each metric and a row for each
    step): read their last value (`reductions`) or their spread (`series`).
    """

    reductions: MetricReductions = EVERY_STEP
    """
    How much of each metric the chart draws from: every step by default, or a row per run (`LATEST`, `FIRST`, `MIN`,
    `MAX`, `MEAN`) for a chart that shows where each run ended up or a summary of its series. That row is what keeps such
    a chart's cost from growing with training.
    """

    hparams: frozenset[str] = frozenset()
    """The hyperparameters drawn, by name. One small row per run, however many."""

    hparam_patterns: frozenset[str] = frozenset()
    """The hyperparameters drawn, by pattern; `EVERY_KEY` for every one."""

    artifacts: frozenset[str] = frozenset()
    """The artifact keys drawn, by name."""

    artifact_prefixes: frozenset[str] = frozenset()
    """
    Every artifact whose key starts with one of these, including ones logged later: for a chart that lists a family
    (`checkpoints/`) rather than named keys. A prefix is literal: a `*` or `#` in it is part of the key.
    """

    artifact_reading: ArtifactReading = ArtifactReading.EVERY
    """How much of the artifacts asked for the chart is handed. A chart with `artifact_windows` reads through them instead."""

    histograms: frozenset[str] = frozenset()
    """
    The logged histogram keys drawn. There is no "every histogram": a histogram is the most expensive thing a panel
    reads, so a chart names the ones it draws.
    The newest runs that logged one are read, as many as the viewer's page of charts holds (`RenderContext.page_size`);
    `histogram_logged_column` marks the rest.
    """

    series: frozenset[SeriesBandRequest] = frozenset()
    """The spreads of many metrics' values the chart draws (`SeriesBandRequest`), read in place of the metrics."""

    spreads: frozenset[SampleSpreadRequest] = frozenset()
    """The spreads of a few metrics' own samples the chart draws (`SampleSpreadRequest`), read in place of the metrics."""

    artifact_windows: frozenset[ArtifactWindow] = frozenset()
    """
    Read the artifacts asked for at only some steps, through these windows (`ArtifactWindow`), and every step each
    window's key logged; none reads them at every step. A chart with windows reads its artifacts through them alone.
    """

    run_context: bool = False
    """
    What produced each run (`RunContext`: its commit, command, machine and packages), under `RUN_CONTEXT_COLUMN`. One
    row per run, read for the runs drawn alone: a context lists every installed package.
    """

    @property
    def every_metric(self) -> bool:
        """Whether the chart draws every metric logged: the read that grows with the experiment."""
        return KeyPatterns(tuple(self.metric_patterns)).everything

    def draws_metric(self, key: str) -> bool:
        """Whether the metric called `key` is one the chart draws, by name or by pattern."""
        return key in self.metrics or KeyPatterns(tuple(self.metric_patterns)).matches(key)
