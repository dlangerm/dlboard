"""Downsampling helpers for large chart series (no Dash, no chart types)."""

from __future__ import annotations

import numpy as np
import pandas as pd

DEFAULT_MAX_POINTS = 500
MIN_MAX_POINTS = 3
"""The fewest points a series is thinned to (the first, the last, and one between): a line chart takes no fewer (`max_points`)."""


def _sample_indices(x: np.ndarray, y: np.ndarray, threshold: int) -> np.ndarray:
    """
    Pick `threshold` indices that keep the series' shape, its peaks and valleys.

    Both ends, and of each of `threshold - 2` buckets between them, the point making the largest triangle with the means
    of the buckets either side. Largest-Triangle-Three-Buckets measures a bucket's triangles from the point picked in the bucket before instead, so
    each pick waits for the last: a loop of numpy calls per bucket, which was most of what drawing a panel of line charts
    cost. Measured from that bucket's mean, every bucket is picked at once.
    """
    n = len(x)
    if threshold >= n or threshold < MIN_MAX_POINTS:
        return np.arange(n)
    inner = np.arange(1, n - 1)
    buckets = threshold - 2
    # Contiguous, and none empty: there are more inner points than buckets.
    bucket = ((inner - 1) * buckets) // (n - 2)
    count = np.bincount(bucket, minlength=buckets)
    mean_x = np.bincount(bucket, x[inner], buckets) / count
    mean_y = np.bincount(bucket, y[inner], buckets) / count
    before_x = np.concatenate(([x[0]], mean_x[:-1]))[bucket]
    before_y = np.concatenate(([y[0]], mean_y[:-1]))[bucket]
    after_x = np.concatenate((mean_x[1:], [x[-1]]))[bucket]
    after_y = np.concatenate((mean_y[1:], [y[-1]]))[bucket]
    area: np.ndarray = np.abs(
        # pyrefly: ignore [unknown-argument-type]
        (before_x - after_x) * (y[inner] - before_y) - (before_x - x[inner]) * (after_y - before_y)
    )
    area = np.nan_to_num(area, nan=-1.0)  # a NaN never wins its bucket, nor leaves it without a pick
    starts = np.concatenate(([0], np.cumsum(count)[:-1]))
    largest = np.flatnonzero(np.maximum.reduceat(area, starts)[bucket] == area)
    earliest = np.concatenate(([True], bucket[largest][1:] != bucket[largest][:-1]))  # of a bucket's ties
    return np.concatenate(([0], inner[largest[earliest]], [n - 1]))


def _numeric(x: pd.Series) -> np.ndarray:
    """An x column as floats, a timestamp as its integer value."""
    return (
        x.astype("int64").to_numpy(dtype=float)
        if pd.api.types.is_datetime64_any_dtype(x)
        else x.to_numpy(dtype=float)
    )


def downsample_series(
    df: pd.DataFrame, x_col: str, y_col: str, max_points: int = DEFAULT_MAX_POINTS
) -> pd.DataFrame:
    """Downsample one (x, y) series to at most `max_points` rows, keeping its peaks and valleys."""
    if len(df) <= max_points:
        return df
    return df.iloc[_sample_indices(_numeric(df[x_col]), df[y_col].to_numpy(dtype=float), max_points)]


def downsample_grouped(
    df: pd.DataFrame, x_col: str, y_col: str, group_col: str, max_points: int = DEFAULT_MAX_POINTS
) -> pd.DataFrame:
    """Downsample each group's series (e.g. one line per run) independently, so every line keeps its shape."""
    if df.empty:
        return df
    ordered = df.sort_values([group_col, x_col], ignore_index=True)
    x, y, groups = (
        _numeric(ordered[x_col]),
        ordered[y_col].to_numpy(dtype=float),
        ordered[group_col].to_numpy(),
    )
    starts = np.flatnonzero(np.concatenate(([True], groups[1:] != groups[:-1])))
    picks = [
        start + _sample_indices(x[start:end], y[start:end], max_points)
        for start, end in zip(starts, [*starts[1:], len(ordered)], strict=True)
    ]
    return ordered.iloc[np.concatenate(picks)].reset_index(drop=True)


def shared_sample_grid(
    df: pd.DataFrame, x_col: str, group_col: str, value_cols: list[str], max_points: int = DEFAULT_MAX_POINTS
) -> pd.DataFrame:
    """
    Pick one shared set of x-values per group, from the union of each value column's own picks.

    Two line charts showing different metrics but the same x-axis/grouping (e.g. two charts in the
    same panel) that each downsample independently pick different x-values, so a synced tooltip
    only lines up where their sample sets happen to intersect. Sampling every relevant column
    together and taking the union of their picks means every chart built from this grid shares
    the same x-values, so synced tooltips always land on a real point in every chart.

    Returns a `[group_col, x_col]` frame -- inner-join it against a chart's own (x, y) frame to
    apply the shared grid.
    """
    if df.empty or not value_cols:
        return df.loc[:, [group_col, x_col]].drop_duplicates()

    # Every column is handled as one numpy matrix rather than sliced out of the frame one by one.
    parts: list[pd.DataFrame] = []
    for _, g in df.sort_values([group_col, x_col]).groupby(group_col):
        values = g[value_cols].to_numpy(dtype=float)
        present = ~np.isnan(values)
        counts = present.sum(axis=0)
        # A column within budget keeps every x it has a value at; only longer ones need sampling.
        selected = present[:, counts <= max_points].any(axis=1)
        too_long = np.flatnonzero(counts > max_points)
        if too_long.size:
            x_numeric = _numeric(g[x_col])
            for col in too_long:
                rows = np.flatnonzero(present[:, col])
                selected[rows[_sample_indices(x_numeric[rows], values[rows, col], max_points)]] = True
        if selected.any():
            parts.append(g.loc[selected, [group_col, x_col]].drop_duplicates())
    if not parts:
        return df.loc[:, [group_col, x_col]].drop_duplicates()
    return pd.concat(parts, ignore_index=True)
