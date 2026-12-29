"""Data models for rendering an experiment view."""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import types
import typing
from abc import ABC, abstractmethod

from annotated_types import Ge, Le
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator
from structlog.stdlib import get_logger

from dlboard._compat import StrEnum
from dlboard._telemetry import Attributes, attribute
from dlboard._telemetry.traces import SpanKind, TraceKey, span
from dlboard.models._data_request import DataRequest
from dlboard.models._ids import ExperimentId, ProjectId, RunId, UserId, ViewId

if typing.TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from pydantic import JsonValue

    from dlboard.models._artifact import Artifact

_log = get_logger(__name__)

# Pre-3.12 `TypeVar` style (the client's floor is 3.10). `_Parameters` is a chart type's own
# settings model; `_Dataframe`/`_Chart` are its input/output.
_Parameters = typing.TypeVar("_Parameters", bound=BaseModel)
_Dataframe = typing.TypeVar("_Dataframe")
_Chart = typing.TypeVar("_Chart")

_CHART_ID_LENGTH = 10


@dataclasses.dataclass(frozen=True, slots=True)
class _RenderTrace(Attributes):
    """Which chart a render is: its type, and its id, which finds it (and the panel it is in) on its page."""

    chart_type: str = attribute(TraceKey.CHART_TYPE)
    chart_id: str = attribute(TraceKey.CHART_ID)


@typing.runtime_checkable
class _Tabular(typing.Protocol):
    """A frame that says its size, as a pandas `DataFrame` does: a chart's frame on the server."""

    @property
    def shape(self) -> tuple[int, ...]: ...


@dataclasses.dataclass(frozen=True, slots=True)
class _FrameTrace(Attributes):
    """How much a chart was handed to draw: a render that is slow for its frame's size is slow for another reason."""

    rows: int = attribute(TraceKey.FRAME_ROWS)
    columns: int = attribute(TraceKey.FRAME_COLUMNS)


_FALLBACK_NATURAL_WIDTH: typing.Final = 400
"""Width used for a chart whose persisted `parameters` no longer validate (e.g. after a schema
change), so a single broken chart can't crash the whole panel's layout -- `render()` still raises
for the same case, surfacing as that one chart's own inline error instead."""


MIN_GRID_COLUMNS: typing.Final = 1
MAX_GRID_COLUMNS: typing.Final = 6
GridColumns = typing.Annotated[int, Field(ge=MIN_GRID_COLUMNS, le=MAX_GRID_COLUMNS)]
"""How many columns a panel's `"grid"` layout has -- the one range both the model and the UI use."""

PanelLayout = typing.Literal["packed", "grid", "fill"]
"""How a panel lays out its charts: see `PanelInstance.layout`."""
FILL_MIN_CHART_WIDTH: typing.Final = 400
"""The narrowest a chart of a `"fill"` panel is drawn: its columns are as many as fit at this width."""


class ColumnKind(StrEnum):
    """Registry of dataframe column kinds a chart parameter field can be populated from."""

    METRIC = "metric"
    ARTIFACT = "artifact"
    HISTOGRAM = "histogram"
    SERIES_BAND = "series_band"
    """The spread of several metrics' values at each step of a grid. No chart field is populated from one."""
    SLICE = "slice"
    """
    What a slice of a metric's steps holds beside its highest value (`metric_of_column` says whose). No chart
    field is populated from one.
    """
    FAMILY = "family"
    """Metrics one template names (`test/f1/*`), which auto-generate and its suggestions chart as one. No chart field is populated from one, and no dataframe column is tagged with it."""
    CLAIMED = "claimed"
    """Keys a chart type claims (`ChartType.claim_keys`), which auto-generate and its suggestions chart as it says. No chart field is populated from one, and no dataframe column is tagged with it."""
    HPARAM = "hparam"
    RUN_CONTEXT = "run_context"
    """What produced each run (`RunContext`), which a chart reads whole. No chart field is populated from one."""
    LAYER = "layer"
    """Artifact keys an image chart can draw over a picture besides its own overlays: an `Overlay` logged under a key of its own, or an image. No dataframe column is ever tagged with this kind directly."""
    GROUPING = "grouping"
    """Synthetic kind for fields that group/split by any metric or hparam column, plus `run_id` --
    see `group_columns_by_kind`. No dataframe column is ever tagged with this kind directly."""


class RenderContext(BaseModel, frozen=True, extra="forbid"):
    """What the panel and the page around a chart say about how it is laid out, for a chart that follows them."""

    columns: GridColumns = 3
    """The panel's `grid_columns`: how many items a chart that lays out a grid of its own puts in a row."""

    page_size: int = Field(default=12, ge=1)
    """How many items a chart that pages its own contents shows at once: the viewer's charts-per-page size."""

    chart_id: str = ""
    """
    The chart's own `ChartInstance.id`: a stable handle for naming its components and keying UI state it keeps
    (a grid's sort and filters) across redraws. Empty for a chart rendered on its own.
    """

    viewer_state_key: str = ""
    """
    What a chart that keeps viewer state (`ChartType.viewer_state_type`) names that state by in the browser, so the
    page and the chart agree on where it is kept. Empty for a chart whose viewer state is not kept.
    """


DEFAULT_RENDER_CONTEXT: typing.Final = RenderContext()
"""For a chart rendered on its own, outside any panel or page (a test, a preview)."""


class ColumnChoices(typing.Protocol):
    """
    What an experiment has that a chart's settings can name, as a chart type needs to know it to show its settings.

    The chart editor's `ColumnCatalog` is one; it lives with the page, so a chart type sees it only through this.
    """

    def options(self, kind: ColumnKind) -> list[str]:
        """The names a setting of `kind` can take."""
        ...

    def artifact_keys(self) -> list[str]:
        """Every artifact key the experiment has logged, in key order."""
        ...


FixedRows = dict[str, dict[str, str]]
"""The rows a chart draws without saving them (`ChartType.fixed_table_rows`): for each table setting, a row's key and its label."""


class ParameterFieldType(StrEnum):
    """Widget type a chart parameter field should be rendered as."""

    BOOL = "bool"
    INT = "int"
    FLOAT = "float"
    STR = "str"
    LIST_STR = "list[str]"
    LIST_PATTERN = "list[pattern]"
    """A `list[str]` of names, each of which may instead be a pattern with a `*` or `#` in it (see `KeyPatterns`)."""
    TABLE = "table"
    """A `dict[str, Model]`, edited as a table with a row per entry: its key, then a cell per field of `Model`."""


@dataclasses.dataclass(frozen=True)
class NamePatterns:
    """
    Marks a `list[str]` setting as taking names or `prefix*` patterns, not only names that exist.

    The editor offers the experiment's names as suggestions but lets anything be typed, which is how a
    setting can ask for every key under a prefix, including ones logged later.
    """


NamePatternList = typing.Annotated[list[str], NamePatterns()]
"""The type of a setting marked `NamePatterns`."""


SettingValue: typing.TypeAlias = bool | int | float | str | list[str] | None
"""What a panel's or a page's chart settings hold for a setting (`ParameterField.layerable`: never a table)."""


@dataclasses.dataclass(frozen=True)
class Layered:
    """
    Marks a Data setting as one that a panel's or a page's chart settings may set for all its charts: an x axis.

    A Display or Advanced setting (how a chart looks) may be set so without a mark. A Data one says what a chart draws,
    and one value of it for every chart would draw the same chart in each, so only one marked `LAYERED` may be.
    """


LAYERED: typing.Final = Layered()
"""The `Layered` mark: `x_axis: Annotated[str, LAYERED]`."""


@dataclasses.dataclass(frozen=True)
class Slider:
    """
    Marks a number setting as edited with a slider, in steps of `step`, rather than typed.

    For a value felt out by trying it: `smoothing: Annotated[float, DISPLAY_SECTION, Slider(step=0.01)] = Field(0.0,
    ge=0, le=0.99)`. The setting needs both bounds (`ge` and `le`), which are the slider's ends. The chart is drawn again as the slider is
    let go, not at every step it passes.
    """

    step: float


@dataclasses.dataclass(frozen=True)
class SettingsSection:
    """
    A titled group of a chart type's settings in the chart editor.

    Mark a setting with one in its `Annotated` metadata (`height: Annotated[int, DISPLAY_SECTION] = 300`); a setting
    with none is in `DATA_SECTION`. The sections show in the order their first setting is declared, and a chart type
    whose settings are all in one section shows them with no heading. A chart type may declare sections of its own.
    """

    title: str
    opened: bool = False
    """Whether the editor shows the section expanded; the rest start collapsed."""


DATA_SECTION: typing.Final = SettingsSection("Data", opened=True)
"""What a chart draws: the metrics, keys and columns it is of. The default section."""
DISPLAY_SECTION: typing.Final = SettingsSection("Display")
"""How it looks: sizes, orientation, axes."""
ADVANCED_SECTION: typing.Final = SettingsSection("Advanced")
"""Settings that rarely need changing, like limits that keep a chart fast."""


class ViewerState(BaseModel, typing.Generic[_Parameters], frozen=True):
    """
    What a viewer changed in a chart without editing it: which layers they showed, a series they hid.

    A chart type with viewer state returns its model from `ChartType.viewer_state_type()`. The state is kept in the
    browser, and "Save as default" makes it the chart's own settings through `applied_to`.
    """

    @abstractmethod
    def applied_to(self, parameters: _Parameters) -> _Parameters:
        """`parameters` (the chart's settings) with this state made its own: what "Save as default" saves."""


@dataclasses.dataclass(frozen=True)
class ChartClaim(typing.Generic[_Parameters]):
    """A chart a chart type would make of some logged keys (`ChartType.claim_keys`), and the keys it covers."""

    parameters: _Parameters
    metrics: frozenset[str] = frozenset()
    """The metrics it charts, which no other chart is made of."""
    artifacts: frozenset[str] = frozenset()
    """The artifact keys it charts, which no other chart is made of."""


class ChartType(ABC, BaseModel, typing.Generic[_Parameters, _Dataframe, _Chart], frozen=True, extra="forbid"):
    """A type of chart."""

    name: typing.ClassVar[str]
    """The name of the chart type."""

    @classmethod
    @abstractmethod
    def parameter_type(cls) -> type[_Parameters]:
        """The parameter container type."""

    @classmethod
    @abstractmethod
    def render(cls, parameters: _Parameters, dataframe: _Dataframe) -> _Chart:
        """Render a chart given an instance."""

    @classmethod
    def render_in(cls, parameters: _Parameters, dataframe: _Dataframe, context: RenderContext) -> _Chart:  # noqa: ARG003
        """Render a chart where `context` places it. A chart that does not follow its panel or page just renders."""
        return cls.render(parameters, dataframe)

    @classmethod
    @abstractmethod
    def data_request(cls, parameters: _Parameters) -> DataRequest:
        """
        Everything a chart with these settings reads (`DataRequest`): what its panel fetches for it.

        It is also what auto-generate goes by to know which keys are charted already, and what the panel's chart filter
        matches against, so a chart that asks for exactly what it draws is cheap to page and easy to find.
        """

    @classmethod
    @abstractmethod
    def natural_width(cls, parameters: _Parameters) -> int:
        """Preferred render width in px, derived from this chart's own settings (e.g. height + aspect ratio)."""

    @classmethod
    def natural_width_in(cls, parameters: _Parameters, context: RenderContext) -> int:  # noqa: ARG003
        """`natural_width` where `context` places the chart, for one whose width depends on it."""
        return cls.natural_width(parameters)

    @classmethod
    def plots(cls, parameters: _Parameters, runs: int, context: RenderContext) -> int:  # noqa: ARG003
        """
        How many plots this chart draws for a page of `runs` runs, each counted against the panel's charts per page.

        One for most: a chart of every run in one figure. A chart that draws a plot per run says how many it would.
        """
        return 1

    @classmethod
    def register(cls, *, allow_override: bool = False) -> None:
        ChartTypeRegistry.register(cls, allow_override=allow_override)

    @classmethod
    @abstractmethod
    def field_column_kinds(cls) -> dict[str, ColumnKind]:
        """
        Map string parameter field names to the column kind that populates them.

        Fields left unlisted are not drawn from the experiment's columns: the chart editor gives them a plain text input.
        """

    @classmethod
    def can_display_artifact(cls, artifact: Artifact) -> bool:  # noqa: ARG003
        """
        Whether this chart type can display `artifact`.

        What auto-generating and suggesting charts go by to pick a chart for an artifact key: the first
        built-in chart type that says yes. An artifact no chart type claims (a histogram of gradients
        logged as a custom kind, say) simply gets no generated chart, rather than one that cannot show it.
        Defaults to `False`, so a chart type that does not display artifacts need not say anything.
        """
        return False

    @classmethod
    def claim_keys(
        cls,
        metrics: typing.Sequence[str],  # noqa: ARG003
        artifacts: typing.Sequence[str],  # noqa: ARG003
    ) -> list[ChartClaim[_Parameters]]:
        """
        The charts of this type that auto-generating and suggesting charts make of these logged keys, none charted yet.

        Each claim covers the keys it charts, and nothing else charts them then: a confusion matrix of every cell of
        `val/cm/#,#` in place of a chart of each cell, say, or one chart of a run's predictions beside their targets.
        Every registered chart type is asked, in the order they were registered (a deployment's plugins, in the
        order it lists them), before the built-in grouping, and is offered only the keys none before it claimed. A chart
        lands in the panel the first key it covers would. Defaults to none.
        """
        return []

    @classmethod
    def can_display_run_context(cls) -> bool:
        """
        Whether this chart type, with its default settings, displays what produced each run (`DataRequest.run_context`).

        What auto-generating and suggesting charts go by for an experiment whose runs recorded a context: the first
        built-in chart type that says yes gets a chart. Defaults to `False`.
        """
        return False

    @classmethod
    def fixed_table_rows(cls, parameters: _Parameters, choices: ColumnChoices) -> FixedRows:  # noqa: ARG003
        """
        The rows of the chart's table settings that the chart draws whether or not they are saved, by setting name.

        An image chart draws every overlay logged over its picture, and saves a row only for one it was told to treat
        differently. A table setting lists these rows in the editor anyway, to restyle: each is shown by its label,
        starting as the chart draws it (a blank row stands for every default), and cannot be renamed or removed, since
        removing it would change nothing. `choices` says what the experiment has. Defaults to none.
        """
        return FixedRows()

    @classmethod
    def viewer_state_type(cls) -> type[ViewerState[_Parameters]] | None:
        """
        The model of what a viewer changes in this chart without editing it: which layers are shown, a series hidden.

        Such state is the viewer's own and instant, kept in the browser (`RenderContext.viewer_state_key`), and never
        changes the saved chart. "Save as default" on the chart's card makes it the chart's own settings
        (`ViewerState.applied_to`). `None` (the default) means the chart keeps none.
        """
        return None


class ParameterField(BaseModel, frozen=True, extra="forbid"):
    """A field describing a chart parameter."""

    name: str
    type: ParameterFieldType
    required: bool
    default: bool | int | float | str | list[str] | dict[str, typing.Any] | None = None
    column_kind: ColumnKind | None = None
    choices: tuple[str, ...] | None = None
    """Fixed set of allowed values for a `Literal[...]`-typed field, rendered as a dropdown."""
    columns: tuple[ParameterField, ...] | None = None
    """For a `TABLE` field, a descriptor of each field of its row model: the cells of a row after its key."""
    minimum: float | None = None
    """The least a number field may be (its `ge`), if the settings model says."""
    maximum: float | None = None
    """The most a number field may be (its `le`), if the settings model says."""
    slider_step: float | None = None
    """For a number field marked `Slider`, its step: it is edited with a slider from `minimum` to `maximum`."""
    layerable: bool = False
    """
    Whether a panel's or a page's chart settings may set it for their charts (`ChartInstance.drawn_with`): a Display or
    Advanced setting, or a Data one marked `LAYERED`, but never a table or a list of name patterns.
    """
    description: str | None = None
    """Help text shown alongside the field's widget: the field's attribute docstring on the settings model."""
    section: SettingsSection = DATA_SECTION
    """The group of settings the editor shows the field in."""
    title: str | None = None
    """What the editor calls the field, if the settings model says (`Field(title=...)`); else its name as a sentence."""

    @property
    def label(self) -> str:
        """What the editor calls the field: its `title`, or its name as a sentence (`tag_precision` is "Tag precision")."""
        return self.title or self.name.replace("_", " ").capitalize()


class UnknownChartTypeError(KeyError):
    """
    No chart plugin registered `chart_type_name`.

    A saved view names a chart type this deployment doesn't have installed (a plugin that was
    removed, or never installed on this server at all). Subclasses `KeyError` so existing
    `except KeyError` handling still catches it; callers that want to react to this specifically
    (as opposed to a bare lookup miss elsewhere) can catch it by name instead.
    """

    def __init__(self, chart_type_name: str) -> None:
        self.chart_type_name = chart_type_name
        super().__init__(
            f"No chart plugin registered for chart type {chart_type_name!r} -- it may need to be installed."
        )


def _fixed_choices(annotation: type[typing.Any] | None) -> tuple[str, ...] | None:
    """The values a `Literal["number", "category"]` or a `StrEnum` allows, else `None`."""
    if typing.get_origin(annotation) is typing.Literal:
        return tuple(str(choice) for choice in typing.get_args(annotation))
    if isinstance(annotation, type) and issubclass(annotation, StrEnum):
        enum_type: type[StrEnum] = annotation
        return tuple(str(member) for member in enum_type)
    return None


_SCALAR_WIDGETS: typing.Final = {
    bool: ParameterFieldType.BOOL,
    float: ParameterFieldType.FLOAT,
    int: ParameterFieldType.INT,
    str: ParameterFieldType.STR,
}


def _widget_for(annotation: type[typing.Any] | None) -> tuple[ParameterFieldType, tuple[str, ...] | None]:
    """The widget a settings field is edited with, and its fixed choices (a dropdown) if it has any."""
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        # Unwrap `X | None` (an optional field) down to the underlying `X` — the widget
        # type is the same either way; only `required` (from `field.is_required()`) differs.
        non_none_args = [a for a in typing.get_args(annotation) if a is not type(None)]
        if len(non_none_args) == 1:
            annotation = non_none_args[0]
    if annotation in _SCALAR_WIDGETS:
        return _SCALAR_WIDGETS[annotation], None
    match annotation:
        case _ if typing.get_origin(annotation) is list and typing.get_args(annotation) == (str,):
            return ParameterFieldType.LIST_STR, None
        case _ if typing.get_origin(annotation) is dict:
            return ParameterFieldType.TABLE, None
        case _ if (choices := _fixed_choices(annotation)) is not None:
            # A fixed set of string choices — rendered as a dropdown rather than a free-text field.
            return ParameterFieldType.STR, choices
        case _:
            msg = f"{annotation} unsupported"
            raise TypeError(msg)


@functools.cache
def _described(chart_type: type[ChartType[typing.Any, typing.Any, typing.Any]]) -> dict[str, ParameterField]:
    """`chart_type`'s settings, described, by the type itself: a type registered again in its place is described anew."""
    describe = ChartTypeRegistry._describe_parameter_fields  # noqa: SLF001 -- the registry's own, cached by type here
    return describe(chart_type.parameter_type(), chart_type.field_column_kinds())


class ChartTypeRegistry:
    """Registry of all chart types."""

    _all_charts: typing.ClassVar[dict[str, type[ChartType[typing.Any, typing.Any, typing.Any]]]] = {}

    @classmethod
    def register(
        cls,
        chart_type: type[ChartType[typing.Any, typing.Any, typing.Any]],
        *,
        allow_override: bool = False,
    ) -> None:
        """Register a chart type."""
        if not allow_override and chart_type.name in cls._all_charts:
            msg = f"Duplicated chart type {chart_type.name=}"
            raise AttributeError(msg)
        cls._all_charts[chart_type.name] = chart_type

    @classmethod
    def get_chart_type(cls, chart_type_name: str) -> type[ChartType[typing.Any, typing.Any, typing.Any]]:
        """Fetch a registered chart type by name. Raises `UnknownChartTypeError` if none is registered."""
        if chart_type_name not in cls._all_charts:
            raise UnknownChartTypeError(chart_type_name)
        return cls._all_charts[chart_type_name]

    @classmethod
    def chart_types(cls) -> list[type[ChartType[typing.Any, typing.Any, typing.Any]]]:
        """Every registered chart type, in the order they were first registered."""
        return list(cls._all_charts.values())

    @classmethod
    def get_registered_chart_types(cls) -> dict[str, dict[str, ParameterField]]:
        """Expose chart metadata for simple editors and plugins."""
        return {name: cls.parameter_fields(name) for name in sorted(cls._all_charts)}

    @classmethod
    def parameter_fields(cls, chart_type_name: str) -> dict[str, ParameterField]:
        """The settings of the chart type `chart_type_name`, described: worked out once a type (every chart drawn asks)."""
        return _described(cls.get_chart_type(chart_type_name))

    @staticmethod
    def _describe_parameter_fields(
        parameter_type: type[BaseModel],
        field_column_kinds: dict[str, ColumnKind],
    ) -> dict[str, ParameterField]:
        """Describe parameter fields for generic UI generation."""
        field_descriptors: dict[str, ParameterField] = {}
        sections: dict[str, SettingsSection] = {}
        for field_name, field in parameter_type.model_fields.items():
            section = next((m for m in field.metadata if isinstance(m, SettingsSection)), DATA_SECTION)
            if sections.setdefault(section.title, section) != section:
                msg = (
                    f"{parameter_type.__name__} has two different settings sections titled {section.title!r}"
                )
                raise ValueError(msg)
            field_type, choices = _widget_for(field.annotation)
            if field_type == ParameterFieldType.LIST_STR and NamePatterns() in field.metadata:
                field_type = ParameterFieldType.LIST_PATTERN
            columns = (
                tuple(
                    ChartTypeRegistry._describe_parameter_fields(
                        typing.get_args(field.annotation)[1], {}
                    ).values()
                )
                if field_type == ParameterFieldType.TABLE
                else None
            )
            minimum = next((typing.cast("float", m.ge) for m in field.metadata if isinstance(m, Ge)), None)
            maximum = next((typing.cast("float", m.le) for m in field.metadata if isinstance(m, Le)), None)
            slider = next((m for m in field.metadata if isinstance(m, Slider)), None)
            if slider is not None and (
                field_type not in (ParameterFieldType.INT, ParameterFieldType.FLOAT)
                or minimum is None
                or maximum is None
            ):
                msg = f"{parameter_type.__name__}.{field_name} is a Slider: it must be a number with both ge and le"
                raise ValueError(msg)
            field_descriptors[field_name] = ParameterField(
                name=field_name,
                type=field_type,
                required=field.is_required(),
                default=field.get_default(call_default_factory=True) if not field.is_required() else None,
                column_kind=field_column_kinds.get(field_name),
                choices=choices,
                columns=columns,
                minimum=minimum,
                maximum=maximum,
                slider_step=slider.step if slider is not None else None,
                layerable=field_type not in (ParameterFieldType.TABLE, ParameterFieldType.LIST_PATTERN)
                and (section != DATA_SECTION or LAYERED in field.metadata),
                description=field.description,
                section=section,
                title=field.title,
            )
        return field_descriptors

    @classmethod
    def _typed_chart(
        cls, chart: ChartInstance[_Dataframe, _Chart]
    ) -> tuple[type[ChartType[typing.Any, typing.Any, typing.Any]], typing.Any]:
        """The registered chart type for `chart`, plus its parameters validated against that type's own model."""
        chart_type = cls.get_chart_type(chart.chart_type)
        return chart_type, chart_type.parameter_type().model_validate(chart.parameters)

    @classmethod
    def current_parameters(cls, chart: ChartInstance[_Dataframe, _Chart]) -> dict[str, object]:
        """
        `chart`'s settings as its chart type reads them now: what a form for editing it starts from.

        A chart saved before a setting was renamed or reshaped still loads (its type translates it), so
        a form built from the saved dict alone would show the new settings' defaults over it. A chart
        that no longer validates, or whose type is not installed, is edited as it was saved.
        """
        try:
            return cls._typed_chart(chart)[1].model_dump(mode="json")
        except (ValidationError, UnknownChartTypeError):
            return chart.parameters

    @classmethod
    def fixed_table_rows(cls, chart: ChartInstance[_Dataframe, _Chart], choices: ColumnChoices) -> FixedRows:
        """The rows `chart` draws without saving them (`ChartType.fixed_table_rows`); none if it cannot be read."""
        try:
            chart_type, parameters = cls._typed_chart(chart)
        except (ValidationError, UnknownChartTypeError):
            return {}
        return chart_type.fixed_table_rows(parameters, choices)

    @classmethod
    def render(
        cls, chart: ChartInstance[_Dataframe, _Chart], dataframe: _Dataframe, context: RenderContext
    ) -> _Chart:
        chart_type, parameters = cls._typed_chart(chart)
        return chart_type.render_in(parameters, dataframe, context)

    @classmethod
    def data_request(cls, chart: ChartInstance[_Dataframe, _Chart]) -> DataRequest:
        chart_type, parameters = cls._typed_chart(chart)
        return chart_type.data_request(parameters)

    @classmethod
    def natural_width(cls, chart: ChartInstance[_Dataframe, _Chart], context: RenderContext) -> int:
        chart_type, parameters = cls._typed_chart(chart)
        return chart_type.natural_width_in(parameters, context)

    @classmethod
    def plots(cls, chart: ChartInstance[_Dataframe, _Chart], runs: int, context: RenderContext) -> int:
        chart_type, parameters = cls._typed_chart(chart)
        return chart_type.plots(parameters, runs, context)

    @classmethod
    def keeps_viewer_state(cls, chart: ChartInstance[_Dataframe, _Chart]) -> bool:
        """Whether a viewer can change `chart` without editing it (see `ChartType.viewer_state_type`)."""
        try:
            return cls.get_chart_type(chart.chart_type).viewer_state_type() is not None
        except UnknownChartTypeError:
            return False

    @classmethod
    def saved_with_viewer_state(
        cls, chart: ChartInstance[_Dataframe, _Chart], state: Mapping[str, JsonValue]
    ) -> ChartInstance[_Dataframe, _Chart]:
        """
        `chart` with a viewer's `state` (as the browser kept it) made its own settings, under the same id.

        Validated by the chart type's own state model, so whatever the browser sent is checked before it is saved.
        """
        chart_type, parameters = cls._typed_chart(chart)
        state_type = chart_type.viewer_state_type()
        if state_type is None:
            msg = f"{chart.chart_type} keeps no viewer state"
            raise ValueError(msg)
        saved: BaseModel = state_type.model_validate(state).applied_to(parameters)
        return chart.model_copy(update={"parameters": saved.model_dump(mode="json")})


class ChartInstance(BaseModel, typing.Generic[_Dataframe, _Chart], frozen=True, extra="forbid"):
    """A chart for a set of metrics."""

    id: str = ""
    """
    A stable handle for this chart (what a `?chart=` deep link points at), unlike its position.

    Never needs to be passed: when absent -- a new chart, or one saved before ids existed -- it's
    derived from the chart's type and parameters, so it's stable across loads without a write. Once
    saved it's kept as-is, so editing a chart's parameters later doesn't change it. Two charts with
    identical type and parameters on one page share an id; a link to either opens the first.
    """

    chart_type: str
    """The type of chart."""

    parameters: dict[str, object] = {}
    """Parameters for the specific chart."""

    locked: bool = False
    """Drawn with its own settings only, whatever its panel's and its page's chart settings say (`drawn_with`)."""

    def drawn_with(self, layers: Sequence[Mapping[str, SettingValue]]) -> ChartInstance[_Dataframe, _Chart]:
        """
        The chart as it is drawn under `layers` of chart settings, a page's then its panel's: the last one says last.

        A setting of a layer is drawn in place of the chart's own if the chart's type has it, lets a layer set it
        (`ParameterField.layerable`), and takes the value; any other is left out, for this chart alone. A layer's setting
        that no chart on the page has waits there for one that has. Never saved: the chart keeps its own settings, which
        are drawn again when a layer stops setting one. A `locked` chart, or one of a type not installed, is itself.
        """
        if self.locked or not any(layers):
            return self
        try:
            chart_type = ChartTypeRegistry.get_chart_type(self.chart_type)
        except UnknownChartTypeError:
            return self
        fields, model = ChartTypeRegistry.parameter_fields(self.chart_type), chart_type.parameter_type()
        parameters = dict(self.parameters)
        for layer in layers:
            for name, value in layer.items():
                if name not in fields or not fields[name].layerable:
                    continue
                try:
                    model.model_validate({**parameters, name: value})
                except ValidationError:
                    continue  # a value this chart's type does not take (a choice it has not got): its own stays
                parameters[name] = value
        return self.model_copy(update={"parameters": parameters})

    @model_validator(mode="before")
    @classmethod
    def _default_id_from_content(cls, data: object) -> object:  # dlboard-ignore[forbid-string-ignore]
        if not isinstance(data, dict):
            return data
        fields = typing.cast("dict[object, object]", data)
        if fields.get("id"):
            return fields
        content = json.dumps(
            [fields.get("chart_type"), fields.get("parameters", {})], sort_keys=True, default=str
        )
        return {**fields, "id": hashlib.sha256(content.encode()).hexdigest()[:_CHART_ID_LENGTH]}

    def render(self, dataframe: _Dataframe, context: RenderContext = DEFAULT_RENDER_CONTEXT) -> _Chart:
        """Render the chart instance, in a span: every way a chart is drawn comes through here."""
        trace = _RenderTrace(chart_type=self.chart_type, chart_id=self.id)
        with span("dlboard.chart.render", SpanKind.INTERNAL, trace) as active:
            if isinstance(dataframe, _Tabular) and len(shape := dataframe.shape) == 2:  # noqa: PLR2004 -- rows by columns
                active.set(_FrameTrace(rows=shape[0], columns=shape[1]))
            return ChartTypeRegistry.render(self, dataframe, context)

    def data_request(self) -> DataRequest:
        """
        What this chart reads (`ChartType.data_request`): nothing, if its type cannot say.

        A chart whose `parameters` no longer validate against its type's settings (saved before a schema change) or
        whose type is not installed reads nothing, rather than taking the rest of its panel's fetch down with it:
        `render()` raises for the same chart, so it shows its own inline error, and data read for it would go unused.
        """
        try:
            return ChartTypeRegistry.data_request(self)
        except (ValidationError, UnknownChartTypeError):
            _log.warning(
                "chart has invalid parameters or an unregistered chart type, reading nothing for it",
                chart_type=self.chart_type,
            )
            return DataRequest()

    def natural_width(self, context: RenderContext = DEFAULT_RENDER_CONTEXT) -> int:
        """Preferred render width in px; a fallback for a chart whose type cannot say (see `data_request`)."""
        try:
            return ChartTypeRegistry.natural_width(self, context)
        except (ValidationError, UnknownChartTypeError):
            _log.warning(
                "chart has invalid parameters or an unregistered chart type, using fallback width",
                chart_type=self.chart_type,
            )
            return _FALLBACK_NATURAL_WIDTH

    def plots(self, runs: int, context: RenderContext = DEFAULT_RENDER_CONTEXT) -> int:
        """How many plots this chart draws for `runs` runs (`ChartType.plots`); a broken chart draws its one error."""
        try:
            return ChartTypeRegistry.plots(self, runs, context)
        except (ValidationError, UnknownChartTypeError):
            return 1


class PanelInstance(BaseModel, typing.Generic[_Dataframe, _Chart], frozen=True, extra="forbid"):
    """A panel containing one or more charts."""

    name: str = ""
    """Human-readable name for the panel."""

    tab: str = ""
    """Which tab this panel is grouped under; empty means the default/ungrouped tab."""

    charts: list[ChartInstance[_Dataframe, _Chart]] = []
    """Charts belonging to this panel."""

    sync: bool = True
    """Whether synced-capable charts in this panel move together: line charts share a hover/tooltip crosshair, image and Plotly charts their step slider."""

    layout: PanelLayout = "fill"
    """
    `"fill"` has as many equal-width columns as fit at `FILL_MIN_CHART_WIDTH`, so a wider screen shows more charts a row,
    each stretched to fill its column; `"packed"` (the default before 0.29, which a panel saved then keeps, since a saved
    panel names its layout) sizes each chart to its own natural width and wraps them left-to-right; `"grid"` forces every
    chart onto an equal-width column instead.
    """

    grid_columns: GridColumns = 3
    """How many equal-width columns the `"grid"` layout has; unused by `"packed"`."""

    chart_settings: dict[str, SettingValue] = {}
    """
    Settings this panel draws its charts with, by name, over the page's and over each chart's own (`drawn_with`).

    Kept whether or not a chart of the panel has the setting: one that has none waits here for a chart that does.
    """

    def drawn(self, page_settings: Mapping[str, SettingValue]) -> PanelInstance[_Dataframe, _Chart]:
        """The panel with each chart as it is drawn: under `page_settings` (its page's chart settings), then its own."""
        if not page_settings and not self.chart_settings:
            return self
        layers = (page_settings, self.chart_settings)
        return self.model_copy(update={"charts": [chart.drawn_with(layers) for chart in self.charts]})

    def render(
        self, dataframes: _Dataframe, page_size: int = DEFAULT_RENDER_CONTEXT.page_size
    ) -> list[_Chart]:
        """Render a panel."""
        context = RenderContext(columns=self.grid_columns, page_size=page_size)
        return [c.render(dataframes, context) for c in self.charts]


class NewPage(BaseModel, typing.Generic[_Dataframe, _Chart], frozen=True, extra="forbid"):
    """A page view model."""

    run_id: RunId | None = None
    """Run ID for the experiment, could be none."""

    experiment_id: ExperimentId | None = None
    """The experiment id associated with this page, could be none."""

    project_id: ProjectId | None = None
    """Project id for this page, could be none."""

    owner_id: UserId | None = None
    """
    `None` for the shared page everyone sees; a user's id for that user's own named view of it.

    A view is an independent copy of the page's panels and settings: editing it never touches the
    shared page (or anyone else's view), and vice versa.
    """

    name: str = ""
    """A view's name, as listed in the view picker. Empty for the shared page."""

    shared: bool = False
    """
    Whether a named view (`owner_id` set) is visible to every project viewer, not just its owner.

    Meaningless for the shared page itself (`owner_id` is `None`), which every project viewer
    already sees. A `False` view is private: only its owner can open it at all, by id/URL or
    otherwise (see `AuthorizingDataStore.get_view`) -- `shared` is what makes a view reachable, and
    listed in everyone else's own view picker, the same as one of their own views.
    """

    panels: list[PanelInstance[_Dataframe, _Chart]] = []
    """The set of panel instances on a page."""

    page_settings: dict[
        str, int | float | bool | str | list[str] | list[int] | dict[str, SettingValue] | None
    ] = {}
    """Page settings: a page's own, typed by the page that keeps them (a chart settings map among them)."""

    @field_validator("panels", "page_settings", mode="before")
    @classmethod
    def deserialize_json(cls, raw_value: dict[str, object] | str) -> dict[str, object]:
        if isinstance(raw_value, str):
            return json.loads(raw_value)
        return raw_value


class Page(NewPage[_Dataframe, _Chart], typing.Generic[_Dataframe, _Chart], frozen=True, extra="forbid"):
    """A page stored in sql."""

    id: ViewId
    """The id the page is stored under."""


class ViewSummary(BaseModel, frozen=True, extra="forbid"):
    """Just enough of a saved view to list it in a picker."""

    id: ViewId
    name: str
