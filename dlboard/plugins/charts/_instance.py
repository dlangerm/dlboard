"""
The instance a chart's pattern-matched components are named by: one per chart *and* per settings.

The editor's preview renders a chart with the very settings it is about to be saved with, beside the charts already on
the page: neither the chart's id nor its settings alone keeps the two apart. Dash cannot resolve a `MATCH` callback with
two components under one id, and both would stop responding.

The settings are dumped as JSON (`mode="json"`), so that settings of any type (a date, a path) hash alike.
"""

from __future__ import annotations

import hashlib
import json
import typing

if typing.TYPE_CHECKING:
    from pydantic import BaseModel


def chart_instance(chart_id: str, parameters: BaseModel) -> str:
    """The instance of the chart `chart_id` drawn with `parameters`, for the `instance` key of its components' ids."""
    raw = json.dumps([chart_id, parameters.model_dump(mode="json")], sort_keys=True)
    return hashlib.shake_256(raw.encode()).hexdigest(8)
