"""
`types/models.d.ts`: what the browser's scripts are told the server sends them, generated from the models that send it.

A script reads a model's JSON (`model_dump(mode="json")`, a `dcc.Store`'s data) and is type-checked by `tsc` against
the interface generated here, so a model whose fields change while a script still reads the old ones fails `tsc`. A
`UrlState` bound into a script (`ClientsideScript.bind`) gives the type of what the script indexes by its field names.

When the file is stale this test rewrites it and fails: commit the new file.
"""

import json
from pathlib import Path
from typing import Final, cast, override

from pydantic import BaseModel
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue, models_json_schema
from pydantic_core import core_schema

from dlboard.client.artifacts.overlay import Box, ImageMask, OverlayFile, Polygon, Polyline
from dlboard.plugins.charts._layers import DrawnLayer
from dlboard.plugins.charts.console import Shown
from dlboard.plugins.charts.image_series import _GridLayout, _ImageSeriesData
from dlboard.plugins.charts.parallel_coordinates import ParallelCoordinatesHover
from dlboard.plugins.charts.plotly_chart import _Figures, _RunFigures
from dlboard.plugins.charts.series_band import SeriesBandHover
from dlboard.plugins.charts.table_chart import _ShownPicture
from dlboard.serve._pages._card_grid import CardQuery
from dlboard.serve._pages._experiment._page_selection import ChartsRequest, PanelsRequest
from dlboard.serve._pages._experiment._paging import Paging
from dlboard.serve._pages._experiment._panel_actions import PanelActions, PanelCommandRequest, PanelMenu
from dlboard.serve._pages._experiment._run_compare import CompareQuery
from dlboard.serve._pages._pins._pin_view import PinCell
from dlboard.serve._pages._pins._pinned_runs import PinFilter

GENERATED: Final = Path(__file__).parents[2] / "types" / "models.d.ts"

SENT: Final[dict[str, type[BaseModel]]] = {
    "ChartsRequest": ChartsRequest,
    "ConsoleShown": Shown,
    "DrawnLayer": DrawnLayer,
    "ImageGridLayout": _GridLayout,
    "ImageSeriesData": _ImageSeriesData,
    "Overlay": OverlayFile,
    "OverlayBox": Box,
    "OverlayMask": ImageMask,
    "OverlayPolygon": Polygon,
    "OverlayPolyline": Polyline,
    "Paging": Paging,
    "ParallelCoordinatesHover": ParallelCoordinatesHover,
    "PanelActions": PanelActions,
    "PanelCommandRequest": PanelCommandRequest,
    "PanelMenu": PanelMenu,
    "PanelsRequest": PanelsRequest,
    "PinCell": PinCell,
    "PlotlyChartData": _Figures,
    "PlotlyRunFigures": _RunFigures,
    "SeriesBandHover": SeriesBandHover,
    "ViewedPicture": _ShownPicture,
}
"""Each model a script reads, by the name its JSDoc calls it. A model they hold is generated too, by its class name."""

URL_PARAMS: Final[dict[str, type[BaseModel]]] = {
    "CardQueryParams": CardQuery,
    "CompareQueryParams": CompareQuery,
    "PinFilterParams": PinFilter,
}
"""Each query whose params a script is bound to (`url_params`), by its field names: the type of what it is bound to."""


class _AsDumped(GenerateJsonSchema):
    """A model's schema as `model_dump` sends it: every field is there, a default one too."""

    @override
    def field_is_required(
        self,
        field: core_schema.ModelField | core_schema.DataclassField | core_schema.TypedDictField,
        total: bool,
    ) -> bool:
        return self.mode == "serialization" or super().field_is_required(field, total)


_SCALARS: Final = {
    "string": "string",
    "integer": "number",
    "number": "number",
    "boolean": "boolean",
    "null": "null",
}


def _type(schema: JsonSchemaValue, names: dict[str, str]) -> str:  # noqa: PLR0911 -- one return per kind of schema
    """
    The TypeScript type of the JSON `schema` describes, naming each definition it refers to as `names` does.

    A schema of a type with no case here (an array of no one type, say) is a `KeyError`, to be given one: never a looser type.
    """
    match schema:
        case {"$ref": str(ref)}:
            return names[ref.removeprefix("#/$defs/")]
        case {"anyOf": list(options)} | {"oneOf": list(options)}:
            return " | ".join(
                dict.fromkeys(_type(option, names) for option in cast("list[JsonSchemaValue]", options))
            )
        case {"enum": list(values)}:
            return " | ".join(json.dumps(value) for value in cast("list[object]", values))
        case {"const": value}:
            return json.dumps(value)
        case {"type": "array", "prefixItems": list(items)}:
            return f"[{', '.join(_type(item, names) for item in cast('list[JsonSchemaValue]', items))}]"
        case {"type": "array", "items": dict(items)}:
            item = _type(items, names)
            return f"({item})[]" if "|" in item else f"{item}[]"
        case {"type": "object"}:
            values = schema.get("additionalProperties")
            return f"Record<string, {_type(values if isinstance(values, dict) else {}, names)}>"
        case {"type": str(scalar)}:
            return _SCALARS[scalar]
        case _:
            return "unknown"


def _doc(schema: JsonSchemaValue, indent: str = "") -> list[str]:
    """The first paragraph of what `schema` describes, as a doc comment."""
    match schema:
        case {"description": str(description)}:
            return [f"{indent}/** {' '.join(description.split('\n\n')[0].split())} */"]
        case _:
            return []


def _declaration(name: str, schema: JsonSchemaValue, names: dict[str, str]) -> list[str]:
    """A definition of the schema, as an interface of its properties or else as a type."""
    match schema:
        case {"properties": dict(properties)}:
            members = [
                line
                for field, member in cast("dict[str, JsonSchemaValue]", properties).items()
                for line in [*_doc(member, "    "), f"    {field}: {_type(member, names)};"]
            ]
            return [*_doc(schema), f"interface {name} {{", *members, "}"]
        case _:
            return [*_doc(schema), f"type {name} = {_type(schema, names)};"]


def _generated() -> str:
    """What `types/models.d.ts` should hold."""
    refs, schema = models_json_schema(
        [(model, "serialization") for model in SENT.values()], by_alias=False, schema_generator=_AsDumped
    )
    definitions: dict[str, JsonSchemaValue] = schema["$defs"]
    sent = {
        refs[model, "serialization"]["$ref"].removeprefix("#/$defs/"): name for name, model in SENT.items()
    }
    names = {key: sent.get(key, key.lstrip("_")) for key in definitions}
    assert len(set(names.values())) == len(names), f"two definitions share a name: {names}"
    params = [
        line
        for name, model in URL_PARAMS.items()
        for line in [
            "",
            f"/** What a script is bound to by `{model.__name__}.url_params()`: each field's query param. */",
            f"type {name} = Record<{' | '.join(json.dumps(field) for field in model.model_fields)}, string>;",
        ]
    ]
    lines = [
        "// Generated from the models the server sends the browser by `dlboard/tests/browser_types_test.py`: run that",
        "// test to write it again, never edit it.",
        *(
            line
            for key in sorted(definitions, key=names.__getitem__)
            for line in ["", *_declaration(names[key], definitions[key], names)]
        ),
        *params,
    ]
    return "\n".join(lines) + "\n"


def test_types_models_dts_is_generated_from_the_models() -> None:
    generated = _generated()
    stale = not GENERATED.is_file() or GENERATED.read_text() != generated
    if stale:
        GENERATED.write_text(generated)
    assert not stale, f"{GENERATED.name} was stale, and is written again: commit it"
