"""What a chart's windows of artifacts read: which of the steps a key logged, by run."""

from __future__ import annotations

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from dlboard import models
from dlboard.models import ArtifactWindow, StepRange, WindowAt, steps_around, thinned


@pytest.mark.parametrize(
    ("logged", "most", "kept"),
    [
        (list(range(5)), 8, list(range(5))),
        (list(range(10)), 4, [0, 4, 8, 9]),
        (list(range(11)), 4, [0, 4, 8, 10]),
        (list(range(0, 100, 10)), 3, [0, 40, 80, 90]),
    ],
    ids=["few-enough", "every-4th-and-the-last", "the-last-is-its-own", "by-position-not-value"],
)
def test_long_data_is_thinned_by_a_power_of_two_keeping_the_latest(
    logged: list[int], most: int, kept: list[int]
) -> None:
    assert thinned(logged, most) == kept


def test_the_steps_kept_stay_put_as_a_run_logs_more() -> None:
    before, after = thinned(list(range(20)), 8), thinned(list(range(24)), 8)

    assert before[:-1] == after[: len(before) - 1]


@pytest.mark.parametrize(
    ("window", "selected"),
    [
        (ArtifactWindow("k", 3), {1: {0, 10}, 2: {5}}),
        (ArtifactWindow("k", 1, at=WindowAt.LATEST), {1: {30}, 2: {25}}),
        (ArtifactWindow("k", 2, at=WindowAt.THINNED), {1: {0, 20, 30}, 2: {5, 25}}),
    ],
    ids=["the-first-steps-of-any-run", "each-runs-latest", "each-run-thinned"],
)
def test_a_window_reads_the_steps_it_says_of_the_ones_each_run_logged(
    window: ArtifactWindow, selected: dict[models.RunId, set[int]]
) -> None:
    assert window.selected({models.RunId(1): [0, 10, 20, 30], models.RunId(2): [5, 15, 25]}) == selected


def _shown_at(steps: list[int], slider: int) -> int:
    """The step a run shows with the slider at `slider`: its latest at or before it, else its first (`stepOf`)."""
    return max((step for step in steps if step <= slider), default=steps[0])


@example(logged={1: list(range(100)), 2: [0, 60]}, first=20, length=10).via("a run that logs less often")
@given(
    logged=st.dictionaries(
        st.integers(0, 3), st.lists(st.integers(0, 30), min_size=1, unique=True).map(sorted), max_size=4
    ),
    first=st.integers(0, 30),
    length=st.integers(0, 10),
)
def test_a_window_reads_exactly_each_runs_step_that_a_slider_in_it_shows(
    logged: dict[models.RunId, list[int]], first: int, length: int
) -> None:
    span = StepRange(first, first + length)

    around = steps_around(logged, span)

    assert around == {
        run: {_shown_at(steps, slider) for slider in range(span.first, span.last + 1)}
        for run, steps in logged.items()
    }
