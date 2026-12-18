"""Grouping helpers shared by chart types that reduce each run to one representative value."""

from __future__ import annotations

import typing

from dlboard.models import (
    ARTIFACT_COLUMN_PREFIX,
    HISTOGRAM_COLUMN_PREFIX,
    HPARAM_COLUMN_PREFIX,
    IDENTITY_COLUMNS,
    NO_DATA_COLUMNS,
    RUN_CONTEXT_COLUMN,
    RUN_NAME_COLUMN,
    KeyPatterns,
    MetricColumn,
    hparam_column,
)

if typing.TYPE_CHECKING:
    from collections.abc import Sequence

    import pandas as pd


def latest_per_run(df: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    """
    One row per run with a value of every one of `columns`: the latest it logged of each, at whatever step.

    Two metrics logged at different steps (one per epoch, one per step) each contribute their own latest, rather
    than there having to be a step that logged both.
    """
    if "step" in df.columns:
        df = df.sort_values(["run_id", "step"])
    # `run_id` may be one of the columns (a bar chart of runs): it is the grouping, so it comes back as the index.
    return (
        df.groupby("run_id")[[column for column in columns if column != "run_id"]]
        .last()
        .dropna()
        .reset_index()
    )


def frame_column(dataframe: pd.DataFrame, name: str) -> str:
    """
    The panel-frame column a chart setting names: a metric's own column, or a hyperparameter's (`hparam_column`).

    A setting that takes either (a bar chart's x-axis, a scatter's axes) names the key alone, and the frame says which it
    is: a hyperparameter's column only exists under its prefixed name.
    """
    prefixed = hparam_column(name)
    return prefixed if prefixed in dataframe.columns else name


def run_names(dataframe: pd.DataFrame) -> dict[int, str]:
    """What each run of a panel frame is called, by id; a run with no name (from before names) is left out."""
    if RUN_NAME_COLUMN not in dataframe.columns:
        return {}
    named = dataframe.drop_duplicates(MetricColumn.RUN_ID)[[MetricColumn.RUN_ID, RUN_NAME_COLUMN]].dropna()
    return {int(run): str(name) for run, name in named.itertuples(index=False)}


_NOT_METRIC_PREFIXES: typing.Final = (HPARAM_COLUMN_PREFIX, ARTIFACT_COLUMN_PREFIX, HISTOGRAM_COLUMN_PREFIX)
"""The columns of a panel frame that hold a hyperparameter, an artifact or a histogram: never a metric a pattern names."""


def metric_columns(dataframe: pd.DataFrame, metrics: Sequence[str]) -> list[str]:
    """
    The metrics of a panel frame that `metrics` names (names, and patterns: `KeyPatterns`), in the order it names them.

    A column that says where a row is (`step`) is a metric only by name: `*` is every metric logged, not `step` too.
    """
    bookkeeping = [c for c in MetricColumn if c in dataframe.columns and c not in IDENTITY_COLUMNS]
    logged = [
        c
        for c in dataframe.columns
        if c not in NO_DATA_COLUMNS and c != RUN_CONTEXT_COLUMN and not c.startswith(_NOT_METRIC_PREFIXES)
    ]
    return KeyPatterns(tuple(metrics)).select([*logged, *bookkeeping], reserved=bookkeeping)


def names_several(metrics: Sequence[str]) -> bool:
    """Whether `metrics` (names and patterns) may name more than one metric: it names several, or a pattern."""
    return len(metrics) > 1 or bool(KeyPatterns(tuple(metrics)).wildcards)


def metric_labels(asked: Sequence[str], keys: list[str]) -> list[str]:
    """
    What each metric of `keys` is called in a chart of several: its key, or what the wildcards of the one pattern stood for.

    `test/f1/*` names `test/f1/cat` "cat"; two metrics it would call alike are called by their keys.
    """
    patterns = KeyPatterns(tuple(asked))
    if len(asked) == 1 and patterns.wildcards:
        captured = ["/".join(patterns.capture(key) or (key,)) for key in keys]
        if len(set(captured)) == len(captured):
            return captured
    return keys


def column_as_metrics(data: object) -> object:  # dlboard-ignore[forbid-string-ignore]
    """A chart's settings as saved before it drew several metrics, when it named its one as `column`: `metrics` of it."""
    if isinstance(data, dict) and "column" in data:
        saved = typing.cast("dict[str, object]", data)
        return {**{k: v for k, v in saved.items() if k != "column"}, "metrics": [saved["column"]]}
    return data
