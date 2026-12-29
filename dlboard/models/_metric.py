"""The data model for a metric value logged at a step for a particular experiment."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, NamedTuple, TypeVar

from pydantic import AwareDatetime, BaseModel, Field, field_validator

from dlboard._compat import StrEnum
from dlboard.models._column_affixes import COLUMN_PREFIXES, misread_metric_keys
from dlboard.models._histogram import Histogram, UnderlyingHistogramTableEntry
from dlboard.models._ids import ExperimentId, RunId

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

# Pre-3.12 `TypeVar` style: the client's floor is 3.10.
_Logged = TypeVar("_Logged")


class MetricColumn(StrEnum):
    """The fixed, non-metric columns of every `MetricFrame` -- so no metric may be logged under these names."""

    RUN_ID = "run_id"
    STEP = "step"
    TIMESTAMP_UTC = "timestamp_utc"


class MetricReduction(StrEnum):
    """
    How much of a metric's series a reader needs: what a store has to read to answer, and so what it costs.

    Anything but `HISTORY`, `SLICED` and `NEWEST_RUNS` is answered with a row per run and key (at the series'
    latest step for the ones that have no step of their own), however many steps were logged -- see
    `DataStore.fetch_metrics`.
    """

    HISTORY = "history"
    """Every step. A chart that draws the series itself, or one that has not said otherwise."""
    SLICED = "sliced"
    """
    Every step of a series short enough to draw whole; of a longer one, the lowest and the highest value in
    each slice of its steps, the slices the same for every run of a metric, so what is drawn of it hides none
    of its spikes.

    Of a metric whose runs logged too much to read them all, the newest that can be: which others logged it is
    said (`left_out_column`), for the chart to say so.

    The database reads every step, and sends back two rows a slice (`slice_low_column`):
    `DataStore.fetch_metric_slices` answers it, not `fetch_metrics`.
    """
    NEWEST_RUNS = "newest_runs"
    """
    Every step, of as many of the newest runs of a metric as can be read together (`DLBOARD_MAX_METRIC_VALUES`).

    For a chart that pairs its metrics by the steps they were logged at, which `SLICED` would not keep. The runs
    left out are said as `SLICED` says them.
    """
    LATEST = "latest"
    FIRST = "first"
    MIN = "min"
    MAX = "max"
    MEAN = "mean"

    @property
    def reads_every_step(self) -> bool:
        """Whether answering reads every step of a series: all but the latest and the first, which are probes."""
        return self not in (MetricReduction.LATEST, MetricReduction.FIRST)


DEFAULT_SLICES: Final = 500
"""
The most slices a long series is cut into, unless a chart asks for more: about one for each pixel of a line
chart.
"""


class MetricReductions(BaseModel, frozen=True, extra="forbid"):
    """
    How a chart reads each metric it draws from: `default` for every metric, unless `by_column` names it.

    A chart that reads one metric's latest value and another's whole series says so per column. A chart that reads
    every metric the same way need only set `default`.
    """

    default: MetricReduction = MetricReduction.HISTORY
    by_column: dict[str, MetricReduction] = Field(default_factory=dict)
    slices: int = Field(default=DEFAULT_SLICES, ge=1)
    """
    The most slices `SLICED` cuts a series' steps into: one of at most twice as many values is read whole.
    """
    slice_average: float | None = Field(default=None, ge=0, lt=1)
    """
    What average of each slice `SLICED` reads too, if any (`slice_average_column`): its mean at 0, and above
    that the series smoothed with this weight, every value of it, as it stands at the slice's end.
    """

    def of(self, column: str) -> MetricReduction:
        """How the metric called `column` is read."""
        return self.by_column.get(column, self.default)

    def __hash__(self) -> int:
        """As a frozen model's, but its columns' reductions too, which a dict cannot be: so a `DataRequest` is a key."""
        return hash(
            (
                self.default,
                frozenset(self.by_column.items()),
                self.slices,
                self.slice_average,
            )
        )


class SliceAverage(NamedTuple):
    """An average of each slice of some metrics' steps (`MetricReductions.slice_average`)."""

    metrics: frozenset[str] | None
    """`None` for every metric."""
    smoothing: float


@dataclass(frozen=True, slots=True)
class MetricSlicing:
    """How `DataStore.fetch_metric_slices` cuts what it reads: see `MetricReductions`, whose fields these are."""

    slices: int = DEFAULT_SLICES
    averages: frozenset[SliceAverage] = frozenset()

    def smoothings(self, metric: str) -> frozenset[float]:
        """The weight of each average asked for of `metric`."""
        return frozenset(a.smoothing for a in self.averages if a.metrics is None or metric in a.metrics)


class UnderlyingMetricTableEntry(BaseModel, frozen=True, extra="forbid"):
    """The underlying table schema of individual metrics."""

    id: int
    """Row ID."""
    key: str
    """Name of the metric."""
    value: float | None
    """Value of the metric."""
    experiment_id: ExperimentId
    """Experiment Id for the metric."""
    run_id: RunId
    """Run Id for the metric."""
    step: int
    """Step the metric was taken at."""
    timestamp_utc: AwareDatetime
    """Time recorded from the client."""


SYSTEM_METRIC_PREFIX: Final = "system/"
"""
The keys a run's system metrics are logged under (`dlboard._telemetry.system`): `system/cpu.utilization`, ...

Their step is the run's training step when they were sampled (`Run.step`), as every metric's is.
"""


class WindowStatistic(StrEnum):
    """
    What a window of a metric's samples is logged as beside their mean: metrics of its own, `<metric>/min` to `<metric>/max`.

    The five are nearest-rank, each a sample that was taken, so the lowest and highest of several windows' are those of all
    their samples, and a series band of every value of the five draws how the samples were spread.
    """

    MIN = "min"
    P25 = "p25"
    MEDIAN = "p50"
    P75 = "p75"
    MAX = "max"

    def key_of(self, metric: str) -> str:
        """The name it is logged under for `metric`."""
        return f"{metric}/{self.value}"

    @property
    def quantile(self) -> float:
        """The share of a window's samples at or below it."""
        match self:
            case WindowStatistic.MIN:
                return 0.0
            case WindowStatistic.P25:
                return 0.25
            case WindowStatistic.MEDIAN:
                return 0.5
            case WindowStatistic.P75:
                return 0.75
            case WindowStatistic.MAX:
                return 1.0


class LoggedMetrics(BaseModel, frozen=True, extra="ignore"):
    """A mapping of keys to values for a step. `extra="ignore"`: this crosses the wire -- see `dlboard._wire`."""

    metrics: dict[str, float | None] = {}
    """The k/v pairs of metric values."""
    histograms: dict[str, Histogram] = {}
    """The distributions logged at this step, by key. They ride the metrics batch; a server that predates them ignores the field."""
    step: int
    """The step these metrics were logged at."""
    experiment_id: ExperimentId
    """The experiment to associate with the metrics."""
    run_id: RunId
    """The run to associate with the metrics."""
    timestamp_utc: AwareDatetime
    """Timestamp of the metric."""

    @field_validator("metrics", "histograms")
    @classmethod
    def _reject_reserved_keys(cls, logged: dict[str, _Logged]) -> dict[str, _Logged]:
        if reserved := sorted(logged.keys() & set(MetricColumn)):
            msg = f"{reserved} are reserved column names and can't be logged as metrics"
            raise ValueError(msg)
        return logged

    @field_validator("metrics")
    @classmethod
    def _reject_keys_read_as_other_columns(cls, metrics: dict[str, _Logged]) -> dict[str, _Logged]:
        if misread := misread_metric_keys(metrics):
            msg = f"{misread} start like a column of another kind ({list(COLUMN_PREFIXES)}), so charts would misread them (#774)"
            raise ValueError(msg)
        return metrics

    def to_underlying(self) -> Iterator[UnderlyingMetricTableEntry]:
        """Convert a bulk metrics set into a table entry."""
        for key, value in self.metrics.items():
            yield UnderlyingMetricTableEntry.model_construct(
                key=key,
                value=value,
                experiment_id=self.experiment_id,
                run_id=self.run_id,
                step=self.step,
                timestamp_utc=self.timestamp_utc,
            )

    def to_underlying_histograms(self) -> Iterator[UnderlyingHistogramTableEntry]:
        """Convert this step's histograms into table entries."""
        for key, histogram in self.histograms.items():
            yield UnderlyingHistogramTableEntry.model_construct(
                key=key,
                experiment_id=self.experiment_id,
                run_id=self.run_id,
                step=self.step,
                timestamp_utc=self.timestamp_utc,
                edges=histogram.edges,
                counts=histogram.counts,
                nonfinite=histogram.nonfinite,
            )


class SeriesBandRead(NamedTuple):
    """What one chart draws the spread of: each group of keys in each of `run_ids`, over at most `grid` cells."""

    groups: Mapping[str, str]
    """Each key's group, by the label the band of it carries."""
    run_ids: frozenset[RunId]
    grid: int
    every_value: bool = False
    """Whether every value a key logged in a cell counts, rather than its newest there."""


class SeriesBand(NamedTuple):
    """
    The spread of a group of keys' values over one cell of steps of one run.

    `count` is how many of the group's keys logged a number in the cell (each key's newest write in it), or how many
    numbers they logged there (`SeriesBandRead.every_value`). The other statistics are of those numbers: the
    nearest-rank minimum, 25th percentile, median, 75th percentile and maximum, and their mean, with the key
    that logged the minimum and the one that logged the maximum. `step` is the last step of the cell. `group` is
    the label the keys were grouped under (`""` for keys grouped as one).
    """

    run_id: RunId
    group: str
    step: int
    count: int
    minimum: float
    p25: float
    median: float
    p75: float
    maximum: float
    mean: float
    minimum_key: str
    maximum_key: str

    @classmethod
    def unread(cls, run_id: RunId, group: str, step: int) -> SeriesBand:
        """What stands for a run left out for its many values: a band of none, at its first `step`."""
        none = math.nan
        return cls(run_id, group, step, 0, none, none, none, none, none, none, "", "")
