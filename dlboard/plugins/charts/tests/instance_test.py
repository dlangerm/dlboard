"""`chart_instance`: one instance per chart and settings, whatever the settings' types."""

import pendulum
from hypothesis import given
from hypothesis import strategies as st
from pydantic import AwareDatetime, BaseModel

from dlboard.plugins.charts._instance import chart_instance


class _Settings(BaseModel, frozen=True):
    key: str
    since: AwareDatetime


_SETTINGS = st.builds(
    _Settings,
    key=st.sampled_from(["a", "b"]),
    since=st.sampled_from([pendulum.datetime(2026, 1, 1), pendulum.datetime(2026, 1, 2)]),
)
_CHART_IDS = st.sampled_from(["", "preview", "saved"])


@given(first=st.tuples(_CHART_IDS, _SETTINGS), second=st.tuples(_CHART_IDS, _SETTINGS))
def test_two_charts_share_an_instance_only_with_the_same_id_and_settings(
    first: tuple[str, _Settings], second: tuple[str, _Settings]
) -> None:
    assert (chart_instance(*first) == chart_instance(*second)) == (first == second)
