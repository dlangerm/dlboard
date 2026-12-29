"""Building a panel's dataframe: artifacts, hyperparameters and metrics merged into one wide frame."""

from __future__ import annotations

import typing
from typing import TYPE_CHECKING, Any, ClassVar

import dash_mantine_components as dmc
import pandas as pd
import pendulum
import pytest
from pydantic import BaseModel

from dlboard import models
from dlboard.conftest import panel_data_of, recorded_statements
from dlboard.models import (
    HPARAM_COLUMN_PREFIX,
    RUN_NAME_COLUMN,
    Artifact,
    HyperParams,
    NewHyperParams,
    ValidJsonTypes,
    artifact_column,
    artifact_fname_column,
    artifact_logged_column,
    artifact_tags_column,
    histogram_column,
)
from dlboard.models._column_affixes import COLUMN_PREFIXES
from dlboard.models._view import ChartInstance, ChartType, ChartTypeRegistry, ColumnKind, PanelInstance
from dlboard.plugins.charts.console import ConsoleChart
from dlboard.plugins.charts.file_list import FileListChart
from dlboard.plugins.charts.histogram import HistogramChart
from dlboard.plugins.charts.image_series import IMAGE_WINDOW_STEPS, ImageChart
from dlboard.plugins.charts.line_chart import LineChart
from dlboard.plugins.charts.plotly_chart import PlotlyChart
from dlboard.plugins.charts.series_band import SeriesBandChart
from dlboard.plugins.charts.table_chart import TableChart
from dlboard.serve._backend._artifact_download import artifact_url
from dlboard.serve._pages._experiment import _panel_data as panel_data

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from dlboard.plugins.data_stores.sqlite import SQLLiteStore


LineChart.register(allow_override=True)
FileListChart.register(allow_override=True)
ImageChart.register(allow_override=True)
PlotlyChart.register(allow_override=True)
ConsoleChart.register(allow_override=True)
HistogramChart.register(allow_override=True)
TableChart.register(allow_override=True)
SeriesBandChart.register(allow_override=True)


_TS = pendulum.datetime(2026, 1, 1, tz="UTC")


def _frame(
    store: SQLLiteStore, experiment_id: models.ExperimentId, panel: PanelInstance[Any, Any]
) -> pd.DataFrame:
    """The frame the panel's one chart is drawn from, of every run."""
    (chart,) = panel.charts
    return panel_data.fetch_panel_data(store, experiment_id, panel, run_ids=None).for_chart(chart)


def _artifact(
    run_id: models.RunId, step: int, key: str, ref: str, tags: dict[str, str] | None = None
) -> Artifact:
    return Artifact(
        id=1, key=key, fname=f"{key}.bin", run_id=run_id, experiment_id=1, step=step, ref=ref, tags=tags or {}
    )


def _hparams(hparam_id: int, run_id: models.RunId, **values: ValidJsonTypes) -> HyperParams:
    return HyperParams(
        id=hparam_id,
        run_id=run_id,
        experiment_id=1,
        raw_hparams=NewHyperParams.from_raw(run_id, models.ExperimentId(1), values).raw_hparams,
    )


@pytest.mark.usefixtures("_plain_artifact_urls")
def test_build_artifacts_dataframe_pivots_url_and_tags() -> None:
    """The pivoted column holds a fetchable `/artifact/<id>` URL, not the artifact's own `ref`."""
    first = _artifact(models.RunId(1), 0, "img", "ref://a", tags={"split": "train"}).model_copy(
        update={"id": 1}
    )
    second = _artifact(models.RunId(1), 1, "img", "ref://b").model_copy(update={"id": 2})
    df = panel_data.build_artifacts_dataframe([first, second])
    assert list(df.loc[df["step"] == 0, artifact_column("img")]) == [artifact_url(first)]
    assert list(df.loc[df["step"] == 1, artifact_column("img")]) == [artifact_url(second)]
    assert df.loc[df["step"] == 0, artifact_tags_column("img")].iloc[0] == {"split": "train"}
    assert df.loc[df["step"] == 1, artifact_tags_column("img")].iloc[0] == {}


def test_build_artifacts_dataframe_empty() -> None:
    assert panel_data.build_artifacts_dataframe([]).empty


@pytest.mark.parametrize(
    ("metrics_empty", "artifacts_empty", "expected_columns"),
    [
        pytest.param(False, False, {"run_id", "step", "loss", "img"}, id="metrics-and-artifacts"),
        pytest.param(True, False, {"run_id", "step", "img"}, id="artifacts-only"),
        pytest.param(False, True, {"run_id", "step", "loss"}, id="metrics-only"),
        pytest.param(True, True, set(), id="neither"),
    ],
)
def test_merge_by_step(*, metrics_empty: bool, artifacts_empty: bool, expected_columns: set[str]) -> None:
    metrics_df = (
        pd.DataFrame() if metrics_empty else pd.DataFrame({"run_id": [1], "step": [0], "loss": [0.1]})
    )
    artifacts_df = (
        pd.DataFrame() if artifacts_empty else pd.DataFrame({"run_id": [1], "step": [0], "img": ["ref://a"]})
    )
    merged = panel_data.merge_by_step(metrics_df, artifacts_df)

    assert set(merged.columns) == expected_columns


def _histogram_entry(
    run_id: models.RunId, step: int, key: str, count: int
) -> models.UnderlyingHistogramTableEntry:
    return models.UnderlyingHistogramTableEntry(
        id=1,
        key=key,
        experiment_id=1,
        run_id=run_id,
        step=step,
        timestamp_utc=_TS,
        edges=[0.0, 1.0],
        counts=[count],
        nonfinite=0,
    )


def test_histograms_are_pivoted_to_a_column_per_key_and_merged_by_step() -> None:
    histograms_df = panel_data.build_histograms_dataframe(
        [
            _histogram_entry(models.RunId(1), 0, "grad", 5),
            _histogram_entry(models.RunId(1), 0, "weights", 6),
            _histogram_entry(models.RunId(1), 2, "grad", 7),
        ]
    )
    metrics_df = pd.DataFrame({"run_id": [1, 1], "step": [0, 1], "loss": [0.5, 0.4]})

    merged = panel_data.merge_by_step(metrics_df, histograms_df).sort_values("step")

    assert list(merged["step"]) == [0, 1, 2]
    grad = merged[histogram_column("grad")]
    assert [h.counts if isinstance(h, models.Histogram) else None for h in grad] == [[5], None, [7]]
    assert merged[histogram_column("weights")].iloc[0].counts == [6]
    assert panel_data.build_histograms_dataframe([]).empty


class _KeyParams(BaseModel, frozen=True, extra="forbid"):
    key: str


class _HistogramHintChart(ChartType[_KeyParams, pd.DataFrame, None], frozen=True, extra="forbid"):
    """Stands in for a chart that shows a histogram: all a panel's data ever asks of one is its hints."""

    name: ClassVar[str] = "histogram-hint"

    @classmethod
    @typing.override
    def parameter_type(cls) -> type[_KeyParams]:
        return _KeyParams

    @classmethod
    @typing.override
    def render(cls, parameters: _KeyParams, dataframe: pd.DataFrame) -> None:
        return None

    @classmethod
    @typing.override
    def data_request(cls, parameters: _KeyParams) -> models.DataRequest:
        return models.DataRequest(histograms=frozenset({parameters.key}))

    @classmethod
    @typing.override
    def natural_width(cls, parameters: _KeyParams) -> int:
        return 400

    @classmethod
    @typing.override
    def field_column_kinds(cls) -> dict[str, ColumnKind]:
        return {"key": ColumnKind.HISTOGRAM}


@pytest.fixture
def _histogram_hint_chart() -> Iterator[None]:
    original = dict(ChartTypeRegistry._all_charts)
    _HistogramHintChart.register()
    yield
    ChartTypeRegistry._all_charts = original


@pytest.mark.usefixtures("_histogram_hint_chart")
def test_a_panel_fetches_only_the_histograms_its_charts_show_thinned_to_the_cap(
    store: SQLLiteStore, experiment_id: models.ExperimentId, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DLBOARD_MAX_HISTOGRAM_STEPS", "4")
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    store.log_metrics(
        models.LoggedMetrics(
            metrics={"loss": 1.0},
            histograms={key: models.Histogram(edges=[0.0, 1.0], counts=[1]) for key in ("grad", "weights")},
            step=step,
            experiment_id=experiment_id,
            run_id=run.id,
            timestamp_utc=_TS,
        )
        for step in range(8)
    )
    panel = PanelInstance[pd.DataFrame, object](
        charts=[ChartInstance(chart_type=_HistogramHintChart.name, parameters={"key": "grad"})]
    )

    df = _frame(store, experiment_id, panel)

    identity = {"run_id", models.RUN_NAME_COLUMN, models.EXPERIMENT_COLUMN}
    assert set(df.columns) == {*identity, "step", histogram_column("grad")}
    assert list(df["step"]) == [0, 2, 4, 6, 7]


@pytest.mark.usefixtures("_histogram_hint_chart")
def test_a_charts_fingerprint_follows_only_the_histograms_it_shows() -> None:
    grad_chart = ChartInstance[Any, Any](chart_type=_HistogramHintChart.name, parameters={"key": "grad"})

    def fingerprint(grad_count: int, weights_count: int) -> str:
        histograms = panel_data.build_histograms_dataframe(
            [
                _histogram_entry(models.RunId(1), 0, "grad", grad_count),
                _histogram_entry(models.RunId(1), 0, "weights", weights_count),
            ]
        )
        read = panel_data.PanelData({}, pd.DataFrame(), pd.DataFrame(), histograms, {}, pd.DataFrame())
        return panel_data.chart_data_fingerprint(read.for_chart(grad_chart))

    assert fingerprint(1, 99) == fingerprint(1, 1)
    assert fingerprint(2, 1) != fingerprint(1, 1)


def test_build_hyperparams_dataframe_prefixes_columns() -> None:
    df = panel_data.build_hyperparams_dataframe([_hparams(1, run_id=models.RunId(1), lr=0.1, batch_size=32)])
    assert set(df.columns) == {"run_id", f"{HPARAM_COLUMN_PREFIX}lr", f"{HPARAM_COLUMN_PREFIX}batch_size"}
    assert df.loc[df["run_id"] == 1, f"{HPARAM_COLUMN_PREFIX}lr"].iloc[0] == 0.1


def test_build_hyperparams_dataframe_filters_by_keys() -> None:
    df = panel_data.build_hyperparams_dataframe(
        [_hparams(1, run_id=models.RunId(1), lr=0.1, batch_size=32)], keys={"lr"}
    )
    assert set(df.columns) == {"run_id", f"{HPARAM_COLUMN_PREFIX}lr"}


def test_build_hyperparams_dataframe_empty() -> None:
    assert panel_data.build_hyperparams_dataframe([]).empty


def test_merge_hyperparams_broadcasts_per_run_values_onto_every_step_row() -> None:
    df = pd.DataFrame({"run_id": [1, 1, 2], "step": [0, 1, 0], "loss": [0.5, 0.4, 0.9]})
    hparams_df = panel_data.build_hyperparams_dataframe(
        [_hparams(1, run_id=models.RunId(1), lr=0.1), _hparams(2, run_id=models.RunId(2), lr=0.2)]
    )

    merged = panel_data.merge_hyperparams(df, hparams_df)

    assert list(merged.loc[merged["run_id"] == 1, f"{HPARAM_COLUMN_PREFIX}lr"]) == [0.1, 0.1]
    assert merged.loc[merged["run_id"] == 2, f"{HPARAM_COLUMN_PREFIX}lr"].iloc[0] == 0.2


def test_merge_hyperparams_empty_hparams_is_noop() -> None:
    df = pd.DataFrame({"run_id": [1], "step": [0], "loss": [0.5]})
    merged = panel_data.merge_hyperparams(df, pd.DataFrame())
    pd.testing.assert_frame_equal(merged, df)


def test_merge_hyperparams_empty_df_returns_hparams_df() -> None:
    hparams_df = panel_data.build_hyperparams_dataframe([_hparams(1, run_id=models.RunId(1), lr=0.1)])
    merged = panel_data.merge_hyperparams(pd.DataFrame(), hparams_df)
    pd.testing.assert_frame_equal(merged, hparams_df)


@pytest.mark.usefixtures("_plain_artifact_urls")
def test_build_artifacts_dataframe_carries_each_artifacts_file_name() -> None:
    """The URL has no extension, so a chart tells an image from a file by this."""
    artifact = _artifact(models.RunId(1), 0, "img", "ref://a").model_copy(update={"id": 1, "fname": "a.png"})
    df = panel_data.build_artifacts_dataframe([artifact])
    assert df[artifact_fname_column("img")].iloc[0] == "a.png"


def _log_a_metric(
    store: SQLLiteStore, experiment_id: models.ExperimentId, run_id: models.RunId, key: str, step: int = 0
) -> None:
    store.log_metrics(
        [
            models.LoggedMetrics(
                metrics={key: 1.0}, step=step, experiment_id=experiment_id, run_id=run_id, timestamp_utc=_TS
            )
        ]
    )


@pytest.mark.usefixtures("_plain_artifact_urls")
def test_a_metric_and_an_artifact_sharing_a_key_both_render(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    """They used to be outer-merged into `img_x`/`img_y`, so a chart of either `img` raised `KeyError`."""
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    _log_a_metric(store, experiment_id, run.id, "img")
    store.log_artifact_refs(
        [
            models.Artifact(
                key="img", fname="i.png", run_id=run.id, experiment_id=experiment_id, step=0, ref="r://a"
            )
        ]
    )
    panel = PanelInstance[pd.DataFrame, object](
        name="p",
        charts=[
            ChartInstance[pd.DataFrame, object](
                chart_type="line", parameters={"column": "img", "x_axis": "step"}
            ),
            ChartInstance[pd.DataFrame, object](chart_type="image", parameters={"key": "img"}),
        ],
    )

    data = panel_data.fetch_panel_data(store, experiment_id, panel, run_ids=None)

    for chart in panel.charts:
        chart.render(data.for_chart(chart))


@pytest.mark.usefixtures("_plain_artifact_urls")
def test_an_image_chart_is_handed_every_step_but_a_window_of_pictures_and_a_chart_beside_it_every_one(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    """A picture logged every step was read, pivoted and sent for every step of every run: now a window of them (#364)."""
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    steps = IMAGE_WINDOW_STEPS + 20
    store.log_artifact_refs(
        [
            models.Artifact(
                key="img",
                fname=f"{s}.png",
                run_id=run.id,
                experiment_id=experiment_id,
                step=s,
                ref=f"r://{s}",
            )
            for s in range(steps)
        ]
    )
    image, files = (
        ChartInstance[pd.DataFrame, object](chart_type=chart_type, parameters={"key": "img"})
        for chart_type in (ImageChart.name, FileListChart.name)
    )

    data = panel_data.fetch_panel_data(
        store,
        experiment_id,
        PanelInstance[pd.DataFrame, object](name="p", charts=[image, files]),
        run_ids=None,
    )
    imaged, listed = data.for_chart(image), data.for_chart(files)

    assert imaged[artifact_logged_column("img")].notna().sum() == steps
    assert imaged[artifact_column("img")].notna().sum() == IMAGE_WINDOW_STEPS
    assert listed[artifact_column("img")].notna().sum() == steps


@pytest.mark.usefixtures("_plain_artifact_urls")
def test_a_table_of_runs_reads_each_runs_latest_file_with_the_overlays_of_its_step(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    """
    Not the history of a file it shows one of, and the overlay the picture is drawn with though a later one
    was logged.
    """
    early, late = (store.create_run(models.NewRun(experiment_id=experiment_id)).id for _ in range(2))
    overlay = models.overlay_key("eval/img", "boxes")
    logged = [(early, "eval/img", range(3)), (late, "eval/img", range(6)), (late, overlay, range(5, 8))]
    store.log_artifact_refs(
        models.Artifact(
            key=key,
            fname="a",
            run_id=run,
            experiment_id=experiment_id,
            step=step,
            ref=f"r://{run}/{key}/{step}",
        )
        for run, key, steps in logged
        for step in steps
    )
    for pattern in ("eval/img", "eval/*"):
        table = ChartInstance[pd.DataFrame, object](
            chart_type="table",
            parameters={"show_metrics": [], "show_hparams": [], "show_artifacts": [pattern]},
        )

        df = _frame(store, experiment_id, PanelInstance[pd.DataFrame, object](name="p", charts=[table]))

        pictures = df[df[artifact_column("eval/img")].notna()]
        assert list(zip(pictures["run_id"], pictures["step"], strict=True)) == [(early, 2), (late, 5)]
        assert pictures[artifact_column(overlay)].notna().tolist() == [False, True]


def test_a_histogram_chart_reads_only_the_newest_runs_it_draws_and_knows_of_how_many(
    store: SQLLiteStore, experiment_id: models.ExperimentId, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = [store.create_run(models.NewRun(experiment_id=experiment_id)).id for _ in range(5)]
    for run in runs[:4]:  # the newest logged none
        store.log_metrics(
            [
                models.LoggedMetrics(
                    metrics={},
                    histograms={"grad": models.Histogram(edges=[0.0, 1.0], counts=[1])},
                    step=0,
                    experiment_id=experiment_id,
                    run_id=run,
                    timestamp_utc=_TS,
                )
            ]
        )
    chart = ChartInstance[pd.DataFrame, object](chart_type="histogram", parameters={"key": "grad"})
    read = list[dict[str, frozenset[int]]]()
    fetch = store.fetch_histograms

    def spy(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        read.append(kwargs["runs"])
        return fetch(*args, **kwargs)

    monkeypatch.setattr(store, "fetch_histograms", spy)

    df = panel_data.fetch_panel_data(
        store,
        experiment_id,
        PanelInstance[pd.DataFrame, object](name="p", charts=[chart]),
        run_ids=None,
        reads=panel_data.ExperimentReads(store, page_size=2),
    ).for_chart(chart)

    assert read == [{"grad": frozenset(runs[2:4])}]
    assert df.loc[df[histogram_column("grad")].notna(), "run_id"].tolist() == runs[2:4]
    drawn = str(chart.render(df, models.RenderContext(page_size=2)))
    assert "Showing the 2 most recent of 4 runs" in drawn


@pytest.mark.usefixtures("_plain_artifact_urls")
def test_a_file_list_of_a_key_prefix_fetches_every_key_under_it_including_later_ones(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    run = store.create_run(models.NewRun(experiment_id=experiment_id))

    def log_file(key: str, step: int) -> None:
        store.log_artifact_refs(
            [
                models.Artifact(
                    key=key,
                    fname=key,
                    run_id=run.id,
                    experiment_id=experiment_id,
                    step=step,
                    ref=f"r://{key}",
                    tags={models.FILE_KIND_TAG: "checkpoint"},
                )
            ]
        )

    panel = PanelInstance[pd.DataFrame, object](
        name="p",
        charts=[ChartInstance[pd.DataFrame, object](chart_type="files", parameters={"key_prefix": "ckpt/"})],
    )
    log_file("ckpt/a", 0)
    log_file("elsewhere/b", 0)

    first = _frame(store, experiment_id, panel)
    log_file("ckpt/c", 1)
    later = _frame(store, experiment_id, panel)

    def files(df: pd.DataFrame) -> set[str]:
        return set(models.artifact_keys_in(df.columns, "", prefix=True))

    assert files(first) == {"ckpt/a"}
    assert files(later) == {"ckpt/a", "ckpt/c"}


@pytest.mark.parametrize(
    ("new_row", "redraws"),
    [
        pytest.param({"loss": 0.5, "acc": None}, True, id="a-new-point-for-the-chart"),
        pytest.param({"loss": None, "acc": 0.9}, False, id="a-new-point-for-another-metric-only"),
    ],
)
def test_a_chart_only_redraws_for_rows_where_it_has_data_of_its_own(
    new_row: dict[str, float | None], redraws: bool
) -> None:
    """A metric read alike for another chart shares its rows, so another metric logging a step adds a (blank) row here."""
    chart = ChartInstance[pd.DataFrame, object](
        chart_type="line", parameters={"column": "loss", "x_axis": "step"}
    )
    acc = ChartInstance[pd.DataFrame, object](
        chart_type="line", parameters={"column": "acc", "x_axis": "step"}
    )
    before = pd.DataFrame({"run_id": [1], "step": [0], "loss": [1.0], "acc": [0.8]})
    after = pd.concat([before, pd.DataFrame({"run_id": [1], "step": [1], **new_row})], ignore_index=True)

    def fingerprint(logged: pd.DataFrame) -> str:
        return panel_data.chart_data_fingerprint(panel_data_of(logged).for_chart(chart))

    assert "acc" not in panel_data_of(after).for_chart(chart)
    assert "acc" in panel_data_of(after).for_chart(acc)
    assert (fingerprint(before) != fingerprint(after)) is redraws


_LINE = ChartInstance[Any, Any](chart_type="line", parameters={"column": "loss", "x_axis": "step"})
_FILES = ChartInstance[Any, Any](chart_type="files", parameters={"key": "ckpt"})
_TABLE_WITH_ARTIFACTS = ChartInstance[Any, Any](chart_type="table", parameters={"artifacts": ["img"]})


@pytest.mark.parametrize(
    ("charts", "splits"),
    [
        pytest.param([_LINE, _FILES], True, id="a-metric-chart-and-an-artifact-chart"),
        pytest.param([_FILES], False, id="artifacts-only"),
        pytest.param([_TABLE_WITH_ARTIFACTS], False, id="one-chart-wanting-both"),
        pytest.param([_LINE, _TABLE_WITH_ARTIFACTS], False, id="the-artifacts-come-with-metrics-anyway"),
    ],
)
def test_a_panel_is_split_only_when_different_charts_want_metrics_and_artifacts(
    charts: list[ChartInstance[Any, Any]], *, splits: bool
) -> None:
    TableChart.register(allow_override=True)
    assert panel_data._splits_metric_and_artifact_charts([chart.data_request() for chart in charts]) is splits


def test_a_table_of_a_metric_pattern_fetches_the_metrics_it_matches_including_later_ones(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    """A pattern is not a list of names, so the metrics it matches are those logged when the panel is drawn."""
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    for key in ("layer_1/grad_norm", "layer_2/grad_norm", "layer_2/acc", "loss"):
        _log_a_metric(store, experiment_id, run.id, key)
    panel = PanelInstance[pd.DataFrame, object](
        name="p",
        charts=[
            ChartInstance[pd.DataFrame, object](
                chart_type=TableChart.name,
                parameters={"show_metrics": ["layer_*/grad_norm"], "show_hparams": [], "aggregate": "mean"},
            )
        ],
    )

    first = _frame(store, experiment_id, panel)
    _log_a_metric(store, experiment_id, run.id, "layer_3/grad_norm")
    later = _frame(store, experiment_id, panel)

    assert {"layer_1/grad_norm", "layer_2/grad_norm"} <= set(first.columns)
    assert not {"layer_2/acc", "loss"} & set(first.columns)
    assert "layer_3/grad_norm" in later.columns


def test_a_series_band_panel_reads_the_spread_of_the_matched_metrics_on_the_newest_run(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    """The band reads only the grid steps of the newest run, and a metric matching the pattern logged later moves it."""
    older = store.create_run(models.NewRun(experiment_id=experiment_id))
    newer = store.create_run(models.NewRun(experiment_id=experiment_id))

    def log(run: models.Run, step: int, metrics: dict[str, float]) -> None:
        store.log_metrics(
            [
                models.LoggedMetrics(
                    metrics=metrics, step=step, experiment_id=experiment_id, run_id=run.id, timestamp_utc=_TS
                )
            ]
        )

    for run in (older, newer):
        for step in range(3):
            log(
                run,
                step,
                {"layer_1/grad_norm": float(step), "layer_2/grad_norm": float(step) + 2, "loss": 9.0},
            )
    panel = PanelInstance[pd.DataFrame, object](
        name="p",
        charts=[
            ChartInstance[pd.DataFrame, object](
                chart_type=SeriesBandChart.name,
                parameters={"metrics": ["layer_*/grad_norm"], "grid": 8, "runs": 1},
            )
        ],
    )
    (chart,) = panel.charts

    df = _frame(store, experiment_id, panel)
    before = panel_data.chart_data_fingerprint(df)
    log(newer, 1, {"layer_3/grad_norm": 7.0})
    later = _frame(store, experiment_id, panel)

    column = models.SeriesBandRequest(frozenset({"layer_*/grad_norm"}), grid=8, runs=1).column
    bands = [band for cell in df[column].dropna() for band in cell]
    assert {band.run_id for band in bands} == {newer.id}
    assert [band.step for band in bands] == [0, 1, 2]
    assert bands[1] == models.SeriesBand(
        newer.id, "", 1, 2, 1.0, 1.0, 1.0, 3.0, 3.0, 2.0, "layer_1/grad_norm", "layer_2/grad_norm"
    )
    assert isinstance(chart.render(df), dmc.Stack)
    assert panel_data.chart_data_fingerprint(later) != before


def test_a_series_band_panel_reads_a_band_for_each_group_of_a_family_in_one_read(
    store: SQLLiteStore, experiment_id: models.ExperimentId
) -> None:
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    store.log_metrics(
        [
            models.LoggedMetrics(
                metrics={"acc/1/dog": 1.0, "acc/2/dog": 3.0, "acc/1/cat": 10.0, "loss": 9.0},
                step=0,
                experiment_id=experiment_id,
                run_id=run.id,
                timestamp_utc=_TS,
            )
        ]
    )
    panel = PanelInstance[pd.DataFrame, object](
        name="p",
        charts=[
            ChartInstance[pd.DataFrame, object](
                chart_type=SeriesBandChart.name, parameters={"metrics": ["acc/#/*"], "group_by": 1}
            )
        ],
    )

    df = _frame(store, experiment_id, panel)

    (request,) = panel.charts[0].data_request().series
    ((cell,),) = [df[request.column].dropna().tolist()]
    assert [(band.group, band.count, band.mean) for band in cell] == [("cat", 1, 10.0), ("dog", 2, 2.0)]


def _two_experiments(store: SQLLiteStore) -> tuple[dict[str, models.ExperimentId], dict[str, models.RunId]]:
    """A "baseline" and a "sweep" experiment of one project, each with a run called "fluffy" that logged a loss."""
    project = store.create_project(models.NewProject(name="p", description="d"))
    experiments: dict[str, models.ExperimentId] = {}
    runs: dict[str, models.RunId] = {}
    for offset, (name, extra) in enumerate((("baseline", None), ("sweep", "acc"))):
        experiment = store.create_experiment(models.NewExperiment(project_id=project.id, name=name))
        run = store.create_run(models.NewRun(experiment_id=experiment.id, name="fluffy"))
        store.log_metrics(
            models.LoggedMetrics(
                metrics={"loss": 1.0 / (offset + 1), **({extra: 0.9} if extra else {})},
                step=step,
                experiment_id=experiment.id,
                run_id=run.id,
                timestamp_utc=_TS,
            )
            for step in range(3)
        )
        experiments[name], runs[name] = experiment.id, run.id
    return experiments, runs


def _lines(column: str) -> PanelInstance[Any, Any]:
    return PanelInstance[Any, Any](
        name="lines",
        charts=[ChartInstance(chart_type=LineChart.name, parameters={"column": column, "x_axis": "step"})],
    )


def test_a_panel_over_several_experiments_is_what_each_draws_alone_and_names_a_run_for_its_experiment(
    store: SQLLiteStore,
) -> None:
    experiments, runs = _two_experiments(store)
    panel = _lines("loss")
    (chart,) = panel.charts
    scope = {experiments[name]: frozenset({runs[name]}) for name in experiments}

    together = panel_data.scope_panel_data(store, scope, panel).for_chart(chart)
    alone = pd.concat(
        [
            panel_data.fetch_panel_data(store, experiments[name], panel, frozenset({runs[name]})).for_chart(
                chart
            )
            for name in experiments
        ],
        ignore_index=True,
    )

    columns = ["run_id", "step", "loss"]
    assert together[columns].equals(alone[columns].sort_values(["run_id", "step"], ignore_index=True))
    assert {runs[name]: set(together[together.run_id == runs[name]][RUN_NAME_COLUMN]) for name in runs} == {
        runs["baseline"]: {"baseline / fluffy"},
        runs["sweep"]: {"sweep / fluffy"},
    }


def test_a_metric_only_one_experiment_logged_is_blank_in_the_others_rows(store: SQLLiteStore) -> None:
    experiments, runs = _two_experiments(store)
    panel = _lines("acc")
    (chart,) = panel.charts

    frame = panel_data.scope_panel_data(
        store, {experiments[name]: frozenset({runs[name]}) for name in experiments}, panel
    ).for_chart(chart)

    assert frame[frame.run_id == runs["baseline"]]["acc"].isna().all()
    assert frame[frame.run_id == runs["sweep"]]["acc"].tolist() == [0.9, 0.9, 0.9]


def test_one_experiments_runs_are_fetched_exactly_as_before_and_no_runs_are_no_rows(
    store: SQLLiteStore,
) -> None:
    experiments, runs = _two_experiments(store)
    panel = _lines("loss")
    (chart,) = panel.charts
    only = {experiments["sweep"]: frozenset({runs["sweep"]})}

    scoped = panel_data.scope_panel_data(store, only, panel).for_chart(chart)
    direct = panel_data.fetch_panel_data(store, experiments["sweep"], panel, frozenset({runs["sweep"]}))

    assert scoped.equals(direct.for_chart(chart))
    assert set(scoped[RUN_NAME_COLUMN]) == {
        "fluffy"
    }  # named for its experiment only when there is more than one
    assert panel_data.scope_panel_data(store, {}, panel).for_chart(chart).empty


_ONE_OF_MANY: dict[str, Callable[[int], dict[str, Any]]] = {
    LineChart.name: lambda i: {"metrics": [f"m{i}"], "x_axis": "step", "smoothing": i / 4},
    TableChart.name: lambda i: {"show_metrics": [f"m{i}"], "show_hparams": []},
    SeriesBandChart.name: lambda i: {"metrics": [f"m{i}", "m0"], "runs": 1 + i % 3, "grid": 2 + i},
    FileListChart.name: lambda i: {"key": f"file{i}"} if i % 2 else {"key_prefix": f"dir{i}/"},
    ImageChart.name: lambda i: {"key": f"file{i}"},
    PlotlyChart.name: lambda i: {"key": f"file{i}"},
    ConsoleChart.name: lambda i: {"key": f"file{i}", "order": "newest_first" if i % 2 else "oldest_first"},
    HistogramChart.name: lambda i: {"key": f"h{i}"},
}
"""The settings of each of a panel's charts of a type, by the number of the chart."""


@pytest.mark.usefixtures("_plain_artifact_urls")
@pytest.mark.parametrize("chart_type", _ONE_OF_MANY)
def test_a_panel_of_many_charts_asks_the_database_as_often_as_a_panel_of_one(
    store: SQLLiteStore, experiment_id: models.ExperimentId, chart_type: str
) -> None:
    """And hands each what it would be handed by itself, whatever the others ask for."""
    for first in range(3):
        run = store.create_run(models.NewRun(experiment_id=experiment_id))
        store.log_metrics(
            models.LoggedMetrics(
                metrics={f"m{i}": float(step * i) for i in range(4) if step <= 3 + 2 * i},
                # Each by runs of its own, and one by all.
                histograms={
                    f"h{i}": models.Histogram(edges=[0.0, 1.0], counts=[step]) for i in range(4) if i != first
                },
                step=step,
                experiment_id=experiment_id,
                run_id=run.id,
                timestamp_utc=_TS,
            )
            for step in range(first, 9)
        )
        store.log_artifact_refs(
            [
                models.Artifact(
                    key=key,
                    fname="f.txt",
                    run_id=run.id,
                    experiment_id=experiment_id,
                    step=step,
                    ref=f"r://{run.id}/{key}/{step}",
                )
                for i in range(4)
                for key in (f"file{i}", f"dir{i}/a", f"dir{i}/b")
                for step in range(first, first + i + 1)
            ]
        )
    charts = [
        ChartInstance[Any, Any](chart_type=chart_type, parameters=_ONE_OF_MANY[chart_type](i))
        for i in range(4)
    ]

    def drawn(data: panel_data.PanelData, chart: ChartInstance[Any, Any]) -> pd.DataFrame:
        """
        Its frame but for the rows that hold nothing of it: steps only other charts' metrics were logged at.
        """
        frame = data.for_chart(chart)
        own = [column for column in frame.columns if column not in models.NO_DATA_COLUMNS]
        return frame.dropna(how="all", subset=own).reset_index(drop=True)

    def read(charts: list[ChartInstance[Any, Any]]) -> tuple[int, panel_data.PanelData]:
        panel = PanelInstance[Any, Any](name="p", charts=charts)
        with recorded_statements(store._engine) as statements:
            data = panel_data.fetch_panel_data(store, experiment_id, panel, run_ids=None)
        return len(statements), data

    asked, together = read(charts)

    for chart in charts:
        asked_alone, alone = read([chart])
        assert asked == asked_alone
        pd.testing.assert_frame_equal(drawn(together, chart), drawn(alone, chart))


@pytest.mark.parametrize("chart_type", [LineChart.name, ImageChart.name, FileListChart.name])
def test_a_live_update_asks_the_database_as_often_of_many_charts_as_of_one(
    store: SQLLiteStore, experiment_id: models.ExperimentId, chart_type: str
) -> None:
    """Every page left open asks every few seconds, of all of its charts at once."""
    run = store.create_run(models.NewRun(experiment_id=experiment_id))

    def asked(charts: int) -> int:
        drawn = [
            ChartInstance[Any, Any](chart_type=chart_type, parameters=_ONE_OF_MANY[chart_type](2 * i))
            for i in range(charts)
        ]
        with recorded_statements(store._engine) as statements:
            panel_data.chart_stamps(
                store,
                {experiment_id: frozenset({run.id})},
                drawn,
                {},
                panel_data.ExperimentReads(store, page_size=12),
            )
        return len(statements)

    assert asked(5) == asked(1) > 0


@pytest.mark.parametrize("reserved", COLUMN_PREFIXES)
def test_a_metric_stored_before_its_name_was_reserved_does_not_fail_its_panel(
    store: SQLLiteStore, experiment_id: models.ExperimentId, reserved: str
) -> None:
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    for key in ("loss", f"{reserved}old"):
        # As an earlier release let it be logged.
        old = models.LoggedMetrics.model_construct(
            metrics={key: 1.0}, step=0, experiment_id=experiment_id, run_id=run.id, timestamp_utc=_TS
        )
        store.log_metrics([old])
    everything = ChartInstance[Any, Any](chart_type="line", parameters={"metrics": ["*"], "x_axis": "step"})

    df = _frame(store, experiment_id, PanelInstance[Any, Any](name="p", charts=[everything]))

    assert df["loss"].tolist() == [1.0]
