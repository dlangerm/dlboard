"""Which rows or bars a chart shows when its runs have more than it can."""

from __future__ import annotations

from collections import Counter

import pandas as pd
from hypothesis import given
from hypothesis import strategies as st

from dlboard.plugins.charts._left_out import newest_that_fit


@given(runs=st.lists(st.integers(1, 5), min_size=1, max_size=20), limit=st.integers(1, 12))
def test_the_newest_runs_that_fit_are_shown_whole_or_the_last_of_the_newest_alone(
    runs: list[int], limit: int
) -> None:
    held = Counter(runs)
    fitting = {run for run in held if sum(held[newer] for newer in held if newer >= run) <= limit}
    last_of_newest = [position for position, run in enumerate(runs) if run == max(runs)][-limit:]

    shown = newest_that_fit(pd.Series(runs), limit)

    assert list(shown.index[shown]) == (
        [position for position, run in enumerate(runs) if run in fitting] if fitting else last_of_newest
    )
