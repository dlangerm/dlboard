"""
A type for each kind of id that is easily taken for another: to the type checker alone, as each is an `int` when it runs.

A page's callbacks and the store's methods pass several ids side by side, and an `int` says nothing about which is which. An
id read from a model has its type already; one that comes from elsewhere is given it where it arrives, `ExperimentId(7)`.
"""

from typing import NewType

ExperimentId = NewType("ExperimentId", int)
"""An experiment's id."""

ProjectId = NewType("ProjectId", int)
"""A project's id."""

RunId = NewType("RunId", int)
"""A run's id."""

UserId = NewType("UserId", int)
"""A user's id."""

ViewId = NewType("ViewId", int)
"""The id of a stored page: a view of an experiment, the page its viewers share, or a comparison."""
