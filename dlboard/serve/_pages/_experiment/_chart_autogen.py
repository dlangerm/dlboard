"""
Pure helpers for turning metric/artifact key naming conventions into chart panels.

Lightning-style keys look like `split/metric_name/threshold` (or `split_metric_name_threshold`).
Splitting on a delimiter and grouping by the first (prefix) or last (suffix) segment gives a
decent default panel layout for a brand-new experiment, and the same grouping logic powers
"suggest a chart for this uncharted key" once the user has started customizing the view.
"""

from __future__ import annotations

import re
import typing
from collections import Counter
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Literal

from dlboard import models
from dlboard.plugins.charts.bar_chart import BarChart
from dlboard.plugins.charts.console import ConsoleChart
from dlboard.plugins.charts.file_list import FileListChart
from dlboard.plugins.charts.git_diff import GitDiffChart
from dlboard.plugins.charts.histogram import HistogramChart
from dlboard.plugins.charts.image_series import ImageChart
from dlboard.plugins.charts.line_chart import DEFAULT_MAX_METRICS, LineChart
from dlboard.plugins.charts.plotly_chart import PlotlyChart
from dlboard.plugins.charts.run_context import RunContextChart
from dlboard.plugins.charts.sample_spread import SampleSpreadChart
from dlboard.plugins.charts.series_band import SeriesBandChart
from dlboard.serve._pages._experiment._page_model import UNGROUPED_TAB

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from pydantic import BaseModel

    from dlboard.serve._pages._experiment._column_catalog import ColumnCatalog

SplitMode = Literal["prefix", "suffix"]

# Artifact-derived panels always get this suffix, so they can never collide with a same-named
# metric panel even when the prefix/suffix grouping produces the same group name for both.
ARTIFACT_PANEL_SUFFIX = " (artifacts)"
HISTOGRAM_PANEL_SUFFIX = " (histograms)"
"""The same, for histograms."""


class AutoTab(StrEnum):
    """The tab auto-generate puts a panel on, by what the panel charts, in the order the tabs are listed."""

    METRICS = UNGROUPED_TAB
    """The page's default tab, which a page opens on: the metrics logged in training."""
    ARTIFACTS = "Artifacts"
    HISTOGRAMS = "Histograms"
    SYSTEM = "System"
    """The metrics a run samples of the machine it runs on (`models.SYSTEM_METRIC_PREFIX`)."""
    RUN = "Run"
    """What produced each run, what it printed, and how far through its epochs it is."""


class MetricShape(StrEnum):
    """How a metric was logged, which says what chart draws it."""

    SERIES = "series"
    """A value at each of many steps: a line."""
    SINGLE = "single"
    """One value a run (a test-set score): a bar for each."""
    SAMPLED = "sampled"
    """Values that each stand for a window of samples (`Run.log_samples`, a system metric): their spread, of one window too."""


class PanelTarget(typing.NamedTuple):
    """A panel charts are put in: its name, and the tab it is made on if the page has no panel of that name yet."""

    name: str
    tab: AutoTab = AutoTab.METRICS


RUN_CONTEXT_PANEL: Final = PanelTarget("Run context", AutoTab.RUN)
"""The panel auto-generate puts the chart of what produced each run in: a chart of the runs, of no key's group."""
CONSOLE_PANEL: Final = PanelTarget("Console", AutoTab.RUN)
"""The panel of what each run printed (`models.CONSOLE_KEY`), a key with no group of its own."""
PROGRESS_PANEL: Final = PanelTarget("Progress", AutoTab.RUN)
"""The panel of each run's epoch against its step (`is_epoch`)."""
SYSTEM_PANEL: Final = PanelTarget("System", AutoTab.SYSTEM)
"""The panel of every system metric, however the rest are grouped: their keys say what they measure, not a split."""
EPOCH_METRIC: Final = "epoch"
"""The last part of the name an epoch is logged under: bookkeeping for an x axis, not a training metric."""


def is_epoch(key: str) -> bool:
    """
    Whether the metric `key` counts epochs: `epoch` as Lightning logs it, `train/epoch` as Hugging Face's Trainer does, or `Epoch`.

    Its last part by `/`, whatever the delimiter grouping the rest: a delimiter of `_` would read Lightning's
    `loss_epoch` (a loss, per epoch) as one.
    """
    return key.rpartition("/")[2].lower() == EPOCH_METRIC


RUN_CONTEXT_LABEL: Final = "run context"
"""What that chart is listed as, where the others are listed by the key they chart."""

# Keys the delimiter doesn't actually split (no delimiter configured, or the key doesn't contain
# it) all land together in this one shared panel, rather than each getting its own single-chart
# panel.
AUTO_OPEN_MAX_CHARTS: typing.Final = 12
"""
The most charts a panel can hold and still be opened for you by auto-generate. Mounting a panel costs
about 40 ms per chart in the browser, so a panel of a hundred stays closed -- its header says how many
charts it holds -- until you open it, instead of making the whole page wait for it.
"""

UNGROUPED_GROUP_NAME = "Ungrouped"

# Suffixes `pytorch_lightning` appends to a logged metric's name when it's aggregated per-epoch or
# reported per-step (e.g. `self.log(name, ..., on_step=True, on_epoch=True)` ships both
# `<name>_step` and `<name>_epoch`). Distinct from the user-configurable delimiter/mode grouping
# above -- these are fixed, and only ever applied for experiments logged through
# `DLBoardLogger` (see `ExperimentSource.PYTORCH_LIGHTNING`).
_LIGHTNING_GRANULARITY_SUFFIXES: typing.Final = {"_epoch": "epoch", "_step": "step"}


def lightning_granularity(key: str) -> str | None:
    """The lightning step/epoch granularity `key` carries, if any, e.g. `"epoch"` for `loss_epoch`."""
    for suffix, granularity in _LIGHTNING_GRANULARITY_SUFFIXES.items():
        if key.endswith(suffix) and len(key) > len(suffix):
            return granularity
    return None


def split_group_name(key: str, delimiter: str, mode: SplitMode) -> str:
    """
    The panel-group name for `key`: its first (prefix) or last (suffix) delimited segment.

    Keys with nothing to split on (no delimiter configured, or the delimiter isn't present in
    the key) all collapse to `UNGROUPED_GROUP_NAME` instead of each getting their own panel.
    """
    if not delimiter:
        return UNGROUPED_GROUP_NAME
    parts = [p for p in key.split(delimiter) if p]
    if len(parts) <= 1:
        return UNGROUPED_GROUP_NAME
    return parts[0] if mode == "prefix" else parts[-1]


def panel_name_for_group(group: str, kind: models.ColumnKind, *, granularity: str | None = None) -> str:
    """
    The target panel name for a group, disambiguated by kind so metric/artifact/histogram panels never collide.

    `granularity` (a lightning step/epoch tag from `lightning_granularity`) further splits the
    group's panel in two, so step-logged and epoch-logged variants of the same metric land in
    adjacent but distinct panels instead of competing for one.
    """
    match kind:
        case models.ColumnKind.ARTIFACT:
            name = f"{group}{ARTIFACT_PANEL_SUFFIX}"
        case models.ColumnKind.HISTOGRAM:
            name = f"{group}{HISTOGRAM_PANEL_SUFFIX}"
        case (
            models.ColumnKind.METRIC
            | models.ColumnKind.HPARAM
            | models.ColumnKind.GROUPING
            | models.ColumnKind.LAYER
            | models.ColumnKind.SERIES_BAND
            | models.ColumnKind.SLICE
            | models.ColumnKind.FAMILY
            | models.ColumnKind.CLAIMED
            | models.ColumnKind.RUN_CONTEXT
        ):
            name = group
    return f"{name} ({granularity})" if granularity else name


def metric_panel(key: str, delimiter: str, mode: SplitMode, *, lightning: bool = False) -> PanelTarget:
    """
    The panel a chart of the metric `key` goes in: its group's, unless it is a system metric or the epoch.

    A group (`split_group_name`) is split by its Lightning granularity if `lightning` (`lightning_granularity`). A system
    metric and the epoch have panels of their own, as what they measure is not a split of training.
    """
    if is_epoch(key):
        return PROGRESS_PANEL
    if key.startswith(models.SYSTEM_METRIC_PREFIX):
        return SYSTEM_PANEL
    group = split_group_name(key, delimiter, mode)
    granularity = lightning_granularity(key) if lightning else None
    return PanelTarget(panel_name_for_group(group, models.ColumnKind.METRIC, granularity=granularity))


def artifact_panel(key: str, delimiter: str, mode: SplitMode) -> PanelTarget:
    """
    The panel a chart of the artifact `key` goes in: its group's, on the artifacts tab.

    A run's uncommitted changes go beside the runs' context, as part of what produced them, and its console output in a
    panel of its own beside them.
    """
    match key:
        case models.RUN_CONTEXT_DIFF_KEY:
            return RUN_CONTEXT_PANEL
        case models.CONSOLE_KEY:
            return CONSOLE_PANEL
        case _:
            group = split_group_name(key, delimiter, mode)
            return PanelTarget(panel_name_for_group(group, models.ColumnKind.ARTIFACT), AutoTab.ARTIFACTS)


def histogram_panel(key: str, delimiter: str, mode: SplitMode) -> PanelTarget:
    """The panel a chart of the histogram `key` goes in: its group's, on the histograms tab."""
    group = split_group_name(key, delimiter, mode)
    return PanelTarget(panel_name_for_group(group, models.ColumnKind.HISTOGRAM), AutoTab.HISTOGRAMS)


def _sample_spread(metrics: str) -> models.ChartInstance[typing.Any, typing.Any]:
    """The chart of the samples of `metrics`, a sampled metric's key or a family's template."""
    return models.ChartInstance(chart_type=SampleSpreadChart.name, parameters={"metrics": [metrics]})


def default_chart_for_metric(
    column: str, shape: MetricShape = MetricShape.SERIES
) -> models.ChartInstance[typing.Any, typing.Any]:
    """
    The sensible default chart for a metric column, by its `shape`.

    A line chart against `step`; a bar chart comparing the runs if each logged one value, as a line of a single point per
    run isn't a chart at all; and for a metric that is sampled a chart of its samples, from its first window.
    """
    match shape:
        case MetricShape.SERIES:
            return models.ChartInstance(
                chart_type=LineChart.name, parameters={"metrics": [column], "x_axis": "step"}
            )
        case MetricShape.SINGLE:
            return models.ChartInstance(
                chart_type=BarChart.name, parameters={"metrics": [column], "x_axis": "run_id"}
            )
        case MetricShape.SAMPLED:
            return _sample_spread(column)


def default_chart_for_histogram(key: str) -> models.ChartInstance[typing.Any, typing.Any]:
    """The default chart for a histogram key: its heatmap, the view that shows the whole distribution over steps."""
    return models.ChartInstance(chart_type=HistogramChart.name, parameters={"key": key})


ARTIFACT_CHART_TYPES: typing.Final[tuple[type[models.ChartType[typing.Any, typing.Any, typing.Any]], ...]] = (
    GitDiffChart,
    RunContextChart,
    ConsoleChart,
    FileListChart,
    PlotlyChart,
    ImageChart,
)
"""
The built-in chart types auto-generate may give an artifact key, or the runs' context, most specific first: a run's
uncommitted changes are drawn as a diff (beside the runs' context, `RUN_CONTEXT_PANEL`), and a file is marked as one by
its tag, which a file named like an image could otherwise be mistaken for.
"""

_RUN_CONTEXT_CHARTS: Final = frozenset(c.name for c in ARTIFACT_CHART_TYPES if c.can_display_run_context())
"""The chart types that display the runs' context: an artifact one of them claims is charted with the rest of it."""


def default_artifact_chart(artifact: models.Artifact) -> str | None:
    """
    The name of the chart type that displays `artifact` by default, or `None` if none of the built-in ones can.

    Each chart type says what it can display (`models.ChartType.can_display_artifact`), so an artifact no
    chart type claims gets no generated chart instead of one that can't show it.
    """
    return next((c.name for c in ARTIFACT_CHART_TYPES if c.can_display_artifact(artifact)), None)


def default_run_context_chart() -> models.ChartInstance[typing.Any, typing.Any] | None:
    """
    The chart of what produced each run, of the first built-in chart type that displays it, or `None` if none does.

    Each chart type says whether it can (`models.ChartType.can_display_run_context`), as it says which artifacts it displays.
    """
    return next(
        (
            models.ChartInstance(chart_type=c.name)
            for c in ARTIFACT_CHART_TYPES
            if c.can_display_run_context()
        ),
        None,
    )


class ArtifactChart(typing.NamedTuple):
    """A default chart for some artifact keys, and what to call it."""

    label: str
    """The key it charts, or for a directory of files the prefix it charts (`checkpoints/`)."""
    group_key: str
    """One real key it covers, which decides the panel it lands in (`split_group_name`)."""
    chart: models.ChartInstance[typing.Any, typing.Any]


def default_artifact_charts(keys: typing.Iterable[str], catalog: ColumnCatalog) -> list[ArtifactChart]:
    """
    The default charts for artifact `keys`: one each, except that files in one directory share a chart.

    Files are logged one key apiece (`checkpoints/epoch=3-step=300.ckpt`), so a long run gives hundreds
    of keys that are really one list. A single chart over the directory (`checkpoints/`) shows them
    together, grouped and paged, and includes any logged later.

    An image's overlays (`overlay_key`: its key plus `OVERLAY_KEY_SUFFIX`, then a name if it has several) are drawn over
    it by its chart, in key order, rather than charted on their own. A run's uncommitted changes are listed by the chart
    of the runs' context (`default_run_context_chart`), rather than by one of their own.

    A chart is found by its label, so no two share one. A key ending in `/` is refused where it is logged, but one stored
    before then would share its label with the directory it names: that directory's files are charted one apiece.
    """
    keys = list(keys)
    not_listed = {key for key in keys if catalog.artifact_chart_types[key] != FileListChart.name}
    images = {key for key in keys if catalog.artifact_chart_types[key] == ImageChart.name}
    drawn_over_images = {
        key
        for key in catalog.artifacts
        if (parsed := models.OverlayKey.parse(key)) and parsed.image_key in images
    }
    charts: list[ArtifactChart] = []
    directories: set[str] = set()
    for key in keys:
        chart_type = catalog.artifact_chart_types[key]
        if key in drawn_over_images or chart_type in _RUN_CONTEXT_CHARTS:
            continue
        directory = key.rpartition("/")[0]
        if chart_type != FileListChart.name or not directory or f"{directory}/" in not_listed:
            # A Plotly template bound to metrics reads them with it: its chart names them (#620).
            metrics = catalog.template_metrics.get(key, ()) if chart_type == PlotlyChart.name else ()
            parameters = {"key": key, **({"metrics": list(metrics)} if metrics else {})}
            charts.append(
                ArtifactChart(key, key, models.ChartInstance(chart_type=chart_type, parameters=parameters))
            )
        elif (prefix := f"{directory}/") not in directories:
            directories.add(prefix)
            charts.append(
                ArtifactChart(
                    prefix,
                    key,
                    models.ChartInstance(chart_type=chart_type, parameters={"key_prefix": prefix}),
                )
            )
    return charts


class ClaimedChart(typing.NamedTuple):
    """A chart a chart type made of some keys it claimed (`models.ChartType.claim_keys`)."""

    key: str
    """The first key it covers: what it is listed as, and whose panel it lands in."""
    kind: Literal[models.ColumnKind.METRIC, models.ColumnKind.ARTIFACT]
    """The kind of that key, which names the panel (`panel_name_for_group`)."""
    chart: models.ChartInstance[typing.Any, typing.Any]
    metrics: frozenset[str]
    """Every metric it charts."""
    artifacts: frozenset[str]
    """Every artifact key it charts."""

    def panel(self, delimiter: str, mode: SplitMode) -> PanelTarget:
        """The panel it lands in: that of its first key."""
        match self.kind:
            case models.ColumnKind.METRIC:
                return metric_panel(self.key, delimiter, mode)
            case models.ColumnKind.ARTIFACT:
                return artifact_panel(self.key, delimiter, mode)


def claimed_charts(metrics: typing.Sequence[str], artifacts: typing.Sequence[str]) -> list[ClaimedChart]:
    """
    The charts the registered chart types claim of these keys (`models.ChartType.claim_keys`), in the order they registered.

    Each is offered the keys none before it claimed, and a claim of a key it was not offered (or of none) is refused, so
    a key is charted once.
    """
    free_metrics, free_artifacts = set(metrics), set(artifacts)
    claimed: list[ClaimedChart] = []
    for chart_type in models.ChartTypeRegistry.chart_types():
        offered = [k for k in metrics if k in free_metrics], [k for k in artifacts if k in free_artifacts]
        for claim in chart_type.claim_keys(*offered):
            if not claim.metrics <= free_metrics or not claim.artifacts <= free_artifacts:
                continue
            first = next((k for k in metrics if k in claim.metrics), None)
            key, kind = (
                (first, models.ColumnKind.METRIC)
                if first is not None
                else (next((k for k in artifacts if k in claim.artifacts), None), models.ColumnKind.ARTIFACT)
            )
            if key is None:
                continue
            free_metrics -= claim.metrics
            free_artifacts -= claim.artifacts
            parameters: BaseModel = claim.parameters
            chart = models.ChartInstance(
                chart_type=chart_type.name, parameters=parameters.model_dump(mode="json")
            )
            claimed.append(ClaimedChart(key, kind, chart, claim.metrics, claim.artifacts))
    return claimed


FAMILY_MIN_KEYS: Final = 3
"""How many metrics must share a template (`metric_families`) before autogen charts them together (`family_charts`)."""


def _templates(key: str, delimiter: str) -> list[str]:
    """
    The templates `key` may be one of a family by: its digits, and the last segment of a key at least three deep.

    `layer_#/grad_norm` (`models.family_template`) stands for the digits, `test/f1/*` for the classes of a metric: never the
    metrics of a split (`train/*`).
    """
    digits = models.family_template(key)
    segments = key.split(delimiter) if delimiter and not models.KeyPatterns((key,)).wildcards else list[str]()
    return [
        *([digits] if digits != key else []),
        *([delimiter.join([*segments[:-1], "*"])] if len(segments) >= 3 else []),  # noqa: PLR2004 -- a class of a metric
    ]


def metric_families(keys: typing.Sequence[str], delimiter: str) -> dict[str, list[str]]:
    """
    The families of `keys`: each template that at least `FAMILY_MIN_KEYS` of them share, with the keys it names.

    A template names its keys and no others, so the chart it makes charts nothing else: digits only ever stand for
    digits, and a family of a key's last segment is one only if no deeper key starts as they do (`test/f1/*` would name
    `test/f1/cat/top5` too). A key is of one family at most, the largest it is in.
    """
    by_template: dict[str, list[str]] = {}
    for key in keys:
        for template in _templates(key, delimiter):
            by_template.setdefault(template, []).append(key)
    # How many keys start with each prefix a segment family's template has, to tell whether it names only its own.
    under = Counter(
        delimiter.join(segments[:depth]) + delimiter
        for segments in (key.split(delimiter) for key in keys if delimiter)
        for depth in range(1, len(segments))
    )
    families: dict[str, list[str]] = {}
    claimed: set[str] = set()
    for template, members in sorted(by_template.items(), key=lambda item: (-len(item[1]), item[0])):
        exact = not template.endswith("*") or under[template[:-1]] == len(members)
        if len(members) >= FAMILY_MIN_KEYS and exact and claimed.isdisjoint(members):
            families[template] = members
            claimed.update(members)
    return families


def family_panel(template: str, delimiter: str, mode: SplitMode) -> PanelTarget:
    """The panel a family's chart lands in: that of what its template names, less a class's wildcard (`test/f1`)."""
    return metric_panel(template.removesuffix(f"{delimiter}*"), delimiter, mode)


CLASS_CHARTS_MAX: Final = 50
"""
Most classes of a metric (`test/f1/*`) logged as series that autogen charts a class each: a class is compared across runs
one at a time, where one chart of every class would draw a line per class and run. Past this they are a band, as any
family of that many series.
"""


def family_charts(
    template: str, members: typing.Sequence[str], shape: MetricShape
) -> list[models.ChartInstance[typing.Any, typing.Any]]:
    """
    The charts of the family of `members` that `template` names, in place of a chart of each, by the family's shape.

    A bar chart of each run's value of each if they are single values. As series, the classes of a metric (a template of
    a key's last segment, `test/f1/*`) are a line chart each, up to `CLASS_CHARTS_MAX`; other families (`layer_#/grad_norm`)
    are one line chart of all of them, and past what a line chart draws (`DEFAULT_MAX_METRICS`) a band of their spread.
    Sampled ones (a system metric's, a GPU each) are one chart of their samples, as many as it draws.
    """
    if shape is MetricShape.SAMPLED and len(members) <= DEFAULT_MAX_METRICS:
        return [_sample_spread(template)]
    if shape is MetricShape.SINGLE:
        return [models.ChartInstance(chart_type=BarChart.name, parameters={"metrics": [template]})]
    if template.endswith("*") and len(members) <= CLASS_CHARTS_MAX:
        return [default_chart_for_metric(member, shape) for member in members]
    if len(members) <= DEFAULT_MAX_METRICS:
        return [
            models.ChartInstance(
                chart_type=LineChart.name, parameters={"metrics": [template], "x_axis": "step"}
            )
        ]
    return [models.ChartInstance(chart_type=SeriesBandChart.name, parameters={"metrics": [template]})]


def _exclude_pattern(word: str) -> re.Pattern[str]:
    """A word as a pattern on a whole name: a plain word matches anywhere in it, and `*` matches any run of characters."""
    body = ".*".join(re.escape(part) for part in word.strip().lower().split("*"))
    return re.compile(body if "*" in word else f".*{body}.*", re.DOTALL)


class KeyFilter(typing.NamedTuple):
    """
    Which keys a list keeps, by the key or the panel it goes in: the suggestions drawer's and auto-generate's alike.

    A key is kept when its name or its panel's contains `needle` (ignoring case), and neither matches a pattern of
    `excluded`.
    """

    needle: str = ""
    excluded: tuple[re.Pattern[str], ...] = ()

    @classmethod
    def of(cls, text: str | None, exclude: str | None) -> KeyFilter:
        """The filter typed: `text` to look for, and `exclude` as comma-separated patterns (`grad, val/*`)."""
        words = (exclude or "").split(",")
        return cls(
            (text or "").strip().lower(), tuple(_exclude_pattern(word) for word in words if word.strip())
        )

    def keeps(self, key: str, panel_name: str) -> bool:
        names = (key.lower(), panel_name.lower())
        return any(self.needle in name for name in names) and not any(
            pattern.fullmatch(name) for pattern in self.excluded for name in names
        )


class PanelKeys(typing.NamedTuple):
    """The keys auto-generate charts in one panel, each with its kind, and the tab the panel goes on."""

    tab: AutoTab
    keys: list[tuple[str, models.ColumnKind]]


PanelGroups = dict[str, PanelKeys]
"""The panels auto-generate would make, by name."""


def group_keys_into_panels(  # noqa: PLR0913
    catalog: ColumnCatalog,
    *,
    delimiter: str,
    mode: SplitMode,
    lightning: bool = False,
    keep: KeyFilter = KeyFilter(),  # noqa: B008 -- immutable
    claims: typing.Sequence[ClaimedChart] = (),
) -> PanelGroups:
    """
    Every known metric/artifact key, grouped by `delimiter`/`mode` under the panel it'd land in, tab by tab (`AutoTab`).

    Metric keys and artifact keys are grouped independently, so a metric group and an artifact
    group with the same name still land in two distinct panels (see `panel_name_for_group`).
    `lightning` further splits each metric group by step/epoch granularity (see
    `lightning_granularity`) -- only meaningful for experiments logged through `DLBoardLogger`, so
    callers should gate it on `ExperimentSource.PYTORCH_LIGHTNING`.
    Only the keys `keep` keeps are grouped, so a panel it leaves empty is not there at all.
    """
    # The panels of no key's group come in this order on their tabs: the runs' context first, then what they printed.
    panels: PanelGroups = {
        fixed.name: PanelKeys(fixed.tab, [])
        for fixed in (RUN_CONTEXT_PANEL, CONSOLE_PANEL, PROGRESS_PANEL, SYSTEM_PANEL)
    }

    def put(panel: PanelTarget, key: str, kind: models.ColumnKind) -> None:
        panels.setdefault(panel.name, PanelKeys(panel.tab, [])).keys.append((key, kind))

    if catalog.run_context and default_run_context_chart() is not None:
        put(RUN_CONTEXT_PANEL, RUN_CONTEXT_LABEL, models.ColumnKind.RUN_CONTEXT)
    covered = frozenset[str]().union(*(claim.metrics for claim in claims))
    families = {
        t: keys for t, keys in metric_families(catalog.metrics, delimiter).items() if covered.isdisjoint(keys)
    }
    in_family = {key for members in families.values() for key in members}
    for column in catalog.metrics:
        if column not in in_family and column not in covered:
            put(metric_panel(column, delimiter, mode, lightning=lightning), column, models.ColumnKind.METRIC)
    for template in families:
        put(family_panel(template, delimiter, mode), template, models.ColumnKind.FAMILY)
    for claim in claims:
        put(claim.panel(delimiter, mode), claim.key, models.ColumnKind.CLAIMED)
    claimed_artifacts = frozenset[str]().union(*(claim.artifacts for claim in claims))
    unclaimed_artifacts = [key for key in catalog.artifact_chart_types if key not in claimed_artifacts]
    for artifact in default_artifact_charts(unclaimed_artifacts, catalog):
        put(artifact_panel(artifact.group_key, delimiter, mode), artifact.label, models.ColumnKind.ARTIFACT)
    for key in catalog.histograms:
        put(histogram_panel(key, delimiter, mode), key, models.ColumnKind.HISTOGRAM)
    kept = {
        name: PanelKeys(tab, [(key, kind) for key, kind in keys if keep.keeps(key, name)])
        for name, (tab, keys) in panels.items()
    }
    tabs = list(AutoTab)
    return dict(sorted(((n, p) for n, p in kept.items() if p.keys), key=lambda item: tabs.index(item[1].tab)))


def panel_to_open(panels: typing.Sequence[models.PanelInstance[typing.Any, typing.Any]]) -> list[str]:
    """The panels auto-generate leaves open: the first one small enough to render at once, or none."""
    return [p.name for p in panels if len(p.charts) <= AUTO_OPEN_MAX_CHARTS][:1]


AUTO_MAX_CHARTS: Final = 1000
"""
Most charts auto-generate makes at once. Keys that are not one family, so cannot fold into one chart, would otherwise make a
chart each, and a page of thousands of charts. The keys left out stay uncharted, so "Suggest charts" still reaches them.
"""


def limit_panel_groups(groups: PanelGroups, limit: int = AUTO_MAX_CHARTS) -> tuple[PanelGroups, int]:
    """
    At most `limit` charts of `groups`, and how many charts were left out.

    A family, an artifact or a histogram charts a whole family or a whole key (a family in one chart, or the classes of a
    metric in at most `CLASS_CHARTS_MAX`), so they are kept first and the metrics, a chart each, take what is left. What
    is kept stays in its order.
    """
    entries = [(panel, entry) for panel, (_tab, entries) in groups.items() for entry in entries]
    spend_first = sorted(range(len(entries)), key=lambda at: entries[at][1][1] is models.ColumnKind.METRIC)
    kept_at = set(spend_first[:limit])
    kept: PanelGroups = {}
    for at, (panel, entry) in enumerate(entries):
        if at in kept_at:
            kept.setdefault(panel, PanelKeys(groups[panel].tab, [])).keys.append(entry)
    return kept, len(entries) - len(kept_at)


def build_auto_panels(  # noqa: PLR0913
    catalog: ColumnCatalog,
    *,
    delimiter: str,
    mode: SplitMode,
    lightning: bool = False,
    keep: KeyFilter = KeyFilter(),  # noqa: B008 -- immutable
    shapes: Callable[[list[str]], Mapping[str, MetricShape]] = lambda _keys: {},
) -> list[models.PanelInstance[typing.Any, typing.Any]]:
    """
    A full set of panels for a brand-new (empty) view: one default chart per key `keep` keeps, grouped by panel.

    The panels are those of `group_keys_into_panels`.

    `shapes` says how the metrics given to it were logged (a series, where it does not). It is asked about the metrics
    that are charted, after `AUTO_MAX_CHARTS` has left the rest out, so judging a key's shape costs what the page shows.
    """
    claims = claimed_charts(catalog.metrics, list(catalog.artifact_chart_types))
    groups, _ = limit_panel_groups(
        group_keys_into_panels(
            catalog, delimiter=delimiter, mode=mode, lightning=lightning, keep=keep, claims=claims
        )
    )
    claimed = {claim.key: claim.chart for claim in claims}
    artifact_charts = {
        a.label: a.chart for a in default_artifact_charts(catalog.artifact_chart_types, catalog)
    }
    families = metric_families(catalog.metrics, delimiter)
    charted = [(key, kind) for _tab, entries in groups.values() for key, kind in entries]
    # A family is judged by one of its metrics: they share a name, and so how they were logged.
    shape_of = shapes(
        [
            *(key for key, kind in charted if kind is models.ColumnKind.METRIC),
            *(families[key][0] for key, kind in charted if kind is models.ColumnKind.FAMILY),
        ]
    )
    run_context = default_run_context_chart()

    def charts_for(key: str, kind: models.ColumnKind) -> list[models.ChartInstance[typing.Any, typing.Any]]:
        match kind:
            case models.ColumnKind.METRIC:
                return [default_chart_for_metric(key, shape_of.get(key, MetricShape.SERIES))]
            case models.ColumnKind.ARTIFACT:
                return [artifact_charts[key]]
            case models.ColumnKind.HISTOGRAM:
                return [default_chart_for_histogram(key)]
            case models.ColumnKind.FAMILY:
                return family_charts(key, families[key], shape_of.get(families[key][0], MetricShape.SERIES))
            case models.ColumnKind.CLAIMED:
                return [claimed[key]]
            case models.ColumnKind.RUN_CONTEXT if run_context is not None:
                return [run_context]
            case (
                models.ColumnKind.HPARAM
                | models.ColumnKind.GROUPING
                | models.ColumnKind.LAYER
                | models.ColumnKind.RUN_CONTEXT
                | models.ColumnKind.SERIES_BAND
                | models.ColumnKind.SLICE
            ):
                msg = f"no chart is generated for a {kind} key"
                raise ValueError(msg)

    return [
        models.PanelInstance(
            name=panel_name, tab=tab, charts=[chart for key, kind in keys for chart in charts_for(key, kind)]
        )
        for panel_name, (tab, keys) in groups.items()
    ]


class LoggedKeys(typing.NamedTuple):
    """Metric columns, artifact keys and histogram keys of a catalog, such as those no chart on a page references yet."""

    metrics: list[str]
    artifacts: list[str]
    histograms: list[str] = []  # noqa: RUF012 -- a NamedTuple field default; never mutated
    run_context: bool = False
    """Whether the runs recorded what produced them, and it is among these keys."""


def find_uncharted_keys(
    panels: typing.Iterable[models.PanelInstance[typing.Any, typing.Any]], catalog: ColumnCatalog
) -> LoggedKeys:
    """Diff every known metric/artifact key against what's already charted somewhere on the page."""
    charted_metrics: set[str] = set()
    charted_artifacts: set[str] = set()
    charted_prefixes: set[str] = set()
    charted_histograms: set[str] = set()
    charted_patterns: set[str] = set()
    charted_context = False
    for request in (chart.data_request() for panel in panels for chart in panel.charts):
        charted_metrics |= request.metrics
        charted_patterns |= {
            pattern for spread in (*request.series, *request.spreads) for pattern in spread.patterns
        }
        # A chart of a pattern (`test/f1/*`) charts the metrics it names; a chart of every metric (a table of `*`) charts
        # none of them in particular, so they are still auto-generated and suggested.
        charted_patterns |= set() if request.every_metric else request.metric_patterns
        charted_artifacts |= request.artifacts
        charted_prefixes |= request.artifact_prefixes
        charted_histograms |= request.histograms
        charted_context |= request.run_context

    covered = models.KeyPatterns(tuple(charted_patterns))
    return LoggedKeys(
        metrics=[c for c in catalog.metrics if c not in charted_metrics and not covered.matches(c)],
        artifacts=[
            k
            for k in catalog.artifact_chart_types
            if k not in charted_artifacts and not k.startswith(tuple(charted_prefixes))
        ],
        histograms=[k for k in catalog.histograms if k not in charted_histograms],
        run_context=catalog.run_context and not charted_context,
    )


def find_charted_keys(
    panels: typing.Iterable[models.PanelInstance[typing.Any, typing.Any]], catalog: ColumnCatalog
) -> LoggedKeys:
    """The catalog's keys that a chart in `panels` reads: every one `find_uncharted_keys` leaves out."""
    uncharted = find_uncharted_keys(panels, catalog)
    metrics, artifacts, histograms = (
        set(uncharted.metrics),
        set(uncharted.artifacts),
        set(uncharted.histograms),
    )
    return LoggedKeys(
        metrics=[k for k in catalog.metrics if k not in metrics],
        artifacts=[k for k in catalog.artifact_chart_types if k not in artifacts],
        histograms=[k for k in catalog.histograms if k not in histograms],
        run_context=catalog.run_context and not uncharted.run_context,
    )


SuggestionKind = Literal[
    models.ColumnKind.METRIC,
    models.ColumnKind.FAMILY,
    models.ColumnKind.CLAIMED,
    models.ColumnKind.ARTIFACT,
    models.ColumnKind.HISTOGRAM,
    models.ColumnKind.RUN_CONTEXT,
]
"""The kinds of key a `Suggestion` can be for, in the order the drawer lists them."""


class Suggestion(typing.NamedTuple):
    """One uncharted key, with the charts it would get if added (a family's may be several) and their target panel."""

    key: str
    kind: SuggestionKind
    panel_name: str
    charts: tuple[models.ChartInstance[typing.Any, typing.Any], ...]
    tab: str = AutoTab.METRICS
    """The tab its panel is made on, if the page has no panel of that name yet."""

    @classmethod
    def into(
        cls,
        key: str,
        kind: SuggestionKind,
        panel: PanelTarget,
        charts: typing.Iterable[models.ChartInstance[typing.Any, typing.Any]],
    ) -> Suggestion:
        """The suggestion of `charts` of `key`, into `panel`."""
        return cls(key, kind, panel.name, tuple(charts), panel.tab)

    @property
    def selection_value(self) -> str:
        """What a checkbox for this suggestion carries, and `parse_selection` reads back."""
        return f"{self.kind.value}:{self.key}"


class SuggestSort(StrEnum):
    """How the suggestions list is ordered."""

    NAME = "name"
    PANEL = "panel"


def parse_selection(values: typing.Iterable[str]) -> frozenset[tuple[models.ColumnKind, str]]:
    """The (kind, key) pairs behind checkbox values made by `Suggestion.selection_value`."""
    return frozenset(
        (models.ColumnKind(kind), key) for kind, _, key in (value.partition(":") for value in values)
    )


def visible_suggestions(
    suggestions: typing.Iterable[Suggestion], *, text: str, exclude: str = "", sort: SuggestSort
) -> list[Suggestion]:
    """The suggestions `KeyFilter.of(text, exclude)` keeps, by their key or target panel, in `sort` order."""
    keep = KeyFilter.of(text, exclude)
    matching = (s for s in suggestions if keep.keeps(s.key, s.panel_name))
    match sort:
        case SuggestSort.NAME:
            return sorted(matching, key=lambda s: s.key)
        case SuggestSort.PANEL:
            return sorted(matching, key=lambda s: (s.panel_name, s.key))


def family_suggestion(
    template: str,
    members: typing.Sequence[str],
    *,
    shapes: Mapping[str, MetricShape],
    delimiter: str,
    mode: SplitMode,
) -> Suggestion:
    """The suggestion of the family `template` names (`metric_families`): its charts by its shape (`family_charts`)."""
    return Suggestion.into(
        template,
        models.ColumnKind.FAMILY,
        family_panel(template, delimiter, mode),
        family_charts(template, members, shapes.get(members[0], MetricShape.SERIES)),
    )


def build_suggestions(  # noqa: PLR0913
    uncharted: LoggedKeys,
    catalog: ColumnCatalog,
    *,
    delimiter: str,
    mode: SplitMode,
    lightning: bool = False,
    shapes: Mapping[str, MetricShape] = MappingProxyType({}),
) -> list[Suggestion]:
    """
    Turn uncharted keys into ready-to-add `Suggestion`s, grouped the same way as auto-populate.

    `shapes` says how metrics were logged (a series, where it does not), and `catalog` which chart type displays each
    artifact key, exactly as they do for `build_auto_panels`. A family of the catalog's metrics (`metric_families`) none of
    which is charted yet is one chart suggested for all of them (the key of a `FAMILY` suggestion is its template), not a
    chart each.
    Keys a registered chart type claims (`claimed_charts`) are suggested as its charts, before any of this.
    """
    claims = claimed_charts(uncharted.metrics, uncharted.artifacts)
    claimed_metrics = frozenset[str]().union(*(claim.metrics for claim in claims))
    claimed_artifacts = frozenset[str]().union(*(claim.artifacts for claim in claims))
    left = set(uncharted.metrics) - claimed_metrics
    families = {
        t: keys for t, keys in metric_families(catalog.metrics, delimiter).items() if left.issuperset(keys)
    }
    folded = claimed_metrics.union(*families.values())
    suggestions = [
        Suggestion.into(
            column,
            models.ColumnKind.METRIC,
            metric_panel(column, delimiter, mode, lightning=lightning),
            [default_chart_for_metric(column, shapes.get(column, MetricShape.SERIES))],
        )
        for column in uncharted.metrics
        if column not in folded
    ]
    suggestions.extend(
        family_suggestion(template, members, shapes=shapes, delimiter=delimiter, mode=mode)
        for template, members in families.items()
    )
    suggestions.extend(
        Suggestion.into(claim.key, models.ColumnKind.CLAIMED, claim.panel(delimiter, mode), [claim.chart])
        for claim in claims
    )
    suggestions.extend(
        Suggestion.into(
            artifact.label,
            models.ColumnKind.ARTIFACT,
            artifact_panel(artifact.group_key, delimiter, mode),
            [artifact.chart],
        )
        for artifact in default_artifact_charts(
            [k for k in uncharted.artifacts if k not in claimed_artifacts], catalog
        )
    )
    suggestions.extend(
        Suggestion.into(
            key,
            models.ColumnKind.HISTOGRAM,
            histogram_panel(key, delimiter, mode),
            [default_chart_for_histogram(key)],
        )
        for key in uncharted.histograms
    )
    if uncharted.run_context and (run_context := default_run_context_chart()) is not None:
        suggestions.append(
            Suggestion.into(
                RUN_CONTEXT_LABEL, models.ColumnKind.RUN_CONTEXT, RUN_CONTEXT_PANEL, [run_context]
            )
        )
    return suggestions


def suggestions_for_panel(
    suggestions: typing.Iterable[Suggestion],
    panel: models.PanelInstance[typing.Any, typing.Any],
    charted: typing.Iterable[Suggestion],
) -> list[Suggestion]:
    """
    The `suggestions` related to `panel`, each moved into it.

    A suggestion is related when it would land in the panel of `panel`'s name, or beside a key `panel` already charts
    (`charted` is what `build_suggestions` makes of those keys, so it groups them the same way). A panel named by hand
    shares its charts' groups rather than its name, and one that charts nothing and is named after no group gets every
    suggestion.
    """
    suggestions = list(suggestions)
    groups = {panel.name, *(s.panel_name for s in charted)}
    related = [s for s in suggestions if s.panel_name in groups]
    moved = related if related or panel.charts else suggestions
    return [s._replace(panel_name=panel.name, tab=panel.tab) for s in moved]
