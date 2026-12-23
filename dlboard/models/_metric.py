"""The data model for a metric value logged at a step for a particular experiment."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, NamedTuple, TypeVar

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator

from dlboard._compat import StrEnum
from dlboard.models._column_affixes import COLUMN_PREFIXES, misread_metric_keys
from dlboard.models._histogram import Histogram, UnderlyingHistogramTableEntry
from dlboard.models._sample_summary import SampleSummary

if TYPE_CHECKING:
    from collections.abc import Iterator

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

    Anything but `HISTORY`, `SAMPLED`, `SLICED`, `STEP_MIN` and `STEP_MAX` is answered with a row per run and key (at the series' latest step for the
    ones that have no step of their own), however many steps were logged -- see `DataStore.fetch_metrics`.
    """

    HISTORY = "history"
    """Every step. A chart that draws the series itself, or one that has not said otherwise."""
    SAMPLED = "sampled"
    """
    Every step of a series short enough to draw whole; of a longer one, enough of its steps to draw its line.

    A line over the steps (or their timestamps) thins a long series to what it can draw anyway, so it need not read all
    of it. Unlike the others, it is answered with many rows per run and key: a sample, evenly over the series' steps.
    """
    SLICED = "sliced"
    """
    Every step of a series short enough to draw whole; of a longer one, the lowest and the highest value in each slice of
    its steps, the slices the same for every series read together, so what is drawn of it hides none of its spikes.

    The database reads every step, and sends back two rows a slice (`slice_low_column`): `DataStore.fetch_metric_slices`
    answers it, not `fetch_metrics`.
    """
    LATEST = "latest"
    FIRST = "first"
    MIN = "min"
    """The lowest value; of a value that stands for many samples (`LoggedMetrics.summaries`), the lowest of them."""
    MAX = "max"
    """The highest, as `MIN` is the lowest."""
    MEAN = "mean"
    STEP_MIN = "step_min"
    """Every step, as `HISTORY`, but each with the lowest sample taken there: for a chart that has yet to find a minimum of them."""
    STEP_MAX = "step_max"
    """As `STEP_MIN`, with the highest."""

    @property
    def keeps_every_step(self) -> bool:
        """Whether it is answered with a row for every step a series logged, however many."""
        return self in (MetricReduction.HISTORY, MetricReduction.STEP_MIN, MetricReduction.STEP_MAX)

    @property
    def reads_every_step(self) -> bool:
        """Whether answering reads every step of a series: all but the latest and the first, which are probes."""
        return self not in (MetricReduction.LATEST, MetricReduction.FIRST)


MIN_SAMPLE_SIZE: Final = 2
"""
The fewest values a `SAMPLED` read may be asked for.

A sample's spans of steps start at multiples of their width, so a series with steps both below 1 and above it needs two
of them however wide they are: a sample of one could never be made.
"""


DEFAULT_SLICES: Final = 500
"""The most slices a long series is cut into, unless a chart asks for more: about one for each pixel of a line chart."""


class MetricReductions(BaseModel, frozen=True, extra="forbid"):
    """
    How a chart reads each metric it draws from: `default` for every metric, unless `by_column` names it.

    A chart that reads one metric's latest value and another's whole series says so per column. A chart that reads
    every metric the same way need only set `default`.
    """

    default: MetricReduction = MetricReduction.HISTORY
    by_column: dict[str, MetricReduction] = Field(default_factory=dict)
    sample_size: int | None = Field(default=None, ge=MIN_SAMPLE_SIZE)
    """
    The most values `SAMPLED` reads of a long series, and `SLICED` of one too long to slice; `None` for the server's own
    (`DLBOARD_METRIC_SAMPLE_SIZE`).
    """
    slices: int = Field(default=DEFAULT_SLICES, ge=1)
    """The most slices `SLICED` cuts a series' steps into: one of at most twice as many values is read whole."""
    slice_average: float | None = Field(default=None, ge=0, lt=1)
    """
    What average of each slice `SLICED` reads too, if any (`slice_average_column`): its mean at 0, and above that the
    series smoothed with this weight, every value of it, as it stands at the slice's end.
    """

    def of(self, column: str) -> MetricReduction:
        """How the metric called `column` is read."""
        return self.by_column.get(column, self.default)

    @property
    def samples(self) -> bool:
        """Whether any metric may be read as a sample: `SAMPLED`, or `SLICED` and too long for it."""
        return not {MetricReduction.SAMPLED, MetricReduction.SLICED}.isdisjoint(
            (self.default, *self.by_column.values())
        )

    def __hash__(self) -> int:
        """As a frozen model's, but its columns' reductions too, which a dict cannot be: so a `DataRequest` is a key."""
        return hash(
            (
                self.default,
                frozenset(self.by_column.items()),
                self.sample_size,
                self.slices,
                self.slice_average,
            )
        )


class SliceAverage(NamedTuple):
    """An average of each slice of some metrics' steps (`MetricReductions.slice_average`)."""

    metrics: frozenset[str] | None
    """`None` for every metric."""
    smoothing: float


@dataclass(frozen=True)
class MetricSlicing:
    """How `DataStore.fetch_metric_slices` cuts what it reads: see `MetricReductions`, whose fields these are."""

    slices: int = DEFAULT_SLICES
    sample_size: int | None = None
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
    experiment_id: int
    """Experiment Id for the metric."""
    run_id: int
    """Run Id for the metric."""
    step: int
    """Step the metric was taken at."""
    timestamp_utc: AwareDatetime
    """Time recorded from the client."""
    summary: SampleSummary | None = None
    """The samples `value` is the mean of, if it stands for more than itself (`LoggedMetrics.summaries`)."""
    lowest: float | None = None
    """The lowest of those samples, for the database to find a series' own by: it cannot read a summary."""
    highest: float | None = None
    """The highest of them."""


SYSTEM_METRIC_PREFIX: Final = "system/"
"""
The keys a run's system metrics are logged under (`dlboard._telemetry.system`): `system/cpu.utilization`, ...

Their step is the run's training step when they were sampled (`Run.step`), as every metric's is.
"""


class LoggedMetrics(BaseModel, frozen=True, extra="ignore"):
    """A mapping of keys to values for a step. `extra="ignore"`: this crosses the wire -- see `dlboard._wire`."""

    metrics: dict[str, float | None] = {}
    """The k/v pairs of metric values."""
    histograms: dict[str, Histogram] = {}
    """The distributions logged at this step, by key. They ride the metrics batch; a server that predates them ignores the field."""
    summaries: dict[str, SampleSummary] = {}
    """
    The samples behind some of `metrics`, by key, whose value there is their mean: a system metric's, over the window it was
    sampled in. A server that predates them ignores the field, and keeps the means.
    """
    step: int
    """The step these metrics were logged at."""
    experiment_id: int
    """The experiment to associate with the metrics."""
    run_id: int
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

    @model_validator(mode="after")
    def _summaries_are_of_metrics(self) -> LoggedMetrics:
        if missing := sorted(self.summaries.keys() - self.metrics.keys()):
            msg = f"{missing} have a summary but no value: log the mean of the samples as the metric"
            raise ValueError(msg)
        return self

    def to_underlying(self) -> Iterator[UnderlyingMetricTableEntry]:
        """Convert a bulk metrics set into a table entry."""
        for key, value in self.metrics.items():
            summary = self.summaries.get(key)
            yield UnderlyingMetricTableEntry.model_construct(
                key=key,
                value=value,
                experiment_id=self.experiment_id,
                run_id=self.run_id,
                step=self.step,
                timestamp_utc=self.timestamp_utc,
                summary=summary,
                lowest=summary and summary.values[0],
                highest=summary and summary.values[-1],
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


class SeriesBand(NamedTuple):
    """
    The spread of a group of keys' values over one cell of steps of one run.

    `count` is how many of the group's keys logged a number in the cell (each key's newest write in it). The other
    statistics are of those numbers: the nearest-rank minimum, 25th percentile, median, 75th percentile and maximum,
    and their mean, with the key that logged the minimum and the one that logged the maximum. `step` is the last
    step of the cell. `group` is the label the keys were grouped under (`""` for keys grouped as one).

    `DataStore.fetch_sample_spread`'s are of one key's samples instead: `group` is the key, `count` how many samples, and no
    key is named at the extremes.
    """

    run_id: int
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
