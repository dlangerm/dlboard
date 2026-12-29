"""
Log a Plotly figure, drawn in the browser as the interactive figure it is.

Three ways to use it, all charted by the `plotly` chart:

- A `PlotlyFigure` at each step (a PR curve per epoch): the chart scrubs through the steps.
- One `PlotlyFigure` (step 0): the chart shows it as it is.
- One `PlotlyFigure` with `bind`, a template, then a `PlotlyData` at each step: the chart draws the template with the data
  logged so far in the traces it binds (a heatmap's `z`, a trajectory's `lat` and `lon`), and keeps drawing as more comes.
  A trace can also be bound to a metric the run already logs (`metric("train/loss")`), with no `PlotlyData` for it.

Nothing here imports plotly: a figure is anything with plotly's `to_json`, or a plain mapping of the same shape.
"""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Annotated, Any, Final, Protocol, cast

import numpy as np
import pydantic

from dlboard import models
from dlboard.client._arrays import ArrayLike, TensorLike, to_numpy

if TYPE_CHECKING:
    from pathlib import Path

BINDINGS_MEMBER: Final = "dlboard_bindings"
"""The member of a template's JSON its bindings are kept in, beside plotly's own `data` and `layout`."""

MAX_DATA_VALUES: Final = 1_000_000
"""The most values one `PlotlyData` may hold, over all its columns: a browser fetches and draws each one whole."""

MAX_DATA_DIMENSIONS: Final = 2


class ToPlotlyJson(Protocol):
    """Anything with plotly's `Figure.to_json` -- so the client never imports plotly."""

    def to_json(self) -> str:
        """The figure as plotly's JSON: its `data` (the traces), `layout` and so on."""
        ...


AttributePath = Annotated[str, pydantic.StringConstraints(pattern=r"^[A-Za-z_]\w*(\.[A-Za-z_]\w*)*$")]
"""A trace attribute, dotted the way plotly names a nested one: `x`, `z`, `marker.color`."""

ColumnName = Annotated[str, pydantic.StringConstraints(min_length=1)]


class MetricBinding(pydantic.BaseModel, frozen=True, extra="forbid"):
    """A trace attribute filled from a metric the run logs (`metric("train/loss")`), not from `PlotlyData` (#620)."""

    metric: ColumnName
    """The metric's name, or `step` for the steps it was logged at."""


def metric(name: str) -> MetricBinding:
    """Bind a template's trace attribute to the metric called `name` (or `step`), as each run logged it."""
    return MetricBinding(metric=name)


Bindings = Mapping[int, Mapping[str, str | MetricBinding]]
"""
For each trace, by its position in the figure's `data`, which attribute is filled from which `PlotlyData` column, or
from which metric (`metric`).
"""


class _Figure(pydantic.BaseModel, frozen=True, extra="allow"):
    """What a figure must be for a chart to draw it: plotly's JSON, with its traces, and the bindings of a template."""

    data: list[dict[str, Any]]
    dlboard_bindings: dict[
        pydantic.NonNegativeInt,
        Annotated[dict[AttributePath, ColumnName | MetricBinding], pydantic.Field(min_length=1)],
    ] = {}

    @pydantic.model_validator(mode="after")
    def _bound_traces_exist(self) -> _Figure:
        if missing := sorted(trace for trace in self.dlboard_bindings if trace >= len(self.data)):
            msg = f"bindings name traces {missing}, but the figure has {len(self.data)}"
            raise ValueError(msg)
        return self

    def metrics(self) -> list[str]:
        """The metrics its bindings fill traces from, by name."""
        return sorted(
            {
                source.metric
                for attributes in self.dlboard_bindings.values()
                for source in attributes.values()
                if isinstance(source, MetricBinding)
            }
        )


def _array_values(array: np.ndarray) -> list[pydantic.JsonValue]:
    """`array` as nested lists of plain values, with NaN and infinities as `None` (JSON's `null`, a gap to plotly)."""
    if array.dtype.kind == "f":
        values = array.astype(object)
        values[~np.isfinite(array)] = None
        return values.tolist()
    return [_jsonable(value) for value in array.tolist()]


def _jsonable(value: object) -> pydantic.JsonValue:  # dlboard-ignore[forbid-string-ignore]
    """`value` (anything a figure holds) with every array, tensor and numpy scalar in it as plain values, NaN as `None`."""
    match value:
        case str() | bool() | int() | None:
            return value
        case float():
            return value if math.isfinite(value) else None
        case Mapping():
            mapping = cast("Mapping[object, object]", value)
            return {str(key): _jsonable(item) for key, item in mapping.items()}
        case list() | tuple():
            return [_jsonable(item) for item in cast("Sequence[object]", value)]
        case np.generic():
            return _jsonable(value.item())
        case _ if isinstance(value, TensorLike):
            return _array_values(to_numpy(value))
        case _:
            msg = f"a figure cannot hold a {type(value).__name__}"
            raise TypeError(msg)


def _encoded(document: pydantic.JsonValue) -> bytes:
    return json.dumps(document, allow_nan=False, separators=(",", ":")).encode()


class PlotlyFigure(pydantic.BaseModel, frozen=True, extra="forbid"):
    """A Plotly figure, as plotly's JSON, to log to the backend; a template if it binds traces to data."""

    key: str
    """Key for this artifact."""
    data: bytes
    """The figure, as plotly's JSON."""
    step: int = 0
    """The global step of the trainer. Leave it at 0 for a figure logged once."""
    tags: Mapping[str, models.TagValue] = {}
    """Tags for the figure, for use by plugins."""

    @classmethod
    def from_figure(
        cls,
        figure: ToPlotlyJson | Mapping[str, Any],
        key: str,
        step: int = 0,
        *,
        bind: Bindings | None = None,
        tags: Mapping[str, models.TagValue] | None = None,
    ) -> PlotlyFigure:
        """
        Encode `figure` right now -- it's mutable, and may be changed straight after logging.

        `bind` makes it a template: for each trace (by its position in `figure.data`), which attribute is filled from
        which column of the `PlotlyData` logged for `key` (`{0: {"lat": "lat", "lon": "lon"}}`), or from which metric
        the run logs (`{0: {"x": metric("step"), "y": metric("train/loss")}}`). The rest of the figure (its layout, the
        traces' styles, any trace not bound) is drawn as it is.
        """
        raw = _jsonable(figure) if isinstance(figure, Mapping) else _jsonable(json.loads(figure.to_json()))
        if not isinstance(raw, dict):
            msg = f"a figure is a JSON object, not a {type(raw).__name__}"
            raise TypeError(msg)
        if bind is not None:
            # Keyed by the trace's position as JSON spells it -- a string, which `_Figure` reads back as the number.
            raw[BINDINGS_MEMBER] = {
                str(trace): {
                    path: source.model_dump() if isinstance(source, MetricBinding) else source
                    for path, source in attributes.items()
                }
                for trace, attributes in bind.items()
            }
        checked = _Figure.model_validate(raw)
        if checked.dlboard_bindings:
            raw[BINDINGS_MEMBER] = checked.model_dump(mode="json")[BINDINGS_MEMBER]
        # The server never reads the figure: the metrics it binds go in a tag, so a chart knows to read them with it.
        metrics: dict[str, models.TagValue] = (
            {models.PLOTLY_METRICS_TAG: json.dumps(names)} if (names := checked.metrics()) else {}
        )
        return cls(key=key, data=_encoded(raw), step=step, tags={**(tags or {}), **metrics})

    def to_artifact(
        self, local_temp: Path, run_id: models.RunId, experiment_id: models.ExperimentId
    ) -> tuple[models.NewArtifact, Path]:
        """Convert this artifact."""
        target = local_temp / f"{uuid.uuid4()}{models.PLOTLY_FIGURE_EXTENSION}"
        target.write_bytes(self.data)
        obj = models.NewArtifact(
            key=self.key,
            fname=target.name,
            run_id=run_id,
            experiment_id=experiment_id,
            step=self.step,
            tags=dict(self.tags),
        )
        return obj, target


def _column(name: str, values: ArrayLike | Sequence[str] | float) -> np.ndarray:
    array = np.atleast_1d(to_numpy(values))  # pyrefly: ignore [bad-argument-type]
    if array.ndim > MAX_DATA_DIMENSIONS:
        msg = f"column {name!r} is {array.ndim}-D: a column is a list of values, or a 2-D array of rows"
        raise ValueError(msg)
    return array


class PlotlyData(pydantic.BaseModel, frozen=True, extra="forbid"):
    """
    One step's data for the Plotly template logged under `template`, a column of values for each name its bindings use.

    A chart draws every step's data in step order: a 1-D column is appended to the one before (the points of a
    trajectory), and a 2-D one is stacked under it, row by row (a waterfall; log a single row as shape `(1, n)`). A
    chart can draw only the latest step's instead (a confusion matrix as it is now), or one step at a time.
    """

    template: str
    """The key of the template this data is drawn into."""
    step: int
    """The global step of the trainer."""
    columns: Annotated[Mapping[str, list[Any]], pydantic.Field(min_length=1)]
    """Each column's values: a number, a list, an array or tensor of one or two dimensions, or a list of strings."""
    tags: Mapping[str, models.TagValue] = {}
    """Tags for the data, for use by plugins."""

    @pydantic.field_validator("columns", mode="before")
    @classmethod
    def _as_plain_columns(
        cls, columns: Mapping[str, ArrayLike | Sequence[str] | float]
    ) -> dict[str, list[Any]]:
        arrays = {name: _column(name, values) for name, values in columns.items()}
        if (size := sum(array.size for array in arrays.values())) > MAX_DATA_VALUES:
            msg = f"{size} values in one step's data, more than the {MAX_DATA_VALUES} a chart draws at once"
            raise ValueError(msg)
        return {name: _array_values(array) for name, array in arrays.items()}

    @property
    def key(self) -> str:
        """What the data is logged under: after its template's key (`models.plotly_data_key`), where the chart finds it."""
        return models.plotly_data_key(self.template)

    def to_artifact(
        self, local_temp: Path, run_id: models.RunId, experiment_id: models.ExperimentId
    ) -> tuple[models.NewArtifact, Path]:
        """Convert this artifact."""
        target = local_temp / f"{uuid.uuid4()}{models.PLOTLY_DATA_EXTENSION}"
        target.write_bytes(_encoded({"columns": dict(self.columns)}))
        obj = models.NewArtifact(
            key=self.key,
            fname=target.name,
            run_id=run_id,
            experiment_id=experiment_id,
            step=self.step,
            tags=dict(self.tags),
        )
        return obj, target
