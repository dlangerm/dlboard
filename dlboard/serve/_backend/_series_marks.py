"""What says whether the series a run logged have changed, found without reading them: what a live page asks first."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from dlboard.models import RunId


class SeriesKind(StrEnum):
    """What a series holds, a value of it for each step a run logged it at: each kind is a table of its own."""

    METRICS = "metrics"
    HISTOGRAMS = "histograms"
    ARTIFACTS = "artifacts"


class SeriesMark(NamedTuple):
    """
    How far one run's series of a key has been written, found without reading it (`DataStore.series_marks`).

    A series read between two equal marks is the same series: whatever is logged to it either is its newest
    write or lands behind it, and the run counts those, as it does an artifact deleted or restored.
    """

    run_id: RunId
    key: str
    newest: int
    """The id of the newest write at the series' last step."""
    rewrites: int
    """The run's `Run.rewrites`: of anything it logged, not of this series alone."""


class FamilyMark(NamedTuple):
    """
    What says whether a run's artifacts under a family of keys have changed (`DataStore.artifact_family_marks`).

    Counted, not probed for: a family is often a key a file, so a probe for each would be more reads than
    rows.
    """

    run_id: RunId
    logged: int
    """How many were logged, those deleted included."""
    newest: int
    """The highest id of them."""
    rewrites: int
    """The run's `Run.rewrites`, which counts one deleted or restored."""
