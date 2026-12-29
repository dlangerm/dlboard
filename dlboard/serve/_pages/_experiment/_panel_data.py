"""
A panel's data: what the page fetches for the charts on screen, and the fingerprint that says when it changed.

No Dash. The callbacks fetch the `PanelFrames` of the panels on screen here and hand them to the views, which
never see a store. The live poll compares `chart_stamps` to decide which charts to read again, and of those
the `chart_data_fingerprint`s to decide which to redraw.
"""

from __future__ import annotations

import functools
import hashlib
import itertools
import json
import time
import typing
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import pandas as pd
from pydantic import BaseModel, PositiveInt, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from structlog.stdlib import get_logger

from dlboard import models
from dlboard._telemetry import Attributes, attribute
from dlboard._telemetry.traces import SpanKind, TraceKey, span
from dlboard.serve import telemetry
from dlboard.serve._artifact_frame import build_artifacts_dataframe
from dlboard.serve._backend._metric_frame import MetricFrame
from dlboard.serve._backend._series_marks import SeriesKind
from dlboard.serve._pages._dataframe_helpers import experiment_display_name, run_display_name
from dlboard.serve._pages._experiment._paging import visible_chart_indexes
from dlboard.serve._pages._experiment._shown_runs import page_scope

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence

    from dlboard.models import DataStore
    from dlboard.serve._backend._series_marks import FamilyMark, SeriesMark
    from dlboard.serve._pages._experiment._page_model import BasicExperimentPage
    from dlboard.serve._pages._experiment._paging import Paging
    from dlboard.serve._pages._experiment._shown_runs import RunScope

_log = get_logger(__name__)

_ROW_KEY: typing.Final = [models.MetricColumn.RUN_ID, models.MetricColumn.STEP]
"""What identifies a row of a panel's dataframe: the run and the step."""


class HistogramFetchSettings(BaseSettings):
    """`DLBOARD_*` environment variables bounding what a panel reads of its histograms."""

    model_config = SettingsConfigDict(env_prefix="DLBOARD_")

    max_histogram_steps: PositiveInt = 256
    """
    Steps per run and key a panel fetches of a histogram, however many were logged.

    What bounds a histogram chart's cost: it draws at most this many columns per run. A run that logged more is
    thinned in the database to every 2ⁿ-th step from its first (keeping its latest too), so the steps shown stay put
    as it trains. Raise it for a finer picture of a long run, at the cost of reading and drawing that much more;
    lower it to make a panel of many histograms cheaper.
    """


class HistoryLimitSettings(BaseSettings):
    """`DLBOARD_*` environment variables bounding how many metrics' whole history one chart draws."""

    model_config = SettingsConfigDict(env_prefix="DLBOARD_")

    wide_history_metrics: PositiveInt = 200
    """A chart that draws every step of more metrics than this (a pattern over a family of them) says so, with how many."""
    max_history_metrics: PositiveInt = 5000
    """
    A chart that would draw every step of more metrics than this is not drawn, and their history not read: it says to
    show their last value or their spread instead. No line or table can usefully draw that many series.
    """


@dataclass(frozen=True)
class WideHistory:
    """A chart that draws every step of many metrics: how many, and whether that was too many to read at all."""

    metrics: int
    refused: bool


def _history_width(request: models.DataRequest, known_keys: Collection[str]) -> int:
    """How many metrics' every step `request` reads: none for one of every metric, which says so on its own."""
    columns = _metric_columns(request, known_keys) or set()
    every_step = (models.MetricReduction.HISTORY, models.MetricReduction.NEWEST_RUNS)
    return sum(
        column not in models.MetricColumn and request.reductions.of(column) in every_step
        for column in columns
    )


class PanelRead(StrEnum):
    """What one of a panel's reads from the store is for: how its span and its `_READS` series are told apart."""

    KEY_NAMES = "key_names"
    SERIES_MARKS = "series_marks"
    METRICS = "metrics"
    ARTIFACTS = "artifacts"
    ARTIFACT_STEPS = "artifact_steps"
    HYPERPARAMS = "hyperparams"
    HISTOGRAMS = "histograms"
    SERIES_BANDS = "series_bands"
    RUN_CONTEXTS = "run_contexts"
    RUN_NAMES = "run_names"


@dataclass(frozen=True, slots=True)
class _Read(Attributes):
    kind: PanelRead = attribute(telemetry.AttributeKey.PANEL_READ)


@dataclass(frozen=True, slots=True)
class _MetricRead(_Read):
    reduction: models.MetricReduction = attribute(TraceKey.METRIC_REDUCTION)
    unscoped: bool = attribute(TraceKey.UNSCOPED)
    """Whether it read every metric (a chart that names none, `_unscoped_fetch_badge`): what grows with the experiment."""


_READS = telemetry.Histogram[_Read](
    "dlboard.panel.read.duration",
    telemetry.Unit.SECONDS,
    "How long one of a panel's reads from the store took, building its dataframe included.",
)


def _read[T](read: _Read, fetch: Callable[[], T]) -> T:
    """Run one of a panel's reads in a span of its own, and time it by its kind."""
    started = time.perf_counter()
    with span("dlboard.panel.read", SpanKind.INTERNAL, read):
        result = fetch()
    _READS.record(time.perf_counter() - started, _Read(read.kind))
    return result


@dataclass
class ExperimentReads:
    """
    What a page reads of an experiment once, whichever of its panels asks first: the metrics it logged, its runs' names.

    Neither depends on the panel, so a page of six panels over thirty experiments reads each once, not six times (#505).
    Made for one request, and dropped with it: nothing is ever served from it after the request that read it.
    """

    store: DataStore[...]
    page_size: int
    """
    How many runs a chart with a plot for each draws at once (`RenderContext.page_size`): the newest that many
    are read. The viewer's, so it has no default to fall back on unnoticed.
    """
    _keys: dict[models.ExperimentId, list[str]] = field(default_factory=dict)
    _names: dict[tuple[models.ExperimentId, frozenset[models.RunId] | None], pd.DataFrame] = field(
        default_factory=dict
    )

    def metric_keys(self, experiment_id: models.ExperimentId) -> list[str]:
        """The names of the metrics logged to the experiment."""
        if experiment_id not in self._keys:
            self._keys[experiment_id] = _read(
                _Read(PanelRead.KEY_NAMES), lambda: self.store.summarize_metric_keys(experiment_id)
            )
        return self._keys[experiment_id]

    def run_names(
        self, experiment_id: models.ExperimentId, run_ids: frozenset[models.RunId] | None
    ) -> pd.DataFrame:
        """Each of `run_ids` (every run, if `None`) of the experiment, by its id: its name and its experiment."""
        key = (experiment_id, run_ids)
        if key not in self._names:
            self._names[key] = _read(
                _Read(PanelRead.RUN_NAMES),
                lambda: pd.DataFrame.from_records(
                    [
                        {
                            "run_id": run.id,
                            models.RUN_NAME_COLUMN: run_display_name(run),
                            models.EXPERIMENT_COLUMN: run.experiment_id,
                        }
                        for run in self.store.get_runs(experiment_id, limit=None, run_ids=run_ids)
                    ]
                ),
            )
        return self._names[key]


class ChartFrames(typing.Protocol):
    """Where a panel's charts get the frames they are drawn from."""

    def for_chart(self, chart: models.ChartInstance[Any, Any]) -> pd.DataFrame:
        """The frame `chart` is drawn from."""
        ...

    def wide_history(self, chart: models.ChartInstance[Any, Any]) -> WideHistory | None:
        """How many metrics' every step `chart` draws, if more than the page lets pass without saying so."""
        ...

    def stamp(self, chart: models.ChartInstance[Any, Any]) -> str:
        """What `chart_stamps` said of `chart` just before its frame was read."""
        ...


@dataclass(frozen=True)
class PanelData:
    """
    What a panel read for its charts, kept by kind, so that each chart is drawn from what it asked for and nothing else.

    Read once for the whole panel (`fetch_panel_data`), not once per chart: what several charts ask for alike is read
    once. A metric two charts read differently (one its mean, the other its series) is read both ways, so neither
    reads more than it draws.
    """

    metrics: Mapping[models.MetricReduction, MetricFrame]
    artifacts: pd.DataFrame
    hparams: pd.DataFrame
    histograms: pd.DataFrame
    series: Mapping[str, pd.DataFrame]
    """By `SeriesBandRequest.column`."""
    run_names: pd.DataFrame
    latest_artifacts: pd.DataFrame = field(default_factory=pd.DataFrame)
    """The artifacts of the charts that show a run's latest alone (`DataRequest.latest_artifacts`)."""
    wide: Mapping[models.DataRequest, WideHistory] = field(default_factory=dict)
    """The charts that draw every step of many metrics, by what they ask for; a refused one's were not read."""
    windows: Mapping[models.ArtifactWindow, pd.DataFrame] = field(default_factory=dict)
    """
    The artifacts of the charts that read a window of them (`ArtifactWindow`), by window: a row for each step its key
    logged (`models.artifact_logged_column`), with the artifacts of the window's steps alone.
    """
    contexts: pd.DataFrame = field(default_factory=pd.DataFrame)
    """What produced each run read, a row per run with one (`models.RUN_CONTEXT_COLUMN`), for the charts that ask for it."""
    stamps: Mapping[str, str] = field(default_factory=dict)
    """What `chart_stamps` said of the panel's charts just before any of this was read."""

    @classmethod
    def stacked(cls, parts: Sequence[PanelData]) -> PanelData:
        """
        One panel's data of runs of several experiments: the rows of each `part`, which are of different runs.

        A column one has and another lacks is blank in the other's rows, as a metric only some experiments log is.
        A chart that draws too many metrics' history in any part is refused for the whole.
        """

        def stack(frames: Iterable[pd.DataFrame]) -> pd.DataFrame:
            present = [frame for frame in frames if not frame.empty]
            return pd.concat(present, ignore_index=True) if present else pd.DataFrame()

        def widest(request: models.DataRequest) -> WideHistory:
            seen = [part.wide[request] for part in parts if request in part.wide]
            return WideHistory(max(w.metrics for w in seen), refused=any(w.refused for w in seen))

        return cls(
            metrics={
                reduction: MetricFrame.stacked(
                    part.metrics[reduction] for part in parts if reduction in part.metrics
                )
                for reduction in {reduction for part in parts for reduction in part.metrics}
            },
            artifacts=stack(part.artifacts for part in parts),
            latest_artifacts=stack(part.latest_artifacts for part in parts),
            hparams=stack(part.hparams for part in parts),
            histograms=stack(part.histograms for part in parts),
            series={
                column: stack(part.series[column] for part in parts if column in part.series)
                for column in {column for part in parts for column in part.series}
            },
            run_names=stack(part.run_names for part in parts),
            wide={
                request: widest(request) for request in {request for part in parts for request in part.wide}
            },
            windows={
                window: stack(part.windows[window] for part in parts if window in part.windows)
                for window in {window for part in parts for window in part.windows}
            },
            contexts=stack(part.contexts for part in parts),
        )

    def wide_history(self, chart: models.ChartInstance[Any, Any]) -> WideHistory | None:
        """How many metrics' every step `chart` draws, if more than `HistoryLimitSettings` lets pass unsaid."""
        return self.wide.get(chart.data_request())

    def stamp(self, chart: models.ChartInstance[Any, Any]) -> str:
        """What `chart_stamps` said of `chart` just before its frame was read: `NO_STAMP` for one it says nothing of."""
        return self.stamps.get(chart.id, NO_STAMP)

    def for_chart(self, chart: models.ChartInstance[Any, Any]) -> pd.DataFrame:
        """
        `chart`'s own frame: the rows and columns of what its `data_request` asks for, and the names of the runs in it.

        Each metric is in it as the chart reads it, so no metric is in it twice. A hyperparameter pattern is read whole
        and narrowed by the chart, so a chart that asks for one is handed every hyperparameter read.
        """
        request = chart.data_request()
        metrics = [
            selected
            for reduction, frame in self.metrics.items()
            if (
                selected := frame.select(
                    key
                    for key in frame.keys
                    for metric in [models.metric_of_column(key)]
                    if request.reductions.of(metric) is reduction
                    and (request.every_metric or request.draws_metric(metric))
                )
            ).keys
        ]
        artifacts = tuple(
            models.artifact_column(name) for name in (*request.artifacts, *request.artifact_prefixes)
        )
        histograms = {
            column
            for key in request.histograms
            for column in (models.histogram_column(key), models.histogram_logged_column(key))
        }
        hparams = {models.hparam_column(key) for key in request.hparams}
        # A window's every row is a step its key logged, whether or not the step's artifacts were read.
        windowed = bool(request.artifact_windows)
        merged = merge_hyperparams(
            merge_by_step(
                MetricFrame.merged(metrics).to_frame() if metrics else pd.DataFrame(),
                *(
                    _with_data_in(frame, lambda column: column.startswith(artifacts), keep_rows=windowed)
                    for frame in (
                        [self.windows.get(window, pd.DataFrame()) for window in request.artifact_windows]
                        if windowed
                        else [self.latest_artifacts if request.latest_artifacts else self.artifacts]
                    )
                ),
                _with_data_in(self.histograms, histograms.__contains__),
                *(self.series[series.column] for series in request.series if series.column in self.series),
            ),
            _with_data_in(
                self.hparams,
                lambda column: bool(request.hparam_patterns) or column in hparams,
                keep_rows=True,
            ),
        )
        if request.run_context and not self.contexts.empty:
            # Every run with a context, whether or not it logged anything else the chart reads.
            merged = self.contexts if merged.empty else merged.merge(self.contexts, on="run_id", how="outer")
        if merged.empty or self.run_names.empty:
            return merged
        return merged.merge(self.run_names, on="run_id", how="left")


def _with_data_in(
    frame: pd.DataFrame, wanted: Callable[[str], bool], *, keep_rows: bool = False
) -> pd.DataFrame:
    """
    The columns of `frame` that are `wanted`, with where its rows are, over the rows where they hold something.

    Empty if none is wanted. `keep_rows` keeps every row, for a frame (a run's hyperparameters) whose rows are not
    steps a chart could have nothing at.
    """
    columns = [column for column in frame.columns if column not in models.NO_DATA_COLUMNS and wanted(column)]
    if not columns:
        return pd.DataFrame()
    rows = frame if keep_rows else frame.dropna(how="all", subset=columns)
    return rows[[column for column in frame.columns if column in models.NO_DATA_COLUMNS or column in columns]]


type PanelFrames = Mapping[str, ChartFrames]
"""The data of the charts `Paging` shows in each open panel, by panel name; a panel with no chart showing has none."""


def drawn_paging(store: DataStore[...], page: BasicExperimentPage, paging: Paging) -> Paging:
    """
    `paging` with how many runs `page` draws now (`Paging.drawing`).

    A chart drawing a plot per run counts each against its panel's charts per page, so every request sets this before it
    pages a panel's charts.
    """
    scope = page_scope(store, page, paging.hidden, paging.focus)
    return paging.drawing(sum(len(runs) for runs in scope.values()))


def panel_frames(
    store: DataStore[...], page: BasicExperimentPage, paging: Paging, names: Iterable[str]
) -> PanelFrames:
    """
    Fetch the charts `paging` shows in the panels called `names`, of the runs `page` draws, but those `paging` hides (`page_scope`).

    Only the page of charts shown is fetched for -- a panel of a thousand charts costs what one page of them does.
    """
    scope = page_scope(store, page, paging.hidden, paging.focus)
    experiments = experiment_names(store, scope)
    # Each experiment's metric names and run names, read once for every panel.
    reads = ExperimentReads(store, paging.sizes.charts)
    wanted = frozenset(names)
    shown = [
        panel.model_copy(update={"charts": [panel.charts[i] for i in indexes]})
        for panel in page.panels
        if panel.name in wanted and (indexes := visible_chart_indexes(panel, paging).items)
    ]
    stamps = chart_stamps(store, scope, (c for panel in shown for c in panel.charts), experiments, reads)
    return {
        panel.name: replace(scope_panel_data(store, scope, panel, experiments, reads), stamps=stamps)
        for panel in shown
    }


def experiment_names(store: DataStore[...], scope: RunScope) -> Mapping[models.ExperimentId, str]:
    """
    What each experiment of `scope` is called in a run's name, once there is more than one: none for a single experiment.

    Two experiments can each have a run called "fluffy-otter", so a run of several is named "experiment / run". Read once
    for a page, not once for each panel it draws.
    """
    if len(scope) < 2:  # noqa: PLR2004
        return {}
    experiments = {experiment_id: store.get_experiment(experiment_id) for experiment_id in scope}
    return {
        experiment_id: experiment_display_name(experiment) if experiment else f"Experiment {experiment_id}"
        for experiment_id, experiment in experiments.items()
    }


def scope_panel_data(
    store: DataStore[...],
    scope: RunScope,
    panel: models.PanelInstance[Any, Any],
    names: Mapping[models.ExperimentId, str] | None = None,
    reads: ExperimentReads | None = None,
) -> PanelData:
    """
    Fetch just the data one panel needs of the runs in `scope`, a read of each experiment in it.

    Every read stays one experiment's, on the indexes that lead with it, and is checked against what the viewer may see
    of that experiment: how many experiments there are is bounded by how many runs a page draws. `names` are those of
    `experiment_names`, which a caller drawing several panels reads once and passes to each, as it does `reads`.
    """
    reads = ExperimentReads(store, models.DEFAULT_RENDER_CONTEXT.page_size) if reads is None else reads
    parts = {
        experiment_id: fetch_panel_data(store, experiment_id, panel, run_ids, reads)
        for experiment_id, run_ids in scope.items()
    }
    if len(parts) == 1:
        return next(iter(parts.values()))
    names = experiment_names(store, scope) if names is None else names
    return PanelData.stacked([_named(part, names[experiment_id]) for experiment_id, part in parts.items()])


def _named(part: PanelData, experiment_name: str) -> PanelData:
    """`part` with each of its runs' names beginning with the name of the experiment: "experiment / run"."""
    if part.run_names.empty:
        return part
    names = part.run_names.assign(
        **{models.RUN_NAME_COLUMN: experiment_name + " / " + part.run_names[models.RUN_NAME_COLUMN]}
    )
    return replace(part, run_names=names)


def _splits_metric_and_artifact_charts(requests: Sequence[models.DataRequest]) -> bool:
    """
    Whether a chart of the panel needs only metrics and another only artifacts.

    That is what makes fetching both for one panel wasteful. A chart that wants both (a table of runs with
    an artifact column) asks for nothing the panel would not fetch for it anyway.
    """
    wants = [
        (bool(r.metrics or r.metric_patterns), bool(r.artifacts or r.artifact_prefixes)) for r in requests
    ]
    return any(metrics and not artifacts for metrics, artifacts in wants) and any(
        artifacts and not metrics for metrics, artifacts in wants
    )


def _metric_columns(request: models.DataRequest, known_keys: Collection[str]) -> set[str] | None:
    """The metrics a chart draws: its named ones, and those of `known_keys` its patterns match. `None` for every."""
    if request.every_metric:
        return None
    return set(request.metrics) | {key for key in known_keys if request.draws_metric(key)}


def metrics_by_reduction(
    requests: Sequence[models.DataRequest], known_keys: Collection[str] = ()
) -> Mapping[models.MetricReduction, set[str] | None]:
    """
    The metrics a panel fetches under each `MetricReduction`; `None` meaning every metric.

    Each chart's own metrics (by name, and those of `known_keys` its patterns match), each read as its `reductions` say
    for that column. A metric two charts read differently is read both ways, so neither reads more than it draws: a mean
    beside a chart of the series is the database's to compute, not a history to fetch. A chart of every metric reads each
    as its default says, except the ones it names another way.
    """
    wanted: dict[models.MetricReduction, set[str] | None] = {}

    def want(reduction: models.MetricReduction, columns: Collection[str] | None) -> None:
        if columns is None:
            wanted[reduction] = None
        elif columns and (got := wanted.setdefault(reduction, set())) is not None:
            got.update(columns)

    for request in requests:
        columns = _metric_columns(request, known_keys)
        if columns is None:
            want(request.reductions.default, None)
            columns = set(request.reductions.by_column)
        for column in columns:
            want(request.reductions.of(column), {column})
    return wanted


def fetch_panel_data(
    store: DataStore[...],
    experiment_id: models.ExperimentId,
    panel: models.PanelInstance[Any, Any],
    run_ids: frozenset[models.RunId] | None,
    reads: ExperimentReads | None = None,
) -> PanelData:
    """
    Fetch just the data one panel needs -- not the whole experiment -- of `run_ids` (every run, if `None`).

    What does not depend on the panel is read through `reads`, which a caller drawing several panels shares among them.
    """
    reads = ExperimentReads(store, models.DEFAULT_RENDER_CONTEXT.page_size) if reads is None else reads
    requests = [chart.data_request() for chart in panel.charts]
    # A chart that reads windows of its artifacts has them read apart, at the windows' steps alone.
    shared = [r for r in requests if not r.artifact_windows]

    if _splits_metric_and_artifact_charts(requests):
        _log.warning(
            "Panel %r mixes metric and artifact charts, fetching both is "
            "less efficient than a panel of one kind; consider splitting it.",
            panel.name,
        )

    # `None` for every hyperparameter: a pattern is read whole, one small row per run, and narrowed by the chart.
    hparam_keys = (
        None if any(r.hparam_patterns for r in requests) else set[str]().union(*(r.hparams for r in requests))
    )
    # A metric pattern names the metrics it matches among the ones logged, so the names are listed for it alone.
    series_requests = sorted(
        frozenset[models.SeriesBandRequest]().union(*(r.series for r in requests)),
        key=lambda request: request.column,
    )
    needs_names = any(r.metric_patterns and not r.every_metric for r in requests) or bool(series_requests)
    known_keys = reads.metric_keys(experiment_id) if needs_names else list[str]()
    # A chart over too many metrics' every step is said so of, or past the limit not read for at all (#417).
    limits = HistoryLimitSettings()
    wide = {
        request: WideHistory(width, refused=width > limits.max_history_metrics)
        for request in requests
        if (width := _history_width(request, known_keys)) > limits.wide_history_metrics
    }
    read = [request for request in requests if request not in wide or not wide[request].refused]
    # A long series is sliced once for the panel, as finely as the finest of its charts asks.
    slicing = models.MetricSlicing(
        slices=max((r.reductions.slices for r in read), default=models.DEFAULT_SLICES),
        averages=frozenset(
            models.SliceAverage(None if columns is None else frozenset(columns), average)
            for r in read
            if (average := r.reductions.slice_average) is not None
            for columns in [_metric_columns(r, known_keys)]
        ),
    )

    def fetch_metrics(reduction: models.MetricReduction, keys: frozenset[str] | None) -> MetricFrame:
        if reduction is models.MetricReduction.SLICED:
            return store.fetch_metric_slices(experiment_id, slicing, keys=keys, run_ids=run_ids)
        return store.fetch_metrics(experiment_id, keys=keys, run_ids=run_ids, reduction=reduction)

    metrics = {
        reduction: _read(
            _MetricRead(PanelRead.METRICS, reduction, unscoped=columns is None),
            functools.partial(fetch_metrics, reduction, None if columns is None else frozenset(columns)),
        )
        for reduction, columns in metrics_by_reduction(read, known_keys).items()
    }
    artifacts_df = _artifacts_frame(
        store, experiment_id, [r for r in shared if not r.latest_artifacts], run_ids
    )
    latest_artifacts_df = _artifacts_frame(
        store, experiment_id, [r for r in shared if r.latest_artifacts], run_ids, latest=True
    )
    # fetch_hyperparams has no server-side key filter -- it's one small row per run either way.
    hparams_df = (
        _read(
            _Read(PanelRead.HYPERPARAMS),
            lambda: build_hyperparams_dataframe(
                store.fetch_hyperparams(experiment_id, run_ids=run_ids), keys=hparam_keys
            ),
        )
        if hparam_keys is None or hparam_keys
        else pd.DataFrame()
    )
    histograms_df = _histograms_frame(
        store,
        experiment_id,
        frozenset[str]().union(*(r.histograms for r in requests)),
        run_ids,
        reads.page_size,
    )
    series = (
        _read(
            _Read(PanelRead.SERIES_BANDS),
            functools.partial(
                _series_band_frames, store, experiment_id, series_requests, known_keys, run_ids
            ),
        )
        if series_requests
        else dict[str, pd.DataFrame]()
    )
    asked_windows = frozenset[models.ArtifactWindow]().union(*(r.artifact_windows for r in requests))
    windows = (
        _artifact_window_frames(store, experiment_id, asked_windows, run_ids)
        if asked_windows
        else dict[models.ArtifactWindow, pd.DataFrame]()
    )
    contexts = (
        _read(
            _Read(PanelRead.RUN_CONTEXTS),
            lambda: build_run_contexts_dataframe(
                store.fetch_run_contexts(experiment_id, run_ids=_listed_runs(reads, experiment_id, run_ids))
            ),
        )
        if any(r.run_context for r in requests)
        else pd.DataFrame()
    )
    read_anything = (
        any(not frame.run_id.empty for frame in metrics.values())
        or not all(
            frame.empty for frame in (artifacts_df, latest_artifacts_df, hparams_df, histograms_df, contexts)
        )
        or any(not frame.empty for frame in (*series.values(), *windows.values()))
    )
    # Read once, not by each chart that wants it, so `LineChart`/`ImageChart` can label a run by its name instead of
    # its bare id -- `table_chart.py`'s default "runs" mode explicitly excludes this column, since it isn't a real
    # metric/hparam. Only the runs read need a name.
    run_names = reads.run_names(experiment_id, run_ids) if read_anything else pd.DataFrame()
    return PanelData(
        metrics=metrics,
        artifacts=artifacts_df,
        latest_artifacts=latest_artifacts_df,
        hparams=hparams_df,
        histograms=histograms_df,
        series=series,
        run_names=run_names,
        wide=wide,
        windows=windows,
        contexts=contexts,
    )


def _listed_runs(
    reads: ExperimentReads, experiment_id: models.ExperimentId, run_ids: frozenset[models.RunId] | None
) -> frozenset[models.RunId]:
    """`run_ids`, or for `None` every run of the experiment: what a read that needs the runs named is given."""
    if run_ids is not None:
        return run_ids
    listed = reads.run_names(experiment_id, None)
    return (
        frozenset()
        if listed.empty
        else frozenset(models.RunId(int(run)) for run in listed[models.MetricColumn.RUN_ID])
    )


def build_run_contexts_dataframe(contexts: Iterable[models.RunContext]) -> pd.DataFrame:
    """One row per run that recorded a context, holding it as JSON under `models.RUN_CONTEXT_COLUMN`."""
    return pd.DataFrame.from_records(
        {
            models.MetricColumn.RUN_ID: context.run_id,
            models.RUN_CONTEXT_COLUMN: context.model_dump(mode="json"),
        }
        for context in contexts
    )


def _artifacts_frame(
    store: DataStore[...],
    experiment_id: models.ExperimentId,
    requests: Sequence[models.DataRequest],
    run_ids: frozenset[models.RunId] | None,
    *,
    latest: bool = False,
) -> pd.DataFrame:
    """
    The artifacts `requests` name, by key and prefix: every one, or those at each run's `latest` step of a key.

    Those of every key at such a step, not of its own latest alone, as a picture is drawn with the overlays of
    its step.
    """
    keys = frozenset[str]().union(*(r.artifacts for r in requests))
    prefixes = frozenset[str]().union(*(r.artifact_prefixes for r in requests))
    if not keys and not prefixes:
        return pd.DataFrame()

    def fetch() -> pd.DataFrame:
        if not latest:
            every = store.fetch_artifacts(experiment_id, keys=keys, key_prefixes=prefixes, run_ids=run_ids)
            return build_artifacts_dataframe(every)
        steps: dict[models.RunId, set[int]] = {}
        ends = store.artifact_ends(experiment_id, keys=keys, key_prefixes=prefixes, run_ids=run_ids)
        for (run_id, _), logged in ends.items():
            steps.setdefault(run_id, set()).add(logged.last)
        [found] = store.fetch_artifacts_at(experiment_id, [models.ArtifactRead(keys, prefixes, steps)])
        return build_artifacts_dataframe(found)

    return _read(_Read(PanelRead.ARTIFACTS), fetch)


def _histograms_frame(
    store: DataStore[...],
    experiment_id: models.ExperimentId,
    keys: frozenset[str],
    run_ids: frozenset[models.RunId] | None,
    most_runs: int,
) -> pd.DataFrame:
    """
    The histograms of the newest `most_runs` runs that logged each of `keys`, and a row for each of the rest that did.

    A histogram is the most expensive thing a panel reads, so which runs logged one is found first, without
    reading any.
    """
    if not keys:
        return pd.DataFrame()

    def fetch() -> pd.DataFrame:
        logged: dict[str, list[models.RunId]] = {}
        for mark in sorted(
            store.series_marks(experiment_id, SeriesKind.HISTOGRAMS, keys, run_ids=run_ids), reverse=True
        ):
            logged.setdefault(mark.key, []).append(mark.run_id)
        drawn = build_histograms_dataframe(
            store.fetch_histograms(
                experiment_id,
                runs={key: frozenset(runs[:most_runs]) for key, runs in logged.items()},
                max_steps=HistogramFetchSettings().max_histogram_steps,
            )
        )
        rest = pd.DataFrame.from_records(
            {
                models.MetricColumn.RUN_ID: run_id,
                models.MetricColumn.STEP: 0,
                models.histogram_logged_column(key): True,
            }
            for key, runs in logged.items()
            for run_id in runs[most_runs:]
        )
        return merge_by_step(drawn, rest)

    return _read(_Read(PanelRead.HISTOGRAMS), fetch)


def _artifact_window_frames(
    store: DataStore[...],
    experiment_id: models.ExperimentId,
    windows: Collection[models.ArtifactWindow],
    run_ids: frozenset[models.RunId] | None,
) -> dict[models.ArtifactWindow, pd.DataFrame]:
    """
    For each window, a row for each step its key logged, by run, and its artifacts at the steps it selects alone.

    What the steps cost to list grows with the steps logged, but a step is two numbers, not an artifact. A
    window at an end of each run finds the two ends alone. Read together, however many of a panel's charts
    read a window.
    """

    def steps_logged() -> dict[models.ArtifactWindow, dict[models.RunId, list[int]]]:
        at_an_end = {window.key for window in windows if window.at_an_end}
        ends: dict[str, dict[models.RunId, list[int]]] = {key: {} for key in at_an_end}
        for (run_id, key), reached in store.artifact_ends(
            experiment_id, keys=frozenset(at_an_end), run_ids=run_ids
        ).items():
            ends[key][run_id] = sorted({reached.first, reached.last})
        whole = frozenset(window.key for window in windows if not window.at_an_end)
        steps = store.artifact_steps(experiment_id, keys=whole, run_ids=run_ids)
        return {window: (ends if window.at_an_end else steps)[window.key] for window in windows}

    logged = _read(_Read(PanelRead.ARTIFACT_STEPS), steps_logged)
    # Each run's own steps: not the range between them, as the step a run shows at the start of the first
    # steps may be far before or after them (`steps_around`).
    wanted = [
        models.ArtifactRead(
            frozenset({window.key, *window.with_keys}), window.with_prefixes, window.selected(steps)
        )
        for window, steps in logged.items()
    ]
    artifacts = _read(
        _Read(PanelRead.ARTIFACTS),
        lambda: [build_artifacts_dataframe(read) for read in store.fetch_artifacts_at(experiment_id, wanted)],
    )
    return {
        window: merge_by_step(
            pd.DataFrame.from_records(
                [
                    {
                        models.MetricColumn.RUN_ID: run_id,
                        models.MetricColumn.STEP: step,
                        models.artifact_logged_column(window.key): True,
                    }
                    for run_id, of_run in steps.items()
                    for step in of_run
                ]
            ),
            of_window,
        )
        for (window, steps), of_window in zip(logged.items(), artifacts, strict=True)
    }


def build_series_band_dataframe(
    request: models.SeriesBandRequest, bands: typing.Iterable[models.SeriesBand]
) -> pd.DataFrame:
    """One row per (run_id, step), with `request.column` holding that step's `SeriesBand`s, one per group."""
    by_row: dict[tuple[models.RunId, int], list[models.SeriesBand]] = {}
    for band in bands:
        by_row.setdefault((band.run_id, band.step), []).append(band)
    return pd.DataFrame.from_records(
        {models.MetricColumn.RUN_ID: run_id, models.MetricColumn.STEP: step, request.column: tuple(grouped)}
        for (run_id, step), grouped in by_row.items()
    )


def _series_band_frames(
    store: DataStore[...],
    experiment_id: models.ExperimentId,
    requests: Sequence[models.SeriesBandRequest],
    known_keys: typing.Sequence[str],
    run_ids: frozenset[models.RunId] | None,
) -> dict[str, pd.DataFrame]:
    """
    The spread of the metrics each of `requests` asks for, by its column, over its newest runs of `run_ids`.

    Read together, however many of a panel's charts draw one.
    """
    groups = [request.groups(known_keys) for request in requests]
    most = [
        request.runs_for(len(set(grouped.values())))
        for request, grouped in zip(requests, groups, strict=True)
    ]
    newest = [run.id for run in store.get_runs(experiment_id, limit=max(most), run_ids=run_ids)]
    bands = store.fetch_series_bands(
        experiment_id,
        [
            models.SeriesBandRead(
                grouped, runs, request.cells_for(len(grouped), len(runs)), request.every_value
            )
            for request, grouped, drawn in zip(requests, groups, most, strict=True)
            for runs in [frozenset(newest[:drawn])]
        ],
    )
    return {
        request.column: build_series_band_dataframe(request, spread)
        for request, spread in zip(requests, bands, strict=True)
    }


def any_lightning(data_store: DataStore[...], experiment_ids: Iterable[models.ExperimentId]) -> bool:
    """
    Whether any of `experiment_ids`' metrics were logged through `DLBoardLogger`.

    Lightning-specific chart-autogen conventions (see `_chart_autogen.lightning_granularity`) only
    apply to those.
    """
    return any(
        (experiment := data_store.get_experiment(experiment_id)) is not None
        and experiment.source == models.ExperimentSource.PYTORCH_LIGHTNING
        for experiment_id in experiment_ids
    )


NO_STAMP: typing.Final = ""
"""
The stamp of a chart that has none (`chart_stamps`): the live poll reads it again to tell whether it changed.
"""


class DrawnFrom(typing.NamedTuple):
    """What a chart on screen was drawn from: its data's `chart_data_fingerprint`, and its stamp just before it was read."""

    fingerprint: str
    stamp: str

    def is_current(self, stamp: str) -> bool:
        """Whether the data is known unchanged, `stamp` being its stamp now, without reading it."""
        return stamp == self.stamp != NO_STAMP


def _stamped_request(chart: models.ChartInstance[Any, Any]) -> models.DataRequest | None:
    """
    What `chart` asks for, if it can be told unchanged by its series' marks, its hyperparameters and its runs.

    Not one that reads only a value per run, which costs what its marks would. Nor one of run contexts, which have
    no marks. Nor one whose settings no longer validate: it fails as its panel is read.
    """
    try:
        request = chart.data_request()
    except (ValidationError, models.UnknownChartTypeError):
        return None
    reductions = (request.reductions.default, *request.reductions.by_column.values())
    marked = any(r.reads_every_step for r in reductions) and not request.run_context
    return request if marked else None


type _Asked = (
    models.DataRequest
    | models.SeriesBandRequest
    | models.ArtifactWindow
    | models.MetricReductions
    | frozenset[str]
    | frozenset[models.SeriesBandRequest]
    | frozenset[models.ArtifactWindow]
)
"""A `DataRequest`, and each part of one that JSON has no form for."""


def _described(asked: _Asked) -> str:
    """`asked` as text that is the same in every process: a set has no order of its own, so its parts are sorted."""

    def as_json(part: _Asked) -> list[str] | dict[str, Any]:
        match part:
            case frozenset():
                return sorted(_described(one) if not isinstance(one, str) else one for one in part)
            case models.MetricReductions():
                return part.model_dump(mode="json")
            case _:
                return vars(part)

    return json.dumps(asked, default=as_json, sort_keys=True)


def _marked_columns(request: models.DataRequest, known_keys: Collection[str]) -> set[str]:
    """The metrics whose marks say whether what `request` reads has changed: those it draws, or spreads."""
    drawn = _metric_columns(request, known_keys) or set[str]()
    return drawn.union(*(series.groups(known_keys) for series in request.series))


@dataclass(frozen=True, slots=True)
class _Marked:
    """The series whose marks say whether what a request reads has changed."""

    series: Mapping[SeriesKind, frozenset[str]]
    """Each kind's, by key."""
    families: frozenset[str]
    """The artifacts it reads by the start of their key."""

    @classmethod
    def of(cls, request: models.DataRequest, known_keys: Collection[str]) -> _Marked:
        """What `request` reads, the experiment having logged the metrics `known_keys`."""
        windows = request.artifact_windows
        metrics = set(known_keys) if request.every_metric else _marked_columns(request, known_keys)
        return cls(
            series={
                SeriesKind.METRICS: frozenset(metrics) - frozenset(models.MetricColumn),
                SeriesKind.HISTOGRAMS: request.histograms,
                SeriesKind.ARTIFACTS: request.artifacts.union(*({w.key, *w.with_keys} for w in windows)),
            },
            families=request.artifact_prefixes.union(*(w.with_prefixes for w in windows)),
        )

    def in_order(self) -> Iterator[tuple[SeriesKind | None, str]]:
        """Each series by its kind and key, then each family by its prefix (of no kind)."""
        for kind, keys in self.series.items():
            yield from ((kind, key) for key in sorted(keys))
        yield from ((None, prefix) for prefix in sorted(self.families))


def _marks_of(
    store: DataStore[...],
    experiment_id: models.ExperimentId,
    marked: Collection[_Marked],
    run_ids: frozenset[models.RunId] | None,
) -> tuple[dict[SeriesKind, list[SeriesMark]], dict[str, list[FamilyMark]]]:
    """The marks of all that is `marked`, in order: each kind of series', and each family of artifacts' by its prefix."""
    series = {
        kind: sorted(store.series_marks(experiment_id, kind, keys, run_ids=run_ids))
        for kind in SeriesKind
        if (keys := frozenset[str]().union(*(m.series[kind] for m in marked)))
    }
    families = store.artifact_family_marks(
        experiment_id, frozenset[str]().union(*(m.families for m in marked)), run_ids=run_ids
    )
    return series, {prefix: sorted(marks) for prefix, marks in families.items()}


def chart_stamps(
    store: DataStore[...],
    scope: RunScope,
    charts: Iterable[models.ChartInstance[Any, Any]],
    names: Mapping[models.ExperimentId, str],
    reads: ExperimentReads,
) -> Mapping[str, str]:
    """
    What says, without reading it, whether the data of each of `charts` has changed: a hash, by the chart's id.

    A live update asks this of every chart on screen before it reads any, as reading a chart of long series
    only to find it unchanged costs as much as drawing it. It covers all a frame is made of: what the chart
    asks for, which someone else can have changed, how far each of its series has been written
    (`DataStore.series_marks`, `artifact_family_marks`), and the names and hyperparameters of its runs. It must be taken *before* the data is read, so what is logged between the two
    makes it differ next time. It can differ where nothing drawn has (a batch sent twice), which
    `chart_data_fingerprint` settles once the data is read.

    One read of each experiment for all of `charts`; a chart it cannot tell of (`_stamped_request`) is left
    out.
    """
    requests = {chart.id: request for chart in charts if (request := _stamped_request(chart)) is not None}
    if not requests:
        return {}
    limit = HistoryLimitSettings().max_history_metrics
    # Each is hashed as it is read, so none of what is read is kept.
    hashes = {
        request: hashlib.blake2b(_described(request).encode(), digest_size=16)
        for request in requests.values()
    }
    for experiment_id, run_ids in sorted(scope.items()):
        known = (
            reads.metric_keys(experiment_id)
            if any(r.metric_patterns or r.series for r in hashes)
            else list[str]()
        )
        # One over too many metrics' history is refused, not read (`fetch_panel_data`): there is nothing to
        # save it.
        hashes = {r: hashed for r, hashed in hashes.items() if _history_width(r, known) <= limit}
        marked = {request: _Marked.of(request, known) for request in hashes}
        series, families = _read(
            _Read(PanelRead.SERIES_MARKS),
            functools.partial(_marks_of, store, experiment_id, marked.values(), run_ids),
        )
        hparams = (
            sorted((h.run_id, h.raw_hparams) for h in store.fetch_hyperparams(experiment_id, run_ids=run_ids))
            if any(r.hparams or r.hparam_patterns for r in hashes)
            else list[tuple[models.RunId, str]]()
        )
        runs = (
            reads.run_names(experiment_id, run_ids)
            if hparams or any((*series.values(), *families.values()))
            else pd.DataFrame()
        )
        called = (
            dict[models.RunId, str]()
            if runs.empty
            else runs.set_index("run_id")[models.RUN_NAME_COLUMN].to_dict()
        )
        # Which runs a spread is of moves as a run starts or is deleted, whether or not it has logged.
        most = {request: max((spread.runs for spread in request.series), default=0) for request in hashes}
        newest = (
            [run.id for run in store.get_runs(experiment_id, limit=limit_runs, run_ids=run_ids)]
            if (limit_runs := max(most.values(), default=0))
            else list[models.RunId]()
        )
        # What is said of each series, and of the hyperparameters, is put together once, not anew by each
        # chart that reads it.
        said: dict[tuple[SeriesKind | None, str], bytearray] = {}
        for kind, key, mark in itertools.chain(
            ((kind, mark.key, mark) for kind, marks in series.items() for mark in marks),
            ((None, prefix, mark) for prefix, marks in families.items() for mark in marks),
        ):
            of_series = said.setdefault((kind, key), bytearray(f"{kind} {key}".encode()))
            of_series.extend(repr((*mark, called.get(mark.run_id))).encode())
        hparams_said = repr([(*logged, called.get(logged[0])) for logged in hparams]).encode()
        for request, hashed in hashes.items():
            hashed.update(repr((experiment_id, names.get(experiment_id), newest[: most[request]])).encode())
            for read in marked[request].in_order():
                hashed.update(said.get(read, b""))
            if request.hparams or request.hparam_patterns:
                hashed.update(hparams_said)
    return {
        chart_id: hashes[request].hexdigest() for chart_id, request in requests.items() if request in hashes
    }


type _Cell = BaseModel | dict[str, Any] | list[Any] | tuple[Any, ...] | str | float | None
"""What a cell of a chart's frame of no type of its own holds: a histogram's is a model, NaN where none was logged."""


def _hashable(cell: _Cell) -> str | float | None:
    """A cell as `hash_pandas_object` can hash it: a model (a histogram) or a container as its JSON, the rest as is."""
    match cell:
        case BaseModel():
            return cell.model_dump_json()
        case dict() | list() | tuple():
            return json.dumps(cell, sort_keys=True, default=str)
        case _:
            return cell


def chart_data_fingerprint(df: pd.DataFrame) -> str:
    """
    A cheap content hash of the frame one chart is drawn from (`PanelData.for_chart`).

    Lets a live-update poll tell "this chart's underlying data hasn't actually changed" apart from
    "the experiment changed *something*, somewhere" -- `Experiment.revision` is bumped by any write
    anywhere in the experiment (a different run, a different metric, an epoch-level chart's data
    between epochs), so without this every open chart would re-render on every poll tick regardless
    of whether anything it actually shows moved. Scoped per *chart*, not per panel: a panel commonly
    holds charts with very different update cadences -- an epoch-level chart next to a per-step one,
    grouped there by "Auto-generate charts" -- and a panel-wide fingerprint would pop every chart in
    it whenever *any one* of them changed.

    The frame is the chart's metrics, the hyperparameters and artifact columns it asks for, and the
    run names, so editing a hyperparameter or renaming a run redraws the charts that show it.

    Hashes the cells with `pandas.util.hash_pandas_object`, which refuses a list, a dict or a model: a cell holding one
    (a histogram's) is hashed as its JSON. Writing the whole frame as JSON to hash it cost twenty times as much, a
    second for a page of charts.

    Only rows where the chart has data of its own count: a metric read alike for another chart of the
    panel shares its rows, so another metric logging a step the chart has nothing at adds a row to it --
    which is not a change to the chart, and must not redraw it. (A hyperparameter is on every row of its
    run, so it never says a row is the chart's.) The index is dropped for the same reason: another run's
    new row would renumber this chart's.
    """
    scoped = df
    data_cols = [
        c
        for c in scoped.columns
        if c not in models.NO_DATA_COLUMNS and models.column_kind(c) is not models.ColumnKind.HPARAM
    ]
    if data_cols:
        scoped = scoped.dropna(how="all", subset=data_cols)
    scoped = scoped.assign(
        **{
            column: scoped[column].map(_hashable)
            for column in scoped.columns
            if scoped[column].dtype == object
        }
    )
    digest = hashlib.blake2b(json.dumps(list(scoped.columns)).encode(), digest_size=16)
    digest.update(pd.util.hash_pandas_object(scoped, index=False).to_numpy().tobytes())
    return digest.hexdigest()


def build_hyperparams_dataframe(
    hparams: typing.Iterable[models.HyperParams], keys: typing.Iterable[str] | None = None
) -> pd.DataFrame:
    """
    One row per run_id; hparam keys become `hparam__<key>`-prefixed columns.

    `keys`, if given, keeps only those hparam keys (client-side filter -- `fetch_hyperparams`
    doesn't support filtering server-side, unlike metrics).
    """
    wanted = set(keys) if keys is not None else None
    rows: list[dict[str, Any]] = []
    for h in hparams:
        values = h.hparams_dict
        if wanted is not None:
            values = {k: v for k, v in values.items() if k in wanted}
        rows.append({"run_id": h.run_id, **{models.hparam_column(k): v for k, v in values.items()}})
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame.from_records(rows)


def merge_hyperparams(df: pd.DataFrame, hparams_df: pd.DataFrame) -> pd.DataFrame:
    """Broadcast each run's (step-less) hparam values onto every row for that run_id."""
    if hparams_df.empty:
        return df
    if df.empty:
        return hparams_df
    return df.merge(hparams_df, on="run_id", how="left")


def build_histograms_dataframe(
    histograms: typing.Iterable[models.UnderlyingHistogramTableEntry],
) -> pd.DataFrame:
    """One row per (run_id, step), a `models.histogram_column(key)` per key holding its `Histogram` at that step."""
    df = pd.DataFrame.from_records(
        {
            models.MetricColumn.RUN_ID: h.run_id,
            models.MetricColumn.STEP: h.step,
            models.histogram_column(h.key): h.histogram,
        }
        for h in histograms
    )
    return df if df.empty else df.groupby(_ROW_KEY, as_index=False).first()


def merge_by_step(*frames: pd.DataFrame) -> pd.DataFrame:
    """Outer-join the non-empty `frames` on (run_id, step): a row wherever any of them has one."""
    present = [frame for frame in frames if not frame.empty]
    return (
        functools.reduce(lambda left, right: left.merge(right, on=_ROW_KEY, how="outer"), present)
        if present
        else pd.DataFrame()
    )
