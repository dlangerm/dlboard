"""Tests for auto-generating chart panels from metric/artifact key naming conventions."""

from __future__ import annotations

import typing
from collections import Counter

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from pydantic import BaseModel

from dlboard.models import (
    CONSOLE_KEY,
    FILE_KIND_TAG,
    OVERLAY_KEY_SUFFIX,
    PLOTLY_DATA_EXTENSION,
    PLOTLY_FIGURE_EXTENSION,
    RUN_CONTEXT_DIFF_KEY,
    Artifact,
    WindowStatistic,
    overlay_key,
)
from dlboard.models._view import ChartInstance, ColumnKind, PanelInstance
from dlboard.plugins.charts.bar_chart import BarChart
from dlboard.plugins.charts.console import ConsoleChart
from dlboard.plugins.charts.file_list import FileListChart
from dlboard.plugins.charts.histogram import HistogramChart
from dlboard.plugins.charts.image_series import ImageChart
from dlboard.plugins.charts.line_chart import DEFAULT_MAX_METRICS, LineChart
from dlboard.plugins.charts.run_context import RunContextChart
from dlboard.plugins.charts.series_band import SeriesBandChart, SeriesBandSettings
from dlboard.serve._pages._experiment import _chart_autogen as autogen
from dlboard.serve._pages._experiment._column_catalog import ColumnCatalog

if typing.TYPE_CHECKING:
    from collections.abc import Iterable

HistogramChart.register(allow_override=True)
LineChart.register(allow_override=True)
SeriesBandChart.register(allow_override=True)
ImageChart.register(allow_override=True)
BarChart.register(allow_override=True)
FileListChart.register(allow_override=True)
RunContextChart.register(allow_override=True)
ConsoleChart.register(allow_override=True)


def _panel(name: str, *charts: ChartInstance[object, object]) -> PanelInstance[object, object]:
    return PanelInstance[object, object](name=name, charts=list(charts))


def _line(column: str, x_axis: str = "step") -> ChartInstance[object, object]:
    return ChartInstance[object, object](chart_type="line", parameters={"column": column, "x_axis": x_axis})


class _Drawn(BaseModel, extra="ignore"):
    metrics: list[str]


def _drawn(chart: ChartInstance[typing.Any, typing.Any]) -> str:
    """The metric a generated chart draws, or the pattern of the family it draws."""
    return _Drawn.model_validate(chart.parameters).metrics[0]


def _image(key: str) -> ChartInstance[object, object]:
    return ChartInstance[object, object](chart_type="image", parameters={"key": key})


# ---- split_group_name ----


@pytest.mark.parametrize(
    ("key", "delimiter", "mode", "expected"),
    [
        pytest.param("train/loss/mean", "/", "prefix", "train", id="prefix"),
        pytest.param("train/loss/mean", "/", "suffix", "mean", id="suffix"),
        pytest.param("val_accuracy_top1", "_", "prefix", "val", id="underscore-prefix"),
        pytest.param("val_accuracy_top1", "_", "suffix", "top1", id="underscore-suffix"),
        pytest.param("/train/loss/", "/", "prefix", "train", id="ignores-leading-delimiter"),
        pytest.param("/train/loss/", "/", "suffix", "loss", id="ignores-trailing-delimiter"),
    ],
)
def test_split_group_name_takes_the_prefix_or_suffix_around_the_delimiter(
    key: str, delimiter: str, mode: typing.Literal["prefix", "suffix"], expected: str
) -> None:
    assert autogen.split_group_name(key, delimiter, mode) == expected


def test_split_group_name_groups_undelimited_keys_together() -> None:
    """A key with no delimiter to split on shouldn't get its own single-chart panel."""
    assert autogen.split_group_name("loss", "/", "prefix") == autogen.UNGROUPED_GROUP_NAME
    assert autogen.split_group_name("loss", "/", "suffix") == autogen.UNGROUPED_GROUP_NAME
    assert autogen.split_group_name("accuracy", "/", "prefix") == autogen.split_group_name(
        "loss", "/", "prefix"
    )


def test_split_group_name_empty_delimiter_groups_everything_together() -> None:
    assert autogen.split_group_name("train/loss", "", "prefix") == autogen.UNGROUPED_GROUP_NAME
    assert autogen.split_group_name("val/acc", "", "prefix") == autogen.UNGROUPED_GROUP_NAME


# ---- lightning_granularity ----


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        pytest.param("train_loss_epoch", "epoch", id="epoch-suffix"),
        pytest.param("train_loss_step", "step", id="step-suffix"),
        pytest.param("train_loss", None, id="no-suffix"),
        # A bare `_step`/`_epoch` key isn't a suffixed metric name -- there's no base name left.
        pytest.param("_step", None, id="suffix-is-the-whole-key"),
        pytest.param("_epoch", None, id="epoch-is-the-whole-key"),
    ],
)
def test_lightning_granularity_reads_only_a_real_step_or_epoch_suffix(key: str, expected: str | None) -> None:
    assert autogen.lightning_granularity(key) == expected


# ---- panel_name_for_group ----


def test_panel_name_for_group_metric_is_unchanged() -> None:
    assert autogen.panel_name_for_group("train", ColumnKind.METRIC) == "train"


def test_panel_name_for_group_artifact_gets_disambiguating_suffix() -> None:
    assert (
        autogen.panel_name_for_group("train", ColumnKind.ARTIFACT) == f"train{autogen.ARTIFACT_PANEL_SUFFIX}"
    )
    assert autogen.panel_name_for_group("train", ColumnKind.ARTIFACT) != autogen.panel_name_for_group(
        "train", ColumnKind.METRIC
    )


def test_panel_name_for_group_granularity_splits_the_panel() -> None:
    assert autogen.panel_name_for_group("train", ColumnKind.METRIC, granularity="epoch") == "train (epoch)"
    assert autogen.panel_name_for_group("train", ColumnKind.METRIC, granularity="step") == "train (step)"
    assert autogen.panel_name_for_group("train", ColumnKind.METRIC, granularity=None) == "train"


# ---- build_auto_panels ----


def test_build_auto_panels_groups_metrics_by_prefix() -> None:
    catalog = ColumnCatalog(metrics=("train/loss", "train/acc", "val/loss"))
    panels = autogen.build_auto_panels(catalog, delimiter="/", mode="prefix")

    by_name = {p.name: p for p in panels}
    assert set(by_name) == {"train", "val"}
    assert {_drawn(c) for c in by_name["train"].charts} == {"train/loss", "train/acc"}
    assert {_drawn(c) for c in by_name["val"].charts} == {"val/loss"}


def test_build_auto_panels_groups_metrics_by_suffix() -> None:
    catalog = ColumnCatalog(metrics=("train/loss", "val/loss", "val/acc"))
    panels = autogen.build_auto_panels(catalog, delimiter="/", mode="suffix")

    by_name = {p.name: p for p in panels}
    assert set(by_name) == {"loss", "acc"}
    assert {_drawn(c) for c in by_name["loss"].charts} == {"train/loss", "val/loss"}


def test_build_auto_panels_groups_undelimited_metrics_into_one_shared_panel() -> None:
    catalog = ColumnCatalog(metrics=("loss", "accuracy", "train/lr"))
    panels = autogen.build_auto_panels(catalog, delimiter="/", mode="prefix")

    by_name = {p.name: p for p in panels}
    assert set(by_name) == {autogen.UNGROUPED_GROUP_NAME, "train"}
    assert {_drawn(c) for c in by_name[autogen.UNGROUPED_GROUP_NAME].charts} == {
        "loss",
        "accuracy",
    }
    assert {_drawn(c) for c in by_name["train"].charts} == {"train/lr"}


def test_build_auto_panels_keeps_artifacts_in_their_own_panel_even_on_name_collision() -> None:
    """A metric group and an artifact group sharing a name must never merge into one panel."""
    catalog = ColumnCatalog(metrics=("train/loss",), artifact_chart_types={"train/sample_image": "image"})
    panels = autogen.build_auto_panels(catalog, delimiter="/", mode="prefix")

    by_name = {p.name: p for p in panels}
    assert set(by_name) == {"train", f"train{autogen.ARTIFACT_PANEL_SUFFIX}"}
    assert by_name["train"].charts[0].chart_type == "line"
    assert by_name[f"train{autogen.ARTIFACT_PANEL_SUFFIX}"].charts[0].chart_type == "image"


def test_build_auto_panels_default_chart_params() -> None:
    catalog = ColumnCatalog(metrics=("loss",), artifact_chart_types={"img": "image"})
    panels = autogen.build_auto_panels(catalog, delimiter="/", mode="prefix")

    metric_chart = next(c for p in panels for c in p.charts if c.chart_type == "line")
    assert metric_chart.parameters == {"metrics": ["loss"], "x_axis": "step"}

    artifact_chart = next(c for p in panels for c in p.charts if c.chart_type == "image")
    assert artifact_chart.parameters == {"key": "img"}


@pytest.mark.parametrize(
    "overlay_chart_types",
    [
        pytest.param({}, id="shapes-no-chart-type-displays"),
        pytest.param({f"img{OVERLAY_KEY_SUFFIX}": "image"}, id="a-mask-image-has-a-chart-type-of-its-own"),
    ],
)
def test_an_images_overlay_is_drawn_over_it_by_its_chart_instead_of_charted_on_its_own(
    overlay_chart_types: dict[str, str],
) -> None:
    catalog = ColumnCatalog(
        artifacts=("img", f"img{OVERLAY_KEY_SUFFIX}"),
        artifact_chart_types={"img": "image", **overlay_chart_types},
    )

    charts = [c for p in autogen.build_auto_panels(catalog, delimiter="/", mode="prefix") for c in p.charts]

    assert [c.parameters for c in charts] == [{"key": "img"}]  # the chart draws every overlay logged over it


def test_every_overlay_of_an_image_is_left_to_its_chart_not_charted_on_its_own() -> None:
    truth, pred = overlay_key("img", "truth"), overlay_key("img", "prediction")
    catalog = ColumnCatalog(artifacts=("img", truth, pred), artifact_chart_types={"img": "image"})

    charts = [c for p in autogen.build_auto_panels(catalog, delimiter="/", mode="prefix") for c in p.charts]

    assert [c.parameters for c in charts] == [{"key": "img"}]


def test_a_plotly_template_bound_to_metrics_is_charted_reading_them() -> None:
    """The template names the metrics it binds in a tag, which the catalog reads, so its chart reads them too (#620)."""
    catalog = ColumnCatalog(
        artifacts=("curve", "pr"),
        artifact_chart_types={"curve": "plotly", "pr": "plotly"},
        template_metrics={"curve": ("step", "train/loss")},
    )

    charts = [c for p in autogen.build_auto_panels(catalog, delimiter="/", mode="prefix") for c in p.charts]

    assert [c.parameters for c in charts] == [
        {"key": "curve", "metrics": ["step", "train/loss"]},
        {"key": "pr"},
    ]


def test_an_overlay_named_artifact_with_no_image_to_go_over_is_charted_as_any_other() -> None:
    key = f"lonely{OVERLAY_KEY_SUFFIX}"
    catalog = ColumnCatalog(artifacts=(key,), artifact_chart_types={key: "image"})

    charts = [c for p in autogen.build_auto_panels(catalog, delimiter="/", mode="prefix") for c in p.charts]

    assert [c.parameters for c in charts] == [{"key": key}]


def test_build_auto_panels_lightning_splits_step_and_epoch_variants_into_adjacent_panels() -> None:
    catalog = ColumnCatalog(metrics=("train/loss_step", "train/loss_epoch", "train/lr"))
    panels = autogen.build_auto_panels(catalog, delimiter="/", mode="prefix", lightning=True)

    by_name = {p.name: p for p in panels}
    assert set(by_name) == {"train (step)", "train (epoch)", "train"}
    assert {_drawn(c) for c in by_name["train (step)"].charts} == {"train/loss_step"}
    assert {_drawn(c) for c in by_name["train (epoch)"].charts} == {"train/loss_epoch"}
    assert {_drawn(c) for c in by_name["train"].charts} == {"train/lr"}


def test_build_auto_panels_ignores_lightning_suffixes_when_not_lightning() -> None:
    catalog = ColumnCatalog(metrics=("train/loss_step", "train/loss_epoch"))
    panels = autogen.build_auto_panels(catalog, delimiter="/", mode="prefix", lightning=False)

    assert [p.name for p in panels] == ["train"]
    assert {_drawn(c) for c in panels[0].charts} == {"train/loss_step", "train/loss_epoch"}


def test_build_auto_panels_empty_catalog_produces_no_panels() -> None:
    assert autogen.build_auto_panels(ColumnCatalog(), delimiter="/", mode="prefix") == []


def _family(size: int) -> list[str]:
    return [f"layer_{at}/grad" for at in range(size)]


def _windows_of(metrics: Iterable[str]) -> list[str]:
    """What metrics logged a window of samples at a time are logged as."""
    return [key for m in metrics for key in (m, *(s.key_of(m) for s in WindowStatistic))]


def _once_each(*drawn: list[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(key for keys in drawn for key in keys))


# Names that share their prefixes, suffixes, digit and class families, and a family big enough to fold into a band.
_NAMES = st.text(alphabet="ab1/", min_size=1, max_size=5)
_FAMILY = st.integers(0, DEFAULT_MAX_METRICS + 2).map(_family)
# Metric names that have panels of their own whatever the split, among the rest.
_METRIC_NAMES = _NAMES | st.sampled_from(["epoch", "a/Epoch", "system/a", "system/b1"])
_WINDOWED = st.lists(_METRIC_NAMES, max_size=4).map(_windows_of)


@given(
    metrics=st.builds(_once_each, st.lists(_METRIC_NAMES, max_size=20), _FAMILY, _WINDOWED),
    artifacts=st.dictionaries(
        _NAMES | _NAMES.map("ckpt/{}.ckpt".format), st.sampled_from(["image", "files"])
    ),
    histograms=st.lists(_NAMES, unique=True, max_size=4).map(tuple),
    mode=st.sampled_from(["prefix", "suffix"]),
)
# A key ending in `/`, refused where it is logged but readable from before, names a directory with files in it.
@example(metrics=(), artifacts={"1/1": "files", "1/": "image"}, histograms=(), mode="prefix")
def test_auto_generate_charts_every_key_it_was_given_so_nothing_is_left_to_suggest(
    metrics: tuple[str, ...], artifacts: dict[str, str], histograms: tuple[str, ...], mode: autogen.SplitMode
) -> None:
    """A metric in a band, a file in a listed directory and a histogram each count as charted."""
    catalog = ColumnCatalog(
        metrics=metrics, artifacts=tuple(artifacts), artifact_chart_types=artifacts, histograms=histograms
    )

    panels = autogen.build_auto_panels(catalog, delimiter="/", mode=mode)

    assert autogen.find_uncharted_keys(panels, catalog) == autogen.LoggedKeys(metrics=[], artifacts=[])


# Words to filter and exclude by, from the names' own alphabet, with a pattern's `*` and a list's comma.
_WORDS = st.text(alphabet="ab1/*, ", max_size=6)


@given(
    metrics=st.builds(_once_each, st.lists(_METRIC_NAMES, max_size=20), _FAMILY, _WINDOWED),
    artifacts=st.dictionaries(_NAMES | st.just(CONSOLE_KEY), st.sampled_from(["image", "files"])),
    histograms=st.lists(_NAMES, unique=True, max_size=4).map(tuple),
    text=_WORDS,
    exclude=_WORDS,
)
def test_auto_generate_keeps_what_suggest_charts_lists_for_the_same_filter_and_exclude(
    metrics: tuple[str, ...], artifacts: dict[str, str], histograms: tuple[str, ...], text: str, exclude: str
) -> None:
    catalog = ColumnCatalog(
        metrics=metrics, artifacts=tuple(artifacts), artifact_chart_types=artifacts, histograms=histograms
    )
    keep = autogen.KeyFilter.of(text, exclude)

    claims = autogen.claimed_charts(catalog.metrics, tuple(artifacts))
    groups = autogen.group_keys_into_panels(catalog, delimiter="/", mode="prefix", keep=keep, claims=claims)
    suggestions = autogen.build_suggestions(
        autogen.find_uncharted_keys([], catalog), catalog, delimiter="/", mode="prefix"
    )
    listed = autogen.visible_suggestions(
        suggestions, text=text, exclude=exclude, sort=autogen.SuggestSort.NAME
    )

    assert {(key, panel, tab) for panel, (tab, keys) in groups.items() for key, _kind in keys} == {
        (s.key, s.panel_name, s.tab) for s in listed
    }


# ---- find_uncharted_keys ----


def test_find_uncharted_keys_excludes_already_charted_metrics_and_artifacts() -> None:
    panels = [_panel("train", _line("train/loss")), _panel("imgs", _image("train/sample"))]
    catalog = ColumnCatalog(
        metrics=("train/loss", "train/acc"),
        artifact_chart_types={"train/sample": "image", "train/other_img": "image"},
    )

    uncharted = autogen.find_uncharted_keys(panels, catalog)

    assert uncharted == autogen.LoggedKeys(metrics=["train/acc"], artifacts=["train/other_img"])


def test_a_chart_of_a_pattern_charts_the_metrics_it_names_and_a_table_of_every_metric_charts_none() -> None:
    catalog = ColumnCatalog(metrics=("test/f1/cat", "test/f1/dog", "loss"))
    bars = ChartInstance[object, object](chart_type="bar", parameters={"metrics": ["test/f1/*"]})
    table = ChartInstance[object, object](chart_type="table", parameters={"show_metrics": ["*"]})

    assert autogen.find_uncharted_keys([_panel("f1", bars)], catalog).metrics == ["loss"]
    assert autogen.find_uncharted_keys([_panel("all", table)], catalog).metrics == list(catalog.metrics)


def test_find_uncharted_keys_all_uncharted_when_no_panels() -> None:
    catalog = ColumnCatalog(metrics=("loss",), artifact_chart_types={"img": "image"})
    assert autogen.find_uncharted_keys([], catalog) == autogen.LoggedKeys(metrics=["loss"], artifacts=["img"])


def test_files_in_one_directory_share_one_chart_listing_the_directory() -> None:
    catalog = ColumnCatalog(
        artifact_chart_types={
            "checkpoints/a.ckpt": "files",
            "checkpoints/b.ckpt": "files",
            "model.onnx": "files",
            "samples/x.png": "image",
            "samples/y.png": "image",
        }
    )

    by_name = {p.name: p for p in autogen.build_auto_panels(catalog, delimiter="/", mode="prefix")}

    assert [(c.chart_type, c.parameters) for c in by_name["checkpoints (artifacts)"].charts] == [
        ("files", {"key_prefix": "checkpoints/"})
    ]
    assert [(c.chart_type, c.parameters) for c in by_name["Ungrouped (artifacts)"].charts] == [
        ("files", {"key": "model.onnx"})
    ]
    assert len(by_name["samples (artifacts)"].charts) == 2


def test_the_auto_generate_preview_counts_a_directory_of_files_as_one_chart() -> None:
    catalog = ColumnCatalog(artifact_chart_types={f"checkpoints/{n}.ckpt": "files" for n in range(40)})

    groups = autogen.group_keys_into_panels(catalog, delimiter="/", mode="prefix")

    assert groups == {
        "checkpoints (artifacts)": autogen.PanelKeys(
            autogen.AutoTab.ARTIFACTS, [("checkpoints/", ColumnKind.ARTIFACT)]
        )
    }


def test_keys_under_a_charted_prefix_are_not_suggested_again() -> None:
    charted = ChartInstance[object, object](chart_type="files", parameters={"key_prefix": "checkpoints/"})
    catalog = ColumnCatalog(
        artifact_chart_types={"checkpoints/a.ckpt": "files", "other/b.ckpt": "files", "other/c.ckpt": "files"}
    )

    uncharted = autogen.find_uncharted_keys([_panel("p", charted)], catalog)
    suggestions = autogen.build_suggestions(uncharted, catalog, delimiter="/", mode="prefix")

    assert uncharted.artifacts == ["other/b.ckpt", "other/c.ckpt"]
    assert [(s.key, s.charts[0].parameters) for s in suggestions] == [("other/", {"key_prefix": "other/"})]


@pytest.mark.parametrize("delimiter", ["/", "_"])
@pytest.mark.parametrize(
    ("key", "lightning", "progress"),
    [
        pytest.param("epoch", True, True, id="lightning"),
        pytest.param("epoch", False, True, id="a-plain-loop"),
        pytest.param("train/epoch", False, True, id="hugging-face-trainer"),
        pytest.param("Epoch", False, True, id="capitalised"),
        pytest.param("train_loss_epoch", True, False, id="a-loss-per-epoch"),
        pytest.param("epochs_seen", False, False, id="not-the-epoch"),
    ],
)
def test_the_epoch_has_a_panel_of_its_own_however_it_was_logged(
    key: str, lightning: bool, progress: bool, delimiter: str
) -> None:
    """Not only as Lightning logs it: a training loop of any kind counts its epochs, whatever splits the rest."""
    panel = autogen.metric_panel(key, delimiter, "prefix", lightning=lightning)

    assert (panel == autogen.PROGRESS_PANEL) is progress


@pytest.mark.parametrize(("mode", "group"), [("prefix", "train"), ("suffix", "x")])
def test_auto_generate_puts_each_kind_of_key_on_a_tab_of_its_own(mode: autogen.SplitMode, group: str) -> None:
    """
    The metrics stay on the tab a page opens on, and what a run is rather than what it learned goes on the Run tab.

    A run's changes go beside its context, as part of what produced it; its console and its epoch (keys of no group, that
    would otherwise be "Ungrouped") in panels of their own, as does every system metric, however the rest are split.
    """
    catalog = ColumnCatalog(
        metrics=("train/x", autogen.EPOCH_METRIC, "system/cpu.utilization", "system/hw.gpu.utilization/gpu0"),
        artifact_chart_types={"train/x": "image", CONSOLE_KEY: "console", RUN_CONTEXT_DIFF_KEY: "git_diff"},
        histograms=("train/x",),
        run_context=True,
    )

    panels = autogen.build_auto_panels(catalog, delimiter="/", mode=mode)

    assert [(p.tab, p.name, [c.chart_type for c in p.charts]) for p in panels] == [
        ("", group, ["line"]),
        ("Artifacts", f"{group} (artifacts)", ["image"]),
        ("Histograms", f"{group} (histograms)", ["histogram"]),
        ("System", "System", ["line", "line"]),
        ("Run", "Run context", ["run_context", "git_diff"]),
        ("Run", "Console", ["console"]),
        ("Run", "Progress", ["line"]),
    ]
    assert autogen.find_uncharted_keys(panels, catalog) == autogen.LoggedKeys(metrics=[], artifacts=[])


def test_the_runs_context_is_suggested_until_a_chart_shows_it() -> None:
    catalog = ColumnCatalog(run_context=True)

    (suggestion,) = autogen.build_suggestions(
        autogen.find_uncharted_keys([], catalog), catalog, delimiter="/", mode="prefix"
    )

    assert (suggestion.kind, suggestion.panel_name, suggestion.charts[0].chart_type) == (
        ColumnKind.RUN_CONTEXT,
        autogen.RUN_CONTEXT_PANEL.name,
        "run_context",
    )
    assert not autogen.find_uncharted_keys([_panel("p", *suggestion.charts)], catalog).run_context


# ---- build_suggestions ----


def test_build_suggestions_pairs_each_key_with_its_default_chart_and_target_panel() -> None:
    uncharted = autogen.LoggedKeys(metrics=["train/acc"], artifacts=["train/sample"])

    catalog = ColumnCatalog(artifact_chart_types={"train/sample": "image"})

    suggestions = autogen.build_suggestions(uncharted, catalog, delimiter="/", mode="prefix")

    assert suggestions == [
        autogen.Suggestion(
            key="train/acc",
            kind=ColumnKind.METRIC,
            panel_name="train",
            charts=(
                ChartInstance[object, object](
                    chart_type="line", parameters={"metrics": ["train/acc"], "x_axis": "step"}
                ),
            ),
        ),
        autogen.Suggestion(
            key="train/sample",
            kind=ColumnKind.ARTIFACT,
            panel_name=f"train{autogen.ARTIFACT_PANEL_SUFFIX}",
            charts=(ChartInstance[object, object](chart_type="image", parameters={"key": "train/sample"}),),
            tab=autogen.AutoTab.ARTIFACTS,
        ),
    ]


def test_build_suggestions_single_value_metric_gets_a_bar_chart_across_runs() -> None:
    uncharted = autogen.LoggedKeys(metrics=["final_accuracy"], artifacts=[])

    suggestions = autogen.build_suggestions(
        uncharted,
        ColumnCatalog(),
        delimiter="/",
        mode="prefix",
        single_value=frozenset({"final_accuracy"}),
    )

    assert suggestions == [
        autogen.Suggestion(
            key="final_accuracy",
            kind=ColumnKind.METRIC,
            panel_name=autogen.UNGROUPED_GROUP_NAME,
            charts=(
                ChartInstance[object, object](
                    chart_type="bar", parameters={"metrics": ["final_accuracy"], "x_axis": "run_id"}
                ),
            ),
        )
    ]


def test_build_auto_panels_single_value_metric_gets_a_bar_chart() -> None:
    catalog = ColumnCatalog(metrics=("final_accuracy",))
    panels = autogen.build_auto_panels(
        catalog, delimiter="/", mode="prefix", single_value=lambda _keys: frozenset({"final_accuracy"})
    )
    assert panels[0].charts[0].chart_type == "bar"


def test_build_suggestions_lightning_splits_panel_by_granularity() -> None:
    uncharted = autogen.LoggedKeys(metrics=["train/loss_epoch"], artifacts=[])

    suggestions = autogen.build_suggestions(
        uncharted, ColumnCatalog(), delimiter="/", mode="prefix", lightning=True
    )

    assert suggestions == [
        autogen.Suggestion(
            key="train/loss_epoch",
            kind=ColumnKind.METRIC,
            panel_name="train (epoch)",
            charts=(
                ChartInstance[object, object](
                    chart_type="line", parameters={"metrics": ["train/loss_epoch"], "x_axis": "step"}
                ),
            ),
        )
    ]


def _artifact(fname: str, **tags: str) -> Artifact:
    return Artifact(key="k", fname=fname, run_id=1, experiment_id=1, step=0, ref="r://a", tags=tags)


@pytest.mark.parametrize(
    ("artifact", "chart_type"),
    [
        pytest.param(_artifact("a.png"), "image", id="an-image"),
        pytest.param(_artifact("last.ckpt", **{FILE_KIND_TAG: "checkpoint"}), "files", id="a-checkpoint"),
        pytest.param(
            _artifact("a.png", **{FILE_KIND_TAG: "checkpoint"}), "files", id="a-file-named-like-an-image"
        ),
        pytest.param(_artifact("grads.npy"), None, id="something-no-chart-type-claims"),
        pytest.param(_artifact(f"f{PLOTLY_FIGURE_EXTENSION}"), "plotly", id="a-plotly-figure"),
        pytest.param(_artifact(f"d{PLOTLY_DATA_EXTENSION}"), None, id="a-plotly-templates-data"),
        pytest.param(
            _artifact("git.diff", **{FILE_KIND_TAG: "diff"}).model_copy(update={"key": RUN_CONTEXT_DIFF_KEY}),
            "git_diff",
            id="a-runs-uncommitted-changes",
        ),
        pytest.param(
            _artifact("patch.diff", **{FILE_KIND_TAG: "diff"}), "git_diff", id="a-file-logged-as-a-diff"
        ),
    ],
)
def test_an_artifact_gets_the_chart_type_that_says_it_can_display_it(
    artifact: Artifact, chart_type: str | None
) -> None:
    assert autogen.default_artifact_chart(artifact) == chart_type


def test_an_artifact_key_no_chart_type_can_display_gets_no_generated_chart() -> None:
    """Rather than a chart that cannot show it -- there are more kinds of artifact than images and files."""
    catalog = ColumnCatalog(artifacts=("grads",))

    assert not catalog.has_chartable_keys
    assert autogen.build_auto_panels(catalog, delimiter="/", mode="prefix") == []
    assert autogen.find_uncharted_keys([], catalog) == autogen.LoggedKeys(metrics=[], artifacts=[])


def test_each_artifact_key_is_charted_as_the_catalog_says() -> None:
    catalog = ColumnCatalog(artifact_chart_types={"ckpt": "files", "img": "image"})

    auto = {
        c.parameters["key"]: c.chart_type
        for p in autogen.build_auto_panels(catalog, delimiter="", mode="prefix")
        for c in p.charts
    }
    suggested = {
        s.key: s.charts[0].chart_type
        for s in autogen.build_suggestions(
            autogen.LoggedKeys(metrics=[], artifacts=["ckpt", "img"]), catalog, delimiter="", mode="prefix"
        )
    }

    assert auto == suggested == {"ckpt": "files", "img": "image"}


def test_each_histogram_key_gets_a_heatmap_in_a_panel_of_its_own_kind_whether_generated_or_suggested() -> (
    None
):
    keys = ["grad/weights", "grad/bias"]
    catalog = ColumnCatalog(metrics=("grad/norm",), histograms=tuple(keys))
    heatmaps = [
        ChartInstance[typing.Any, typing.Any](chart_type="histogram", parameters={"key": key}) for key in keys
    ]

    panels = {p.name: p for p in autogen.build_auto_panels(catalog, delimiter="/", mode="prefix")}
    suggestions = autogen.build_suggestions(
        autogen.LoggedKeys(metrics=[], artifacts=[], histograms=keys),
        catalog,
        delimiter="/",
        mode="prefix",
    )

    # Apart from the metric panel of the same group, as artifacts are.
    assert set(panels) == {"grad", "grad (histograms)"}
    assert panels["grad (histograms)"].charts == heatmaps
    assert [(s.kind, s.panel_name, *s.charts) for s in suggestions] == [
        (ColumnKind.HISTOGRAM, "grad (histograms)", chart) for chart in heatmaps
    ]


def test_a_histogram_with_a_chart_is_not_suggested_again() -> None:
    catalog = ColumnCatalog(histograms=("a", "b"))
    charted = ChartInstance[object, object](chart_type="histogram", parameters={"key": "a"})

    assert autogen.find_uncharted_keys([_panel("p", charted)], catalog) == autogen.LoggedKeys(
        metrics=[], artifacts=[], histograms=["b"]
    )


def _panel_of(name: str, n_charts: int) -> PanelInstance[typing.Any, typing.Any]:
    return _panel(name, *[_line(f"{name}{i}") for i in range(n_charts)])


@pytest.mark.parametrize(
    ("sizes", "expected"),
    [
        pytest.param([], [], id="no-panels"),
        pytest.param([("a", 3), ("b", 3)], ["a"], id="the-first-panel-if-it-is-small"),
        pytest.param([("a", autogen.AUTO_OPEN_MAX_CHARTS)], ["a"], id="exactly-at-the-limit"),
        pytest.param([("a", 126), ("b", 4), ("c", 2)], ["b"], id="skips-a-huge-first-panel"),
        pytest.param([("a", 126), ("b", 40)], [], id="nothing-small-enough-so-nothing-opens"),
    ],
)
def test_auto_generate_only_opens_a_panel_small_enough_to_render_at_once(
    sizes: list[tuple[str, int]], expected: list[str]
) -> None:
    assert autogen.panel_to_open([_panel_of(name, n) for name, n in sizes]) == expected


def _suggestion(
    key: str, panel_name: str, kind: autogen.SuggestionKind = ColumnKind.METRIC
) -> autogen.Suggestion:
    return autogen.Suggestion(key=key, kind=kind, panel_name=panel_name, charts=(_line(key),))


_SUGGESTIONS = [
    _suggestion("val/loss", "val"),
    _suggestion("train/loss", "train"),
    _suggestion("train/acc", "train"),
    _suggestion("img", "samples (artifacts)", ColumnKind.ARTIFACT),
    _suggestion("aaa/last", "zz"),
]


@pytest.mark.parametrize(
    ("text", "sort", "expected"),
    [
        pytest.param(
            "",
            autogen.SuggestSort.NAME,
            ["aaa/last", "img", "train/acc", "train/loss", "val/loss"],
            id="by-name",
        ),
        pytest.param(
            "",
            autogen.SuggestSort.PANEL,
            ["img", "train/acc", "train/loss", "val/loss", "aaa/last"],
            id="by-panel",
        ),
        pytest.param("LOSS", autogen.SuggestSort.NAME, ["train/loss", "val/loss"], id="key-ignoring-case"),
        pytest.param(
            "  train ", autogen.SuggestSort.NAME, ["train/acc", "train/loss"], id="trimmed-panel-name"
        ),
        pytest.param("nothing like this", autogen.SuggestSort.NAME, [], id="no-match"),
    ],
)
def test_visible_suggestions_filters_by_key_or_panel_and_sorts(
    text: str, sort: autogen.SuggestSort, expected: list[str]
) -> None:
    assert [s.key for s in autogen.visible_suggestions(_SUGGESTIONS, text=text, sort=sort)] == expected


def test_a_suggestions_checkbox_value_round_trips_even_when_the_key_has_a_colon() -> None:
    picked = [_suggestion("val/loss", "val"), _suggestion("a:b", "p", ColumnKind.ARTIFACT)]

    assert autogen.parse_selection(s.selection_value for s in picked) == {
        (ColumnKind.METRIC, "val/loss"),
        (ColumnKind.ARTIFACT, "a:b"),
    }


# ---- a family of keys is one chart of its shape, not a chart each ----


_BAND = DEFAULT_MAX_METRICS + 1
"""A family of more series than a line chart draws: a band of their spread."""


def _charts(panels: list[PanelInstance[typing.Any, typing.Any]]) -> list[tuple[str, str]]:
    return sorted((chart.chart_type, _drawn(chart)) for panel in panels for chart in panel.charts)


@pytest.mark.parametrize(
    ("members", "single_value", "drawn"),
    [
        (autogen.FAMILY_MIN_KEYS, True, "bar"),
        (autogen.FAMILY_MIN_KEYS, False, "line"),
        (DEFAULT_MAX_METRICS, False, "line"),
        (_BAND, False, "series_band"),
        (11_000, False, "series_band"),
    ],
    ids=["single-values", "fewest-series", "most-lines", "band", "eleven-thousand"],
)
def test_a_family_is_one_chart_of_its_shape(members: int, single_value: bool, drawn: str) -> None:
    """A test-set value of each layer is a bar of each; a dozen series are lines, past that their band."""
    catalog = ColumnCatalog(metrics=tuple(f"layer_{i}/grad_norm" for i in range(members)))
    judged: list[list[str]] = []

    def judge(keys: list[str]) -> frozenset[str]:
        judged.append(keys)
        return frozenset(keys) if single_value else frozenset()

    panels = autogen.build_auto_panels(catalog, delimiter="/", mode="prefix", single_value=judge)

    assert _charts(panels) == [(drawn, "layer_#/grad_norm")]
    assert judged == [["layer_0/grad_norm"]]  # one metric judges the family's shape, however many it has
    assert autogen.find_uncharted_keys(panels, catalog).metrics == []


def test_a_family_too_small_to_fold_keeps_a_chart_per_key() -> None:
    catalog = ColumnCatalog(metrics=tuple(f"layer_{i}/grad_norm" for i in range(autogen.FAMILY_MIN_KEYS - 1)))

    panels = autogen.build_auto_panels(catalog, delimiter="/", mode="prefix")

    assert [chart.chart_type for panel in panels for chart in panel.charts] == ["line", "line"]


@pytest.mark.parametrize("mode", ["prefix", "suffix"])
def test_the_classes_of_a_metric_are_a_family_and_the_metrics_of_a_split_are_not(
    mode: autogen.SplitMode,
) -> None:
    """`test/f1/*` gets the panel `test/f1` groups into, while `train/loss` and `train/acc` stay where they were."""
    catalog = ColumnCatalog(
        metrics=("test/f1/cat", "test/f1/dog", "test/f1/eel", "train/loss", "train/acc", "train/lr")
    )

    panels = autogen.build_auto_panels(catalog, delimiter="/", mode=mode)

    family_panel = next(panel for panel in panels if _drawn(panel.charts[0]) == "test/f1/cat")
    assert family_panel.name == {"prefix": "test", "suffix": "f1"}[mode]
    assert [_drawn(chart) for chart in family_panel.charts] == ["test/f1/cat", "test/f1/dog", "test/f1/eel"]


def _classes(size: int) -> tuple[str, ...]:
    """`size` classes of `test/f1`, named in letters so they are no family of digits."""
    return tuple(f"test/f1/{chr(97 + i // 26)}{chr(97 + i % 26)}" for i in range(size))


@pytest.mark.parametrize(
    ("classes", "single_value", "charts"),
    [
        (3, True, [("bar", "test/f1/*")]),
        (3, False, [("line", key) for key in _classes(3)]),
        (autogen.CLASS_CHARTS_MAX, False, [("line", key) for key in _classes(autogen.CLASS_CHARTS_MAX)]),
        (autogen.CLASS_CHARTS_MAX + 1, False, [("series_band", "test/f1/*")]),
    ],
    ids=["single-values", "series", "most-series", "too-many-series"],
)
def test_the_classes_of_a_metric_are_a_bar_chart_of_all_of_them_or_as_series_a_chart_each(
    classes: int, single_value: bool, charts: list[tuple[str, str]]
) -> None:
    """
    A test-set score of each class is one bar chart; a class's series is compared across runs one class at a time, where
    one chart of them all would draw a line per class and run, until there are too many classes to look at one by one.
    """
    catalog = ColumnCatalog(metrics=_classes(classes))

    panels = autogen.build_auto_panels(
        catalog,
        delimiter="/",
        mode="prefix",
        single_value=lambda keys: frozenset(keys) if single_value else frozenset(),
    )

    assert _charts(panels) == sorted(charts)
    assert len(panels) == 1
    assert autogen.find_uncharted_keys(panels, catalog).metrics == []


def test_the_classes_of_a_metric_are_suggested_as_one_and_added_as_a_chart_each() -> None:
    catalog = ColumnCatalog(metrics=_classes(3))

    (listed,) = autogen.build_suggestions(
        autogen.find_uncharted_keys([], catalog), catalog, delimiter="/", mode="prefix"
    )
    added = autogen.family_suggestion(
        listed.key, _classes(3), single_value=frozenset(), delimiter="/", mode="prefix"
    )

    assert (listed.kind, listed.key) == (ColumnKind.FAMILY, "test/f1/*")
    assert [_drawn(chart) for chart in added.charts] == list(_classes(3))


def test_classes_whose_pattern_would_name_a_deeper_key_are_charted_a_key_each() -> None:
    """`test/f1/*` would draw `test/f1/cat/top5` too, which is charted on its own."""
    catalog = ColumnCatalog(metrics=("test/f1/cat", "test/f1/dog", "test/f1/eel", "test/f1/cat/top5"))

    panels = autogen.build_auto_panels(catalog, delimiter="/", mode="prefix")

    assert [chart_type for chart_type, _ in _charts(panels)] == ["line"] * 4


def test_a_metric_of_two_families_goes_to_the_larger() -> None:
    """Four thresholds of three classes: a chart of each class's thresholds, not of each threshold's classes."""
    keys = tuple(f"test/f1@0.{t}/{c}" for t in range(4) for c in ("cat", "dog", "eel"))

    families = autogen.metric_families(keys, "/")

    assert families == {
        f"test/f#@#.#/{c}": [f"test/f1@0.{t}/{c}" for t in range(4)] for c in ("cat", "dog", "eel")
    }


def test_keys_a_family_covers_are_not_suggested_again() -> None:
    """A layer logged after the family's chart was made is in it already, while `loss` is not in any chart."""
    family = tuple(f"layer_{i}/grad_norm" for i in range(autogen.FAMILY_MIN_KEYS))
    family_only = autogen.build_auto_panels(ColumnCatalog(metrics=family), delimiter="/", mode="prefix")
    catalog = ColumnCatalog(metrics=(*family, "layer_40/grad_norm", "loss"))

    assert autogen.find_uncharted_keys(family_only, catalog).metrics == ["loss"]


def test_a_family_chart_draws_its_family_only_and_keys_that_only_look_like_it_are_charted_alone() -> None:
    family = tuple(f"layer_{i}/grad_norm" for i in range(autogen.FAMILY_MIN_KEYS))
    strays = ("layer_3/attn/grad_norm", "layer_x/grad_norm")
    catalog = ColumnCatalog(metrics=(*family, *strays))

    panels = autogen.build_auto_panels(catalog, delimiter="/", mode="prefix")

    assert _charts(panels) == [
        ("line", "layer_#/grad_norm"),
        ("line", "layer_3/attn/grad_norm"),
        ("line", "layer_x/grad_norm"),
    ]
    assert autogen.find_uncharted_keys(panels, catalog).metrics == []


def test_a_family_that_is_uncharted_is_suggested_as_one_chart_and_one_partly_charted_a_key_each() -> None:
    family = tuple(f"layer_{i}/grad_norm" for i in range(autogen.FAMILY_MIN_KEYS))
    catalog = ColumnCatalog(metrics=(*family, "loss"))

    def suggested(panels: list[PanelInstance[typing.Any, typing.Any]]) -> list[tuple[ColumnKind, str, str]]:
        uncharted = autogen.find_uncharted_keys(panels, catalog)
        suggestions = autogen.build_suggestions(uncharted, catalog, delimiter="/", mode="prefix")
        return [(s.kind, s.key, s.charts[0].chart_type) for s in suggestions]

    assert suggested([]) == [
        (ColumnKind.METRIC, "loss", "line"),
        (ColumnKind.FAMILY, "layer_#/grad_norm", "line"),
    ]
    assert suggested([_panel("one", _line("layer_0/grad_norm"))]) == [
        (ColumnKind.METRIC, "layer_1/grad_norm", "line"),
        (ColumnKind.METRIC, "layer_2/grad_norm", "line"),
        (ColumnKind.METRIC, "loss", "line"),
    ]


# ---- a catalog of thousands of unrelated keys is bounded ----


def _letters(i: int) -> str:
    """A distinct three-letter name per index, so no two keys share a template (and none folds into a band)."""
    letters = ""
    for _ in range(3):
        i, digit = divmod(i, 26)
        letters += chr(ord("a") + digit)
    return letters


def test_auto_generate_charts_at_most_the_limit_and_leaves_the_rest_uncharted() -> None:
    """Thousands of keys that are not one family must not become thousands of charts; the rest stay for suggestions."""
    catalog = ColumnCatalog(metrics=tuple(f"m{_letters(i)}" for i in range(11_000)))

    panels = autogen.build_auto_panels(catalog, delimiter="/", mode="prefix")

    assert sum(len(panel.charts) for panel in panels) == autogen.AUTO_MAX_CHARTS
    assert len(autogen.find_uncharted_keys(panels, catalog).metrics) == 11_000 - autogen.AUTO_MAX_CHARTS


def test_the_limit_is_spent_on_families_and_histograms_before_metrics_that_each_make_a_chart() -> None:
    family = tuple(f"layer_{i}/grad_norm" for i in range(_BAND))
    metrics = tuple(f"m{_letters(i)}" for i in range(autogen.AUTO_MAX_CHARTS))
    catalog = ColumnCatalog(metrics=(*metrics, *family), histograms=("weights",))

    panels = autogen.build_auto_panels(catalog, delimiter="/", mode="prefix")

    kinds = Counter(chart.chart_type for panel in panels for chart in panel.charts)
    assert kinds == {"line": autogen.AUTO_MAX_CHARTS - 2, "series_band": 1, "histogram": 1}


def test_a_metrics_shape_is_judged_only_if_the_limit_leaves_its_chart() -> None:
    catalog = ColumnCatalog(metrics=tuple(f"m{_letters(i)}" for i in range(11_000)))
    judged: list[list[str]] = []

    def single_value(keys: list[str]) -> frozenset[str]:
        judged.append(keys)
        return frozenset()

    autogen.build_auto_panels(catalog, delimiter="/", mode="prefix", single_value=single_value)

    assert [len(keys) for keys in judged] == [autogen.AUTO_MAX_CHARTS]


@pytest.mark.parametrize("key", ["train/loss", "system/hw.gpu.utilization/gpu0"], ids=["training", "system"])
def test_a_metric_is_charted_against_its_training_step(key: str) -> None:
    """A system metric too: its step is the run's training step when it was sampled."""
    chart = autogen.default_chart_for_metric(key)

    assert (chart.chart_type, chart.parameters["x_axis"]) == (LineChart.name, "step")
    assert chart.parameters.get("x_axis_type", "number") == "number"


@pytest.mark.parametrize(
    ("metrics", "charts"),
    [
        (["system/cpu"], [(["system/cpu/*"], None, 12)]),
        (["system/util/gpu0"], [(["system/util/*/*"], 0, 12)]),
        ([f"system/util/gpu{i}" for i in range(4)], [(["system/util/*/*"], 0, 3)]),
        (["l1/grad/2", "l1/grad/3"], [(["l1/grad/2/*"], None, 12), (["l1/grad/3/*"], None, 12)]),
        (["a", "a/b"], [([s.key_of("a") for s in WindowStatistic], None, 12), (["a/b/*"], None, 12)]),
    ],
    ids=["one", "a-gpu", "a-gpu-each", "two-numbers", "a-pattern-that-would-name-another"],
)
def test_a_metric_logged_a_window_at_a_time_is_one_band_of_every_value(
    metrics: list[str], charts: list[tuple[list[str], int | None, int]]
) -> None:
    """In place of a chart of its mean and of each statistic; a metric for each of several GPUs, a line for each."""
    catalog = ColumnCatalog(metrics=tuple(_windows_of(metrics)))

    panels = autogen.build_auto_panels(catalog, delimiter="/", mode="prefix")

    made = [chart for panel in panels for chart in panel.charts]
    assert {chart.chart_type for chart in made} == {SeriesBandChart.name}
    drawn = [SeriesBandSettings.model_validate(chart.parameters) for chart in made]
    assert sorted((d.metrics, d.group_by, d.runs) for d in drawn) == sorted(charts)
    assert all(d.every_value for d in drawn)
    assert autogen.find_uncharted_keys(panels, catalog).metrics == []


def test_a_runs_console_is_charted_as_a_console_not_a_file() -> None:
    console = Artifact(
        id=1, key=CONSOLE_KEY, fname="console-000000.txt", run_id=1, experiment_id=1, step=0, ref="r"
    )

    assert autogen.default_artifact_chart(console) == "console"


@pytest.mark.parametrize(
    ("name", "charted", "expected"),
    [
        pytest.param("My losses", ["train/loss"], ["train/acc"], id="named-by-hand-follows-its-charts"),
        pytest.param("val", [], ["val/acc", "val/loss"], id="named-after-a-group"),
        pytest.param(
            "Scratch",
            [],
            ["train/acc", "train/loss", "val/acc", "val/loss"],
            id="empty-and-named-by-hand-gets-all",
        ),
    ],
)
def test_a_panel_is_suggested_what_is_related_to_it(
    name: str, charted: list[str], expected: list[str]
) -> None:
    catalog = ColumnCatalog(metrics=("train/loss", "train/acc", "val/loss", "val/acc"))
    panel = PanelInstance(name=name, charts=[_line(key) for key in charted])

    def suggest(keys: autogen.LoggedKeys) -> list[autogen.Suggestion]:
        return autogen.build_suggestions(keys, catalog, delimiter="/", mode="prefix")

    suggested = autogen.suggestions_for_panel(
        suggest(autogen.find_uncharted_keys([panel], catalog)),
        panel,
        suggest(autogen.find_charted_keys([panel], catalog)),
    )

    assert sorted(s.key for s in suggested) == expected
    assert {s.panel_name for s in suggested} <= {name}
