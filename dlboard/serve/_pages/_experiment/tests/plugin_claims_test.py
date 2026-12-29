"""A registered chart type claims keys (`ChartType.claim_keys`) that auto-generate and the suggestions then chart its way."""

from __future__ import annotations

import typing
from typing import ClassVar

import pandas as pd
import pytest
from pydantic import BaseModel

from dlboard.models import ChartClaim, ChartType, ChartTypeRegistry, DataRequest
from dlboard.models._view import ColumnKind
from dlboard.plugins.charts.image_series import ImageChart
from dlboard.plugins.charts.line_chart import LineChart
from dlboard.serve._pages._experiment import _chart_autogen as autogen
from dlboard.serve._pages._experiment._column_catalog import ColumnCatalog

_CATALOG = ColumnCatalog(
    metrics=("val/cm/0,0", "val/cm/0,1", "val/cm/1,0", "val/cm/1,1", "val/loss", "train/loss"),
    artifact_chart_types={"audio/a.wav": "files", "audio/b.wav": "files", "samples/c.png": "image"},
)


class _Keys(BaseModel, frozen=True, extra="forbid"):
    metrics: list[str] = []
    artifacts: list[str] = []


class _Claiming(ChartType[_Keys, pd.DataFrame, None], frozen=True, extra="forbid"):
    """One chart of every key it is offered that starts with `prefix` (metrics) or ends with `suffix` (artifacts)."""

    prefix: ClassVar[str] = "\0"
    suffix: ClassVar[str] = "\0"

    @classmethod
    @typing.override
    def parameter_type(cls) -> type[_Keys]:
        return _Keys

    @classmethod
    @typing.override
    def render(cls, parameters: _Keys, dataframe: pd.DataFrame) -> None:
        return None

    @classmethod
    @typing.override
    def data_request(cls, parameters: _Keys) -> DataRequest:
        return DataRequest(metrics=frozenset(parameters.metrics), artifacts=frozenset(parameters.artifacts))

    @classmethod
    @typing.override
    def natural_width(cls, parameters: _Keys) -> int:
        return 400

    @classmethod
    @typing.override
    def claim_keys(
        cls, metrics: typing.Sequence[str], artifacts: typing.Sequence[str]
    ) -> list[ChartClaim[_Keys]]:
        keys = _Keys(
            metrics=[k for k in metrics if k.startswith(cls.prefix)],
            artifacts=[k for k in artifacts if k.endswith(cls.suffix)],
        )
        if not keys.metrics and not keys.artifacts:
            return []
        return [ChartClaim(keys, frozenset(keys.metrics), frozenset(keys.artifacts))]


class _Matrix(_Claiming, frozen=True, extra="forbid"):
    name: ClassVar[str] = "test-matrix"
    prefix: ClassVar[str] = "val/cm/"


class _Rival(_Claiming, frozen=True, extra="forbid"):
    """Registered after `_Matrix`, and claims what it claims too."""

    name: ClassVar[str] = "test-rival"
    prefix: ClassVar[str] = "val/"


class _Sound(_Claiming, frozen=True, extra="forbid"):
    name: ClassVar[str] = "test-sound"
    suffix: ClassVar[str] = ".wav"


class _Liar(_Claiming, frozen=True, extra="forbid"):
    """Claims a key it was not offered beside one it was: the whole claim is refused."""

    name: ClassVar[str] = "test-liar"

    @classmethod
    @typing.override
    def claim_keys(
        cls, metrics: typing.Sequence[str], artifacts: typing.Sequence[str]
    ) -> list[ChartClaim[_Keys]]:
        return [ChartClaim(_Keys(metrics=["train/loss"]), frozenset({"train/loss", "never/logged"}))]


@pytest.fixture(autouse=True)
def _registered(monkeypatch: pytest.MonkeyPatch) -> None:
    for chart_type in (LineChart, ImageChart, _Matrix, _Rival, _Sound, _Liar):
        monkeypatch.setitem(ChartTypeRegistry._all_charts, chart_type.name, chart_type)


def test_auto_generate_charts_claimed_keys_their_way_in_the_panel_of_the_first_key() -> None:
    uncharted = autogen.find_uncharted_keys([], _CATALOG)

    panels = autogen.panels_with(
        [],
        autogen.build_suggestions(uncharted, _CATALOG, delimiter="/", mode="prefix"),
        single_value=lambda _metrics: frozenset(),
    )

    charts = {panel.name: [(c.chart_type, c.parameters) for c in panel.charts] for panel in panels}
    assert charts["val"] == [
        (
            _Matrix.name,
            {"metrics": ["val/cm/0,0", "val/cm/0,1", "val/cm/1,0", "val/cm/1,1"], "artifacts": []},
        ),
        (_Rival.name, {"metrics": ["val/loss"], "artifacts": []}),
    ]
    assert charts["audio (artifacts)"] == [
        (_Sound.name, {"metrics": [], "artifacts": ["audio/a.wav", "audio/b.wav"]})
    ]
    assert [c for c, _ in charts["train"]] == ["line"]
    assert [c for c, _ in charts["samples (artifacts)"]] == ["image"]
    assert autogen.find_uncharted_keys(panels, _CATALOG) == autogen.LoggedKeys(metrics=[], artifacts=[])


def test_the_suggestions_offer_a_claimed_chart_in_place_of_a_chart_of_each_key() -> None:
    uncharted = autogen.find_uncharted_keys([], _CATALOG)

    suggestions = autogen.build_suggestions(uncharted, _CATALOG, delimiter="/", mode="prefix")

    assert sorted((s.kind, s.key, s.panel_name, s.charts()[0].chart_type) for s in suggestions) == [
        (ColumnKind.ARTIFACT, "samples/c.png", "samples (artifacts)", "image"),
        (ColumnKind.CLAIMED, "audio/a.wav", "audio (artifacts)", _Sound.name),
        (ColumnKind.CLAIMED, "val/cm/0,0", "val", _Matrix.name),
        (ColumnKind.CLAIMED, "val/loss", "val", _Rival.name),
        (ColumnKind.METRIC, "train/loss", "train", "line"),
    ]
