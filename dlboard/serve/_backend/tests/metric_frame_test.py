"""Tests for `MetricFrame`'s invariants -- split out of `models/tests/metric_test.py` with the type itself."""

from __future__ import annotations

import pandas as pd
import pendulum
import pytest
from hypothesis import given
from hypothesis import strategies as st

from dlboard import models
from dlboard.models import MetricColumn
from dlboard.serve._backend._metric_frame import MetricFrame, MetricRow

_TS = pendulum.datetime(2026, 1, 1, tz="UTC")


def test_metric_frame_has_fixed_dtypes_even_for_all_null_metrics() -> None:
    frame = MetricFrame.from_rows([MetricRow(models.RunId(1), 0, "loss", None, "2026-01-01T00:00:00Z")])

    dtypes = {column: str(dtype) for column, dtype in frame.to_frame().dtypes.items()}
    assert dtypes[MetricColumn.RUN_ID] == dtypes[MetricColumn.STEP] == "int64"
    assert dtypes["loss"] == "float64"
    assert frame.timestamp_utc.iloc[0] == _TS


def test_metric_frame_from_no_rows_is_empty_but_keeps_its_fixed_columns() -> None:
    frame = MetricFrame.from_rows([])

    assert frame.keys == frozenset()
    assert set(frame.to_frame().columns) == set(MetricColumn)


def test_merged_frames_have_a_row_wherever_any_has_one_and_each_keeps_its_own_key() -> None:
    later = "2026-01-01T00:00:09Z"
    latest = MetricFrame.from_rows([MetricRow(models.RunId(1), 4, "loss", 0.5, later)])
    history = MetricFrame.from_rows(
        [
            MetricRow(models.RunId(run), step, "acc", step / 10, "2026-01-01T00:00:00Z")
            for run in (1, 2)
            for step in range(5)
        ]
    )

    frame = MetricFrame.merged([latest, history])

    assert set(frame.columns) == {*MetricColumn, "loss", "acc"}
    assert [(run, step) for run, step in zip(frame.run_id, frame.step, strict=True)] == [
        (run, step) for run in (1, 2) for step in range(5)
    ]
    assert frame.loss.isna().tolist() == [True] * 4 + [False] + [True] * 5
    assert list(frame.acc) == [0.0, 0.1, 0.2, 0.3, 0.4] * 2
    assert str(frame.loss.dtype) == str(frame.acc.dtype) == "float64"
    # Where both have the row, it is stamped with the earliest of their times.
    assert frame.timestamp_utc.iloc[4] == _TS


def test_merging_frames_that_share_a_key_is_an_error_not_a_silent_pick() -> None:
    first = MetricFrame.from_rows([MetricRow(models.RunId(1), 0, "loss", 1.0, "2026-01-01T00:00:00Z")])
    second = MetricFrame.from_rows([MetricRow(models.RunId(1), 0, "loss", 2.0, "2026-01-01T00:00:00Z")])

    with pytest.raises(ValueError, match="loss"):
        MetricFrame.merged([first, second])


def test_merging_one_frame_is_that_frame() -> None:
    frame = MetricFrame.from_rows([MetricRow(models.RunId(1), 0, "loss", 1.0, "2026-01-01T00:00:00Z")])

    pd.testing.assert_frame_equal(MetricFrame.merged([frame]), frame.to_frame())
    assert set(MetricFrame.merged([]).columns) == set(MetricColumn)


def test_latest_per_run_is_each_keys_last_number_in_the_run() -> None:
    frame = MetricFrame.from_rows(
        [
            MetricRow(models.RunId(1), 0, "loss", 3.0, "2026-01-01T00:00:00Z"),
            MetricRow(models.RunId(1), 1, "loss", 2.0, "2026-01-01T00:00:01Z"),
            MetricRow(models.RunId(1), 2, "loss", None, "2026-01-01T00:00:02Z"),
            MetricRow(models.RunId(1), 0, "acc", None, "2026-01-01T00:00:00Z"),
            MetricRow(models.RunId(2), 0, "loss", 9.0, "2026-01-01T00:00:00Z"),
        ]
    )

    assert frame.latest_per_run() == {1: {"loss": 2.0}, 2: {"loss": 9.0}}


def test_latest_per_run_reads_every_run_of_a_frame_and_nothing_of_an_empty_one() -> None:
    rows = [
        MetricRow(models.RunId(run), step, "loss", float(run * 10 + step), "2026-01-01T00:00:00Z")
        for run in (7, 3, 11)
        for step in range(3)
    ]

    assert MetricFrame.from_rows(rows).latest_per_run() == {
        3: {"loss": 32.0},
        7: {"loss": 72.0},
        11: {"loss": 112.0},
    }
    assert MetricFrame.from_rows([]).latest_per_run() == {}


def test_stacked_frames_have_every_row_of_every_run_and_leave_the_keys_one_lacks_blank() -> None:
    first = MetricFrame.from_rows(
        [
            MetricRow(models.RunId(2), step, key, 1.0, "2026-01-01T00:00:00Z")
            for step in (0, 1)
            for key in ("loss", "acc")
        ]
    )
    second = MetricFrame.from_rows([MetricRow(models.RunId(1), 0, "loss", 0.5, "2026-01-01T00:00:00Z")])

    stacked = MetricFrame.stacked([first, second])

    assert stacked.keys == {"loss", "acc"}
    frame = stacked.to_frame()
    assert list(zip(frame[MetricColumn.RUN_ID], frame[MetricColumn.STEP], strict=True)) == [
        (1, 0),
        (2, 0),
        (2, 1),
    ]
    assert frame["acc"].isna().tolist() == [True, False, False]
    assert MetricFrame.stacked([first]) is first
    assert MetricFrame.stacked([]).keys == frozenset()


def test_frames_of_the_same_run_cannot_be_stacked() -> None:
    frame = MetricFrame.from_rows([MetricRow(models.RunId(1), 0, "loss", 0.5, "2026-01-01T00:00:00Z")])

    with pytest.raises(ValueError, match="same run"):
        MetricFrame.stacked([frame, frame])


_ROWS = st.lists(
    st.builds(
        MetricRow,
        st.sampled_from([models.RunId(1), models.RunId(2)]),
        st.integers(0, 2),
        st.sampled_from(["loss", "acc", "lr"]),
        st.none() | st.sampled_from([0.0, 1.0]),
        st.none() | st.integers(0, 3).map(lambda second: f"2026-01-01T00:00:0{second}Z"),
    ),
    max_size=8,
)


@given(rows=_ROWS, keys=st.frozensets(st.sampled_from(["loss", "acc", "lr"]), min_size=1))
def test_metrics_picked_from_a_frame_are_as_if_they_had_been_read_alone(
    rows: list[MetricRow], keys: frozenset[str]
) -> None:
    """Values and times alike, however the frame was put together (#1053)."""
    alone = MetricFrame.from_rows([row for row in rows if row.key in keys])
    at = [MetricColumn.RUN_ID, MetricColumn.STEP]
    by_run = [MetricFrame.from_rows([row for row in rows if row.run_id == run]) for run in (2, 1)]

    for frame in (MetricFrame.from_rows(rows), MetricFrame.stacked(by_run)):
        picked = frame.select(keys)
        assert picked.keys == alone.keys
        # A step only the others logged stays, with nothing of theirs at it.
        logged = picked.to_frame().merge(alone.to_frame()[at], on=at)
        pd.testing.assert_frame_equal(logged, alone.to_frame(), check_like=True, check_dtype=False)
