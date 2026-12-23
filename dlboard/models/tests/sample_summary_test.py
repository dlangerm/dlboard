"""`SampleSummary`: what the clusters of many samples keep of them."""

from __future__ import annotations

import math

import numpy as np
import numpy.typing as npt
import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from pydantic import ValidationError

from dlboard.models import SampleSummary
from dlboard.models._sample_summary import _GRID, MAX_CLUSTERS

_LEVELS = st.floats(min_value=-1e6, max_value=1e6, width=32)
_FEW_LEVELS = st.lists(st.integers(0, 40).map(float), min_size=1, max_size=300)


@given(st.lists(_LEVELS, min_size=1, max_size=400) | _FEW_LEVELS, st.integers(3, 20))
def test_a_summary_keeps_every_sample_counted_the_extremes_exact_and_the_mean(
    samples: list[float], clusters: int
) -> None:
    summary = SampleSummary.of(samples, clusters=clusters)

    assert len(summary.values) <= clusters
    assert sum(summary.counts) == len(samples)
    assert (summary.values[0], summary.values[-1]) == (min(samples), max(samples))
    mean = sum(value * count for value, count in zip(summary.values, summary.counts, strict=True)) / len(
        samples
    )
    assert math.isclose(
        mean, sum(samples) / len(samples), abs_tol=1e-9 * max(map(abs, samples)), rel_tol=1e-9
    )


@given(st.lists(st.sampled_from([0.0, 0.1, 1.0, 5.0]), min_size=1, max_size=50))
def test_samples_of_a_few_levels_are_kept_as_they_were(samples: list[float]) -> None:
    summary = SampleSummary.of(samples)

    assert dict(zip(summary.values, summary.counts, strict=True)) == {
        level: samples.count(level) for level in set(samples)
    }


_RNG = np.random.default_rng(0)


@pytest.mark.parametrize(
    "sampled",
    [
        pytest.param(_RNG.normal(60.0, 5.0, 300), id="noise"),
        pytest.param(np.where(_RNG.random(300) < 0.3, 0.0, _RNG.normal(95, 2, 300)), id="stalls"),
        pytest.param(_RNG.normal(60.0, 5.0, 20_000), id="more-than-are-merged-one-by-one"),
        pytest.param(_RNG.uniform(0, 100, 300) + 1000 * (_RNG.random(300) < 0.01), id="spikes"),
    ],
)
def test_every_percentile_is_within_a_few_percent_of_the_range_of_the_samples(
    sampled: npt.NDArray[np.float64],
) -> None:
    """What `MAX_CLUSTERS` says of a window on its own: worst at its rare extremes, where few samples are."""
    samples = np.sort(sampled)
    summary = SampleSummary.of(samples.tolist())

    drawn = np.repeat(summary.values, summary.counts)

    percentiles = np.arange(1, 100)
    ranks = np.ceil(percentiles / 100 * len(samples)).astype(int) - 1
    apart = np.abs(np.subtract(drawn[ranks], samples[ranks]))
    off: npt.NDArray[np.float64] = apart / np.ptp(samples)
    assert len(summary.values) == MAX_CLUSTERS
    assert off.max() < 0.06
    assert off.mean() < 0.02


@given(st.integers(0, 2**32), st.sampled_from([1e-300, 1.0, 1e30]))
@example(0, 1.0)
def test_more_values_than_are_merged_one_by_one_are_summarized_the_same_way(seed: int, scale: float) -> None:
    samples = (np.random.default_rng(seed).normal(size=_GRID * 2) * scale).tolist()

    summary = SampleSummary.of(samples)

    assert sum(summary.counts) == len(samples)
    assert (summary.values[0], summary.values[-1]) == (min(samples), max(samples))


@pytest.mark.parametrize(
    ("values", "counts"),
    [
        pytest.param([], [], id="none"),
        pytest.param([1.0], [1, 2], id="a-count-too-many"),
        pytest.param([2.0, 1.0], [1, 1], id="out-of-order"),
        pytest.param([1.0, 1.0], [1, 1], id="a-value-twice"),
        pytest.param([1.0], [0], id="no-samples"),
        pytest.param([math.nan], [1], id="nan"),
        pytest.param([math.inf], [1], id="infinite"),
        pytest.param([1e300], [1], id="past-32-bits"),
        pytest.param([1.0], [2**32], id="count-past-32-bits"),
        pytest.param(list(map(float, range(257))), [1] * 257, id="too-many"),
    ],
)
def test_what_is_no_summary_is_refused(values: list[float], counts: list[int]) -> None:
    with pytest.raises(ValidationError):
        SampleSummary(values=values, counts=counts)
