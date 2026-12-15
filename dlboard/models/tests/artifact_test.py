"""What artifact key `NewArtifact` refuses where it is logged, beyond those spelled like a column (`panel_frame_test`)."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from dlboard.models import Artifact, NewArtifact


@given(key=st.text(alphabet="ab/", min_size=1, max_size=5))
def test_a_key_ending_in_a_slash_is_refused_as_it_would_read_as_a_directory(key: str) -> None:
    """One stored before such keys were refused still reads back."""
    fields = {"key": key, "fname": "a.png", "run_id": 1, "experiment_id": 1, "step": 0}

    if key.endswith("/"):
        with pytest.raises(ValidationError, match="directory"):
            NewArtifact(**fields)
    else:
        assert NewArtifact(**fields).key == key
    assert Artifact(**fields, ref="file:///a.png").key == key
