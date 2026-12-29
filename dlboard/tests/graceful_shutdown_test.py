"""End-to-end: an artifact upload the server can't take right now is a retryable 503, not a hang or a 500."""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

from dlboard.plugins.data_stores._blob_store import BlobArtifactStore
from dlboard.serve import get_system_artifact_store
from dlboard.serve._backend._app_slot import DASH_APP_EXTENSION

if TYPE_CHECKING:
    from flask.testing import FlaskClient


def test_upload_is_a_503_with_retry_after_when_the_write_worker_has_died(client: FlaskClient) -> None:
    # This client's own app, not Dash's `get_app()`: that is whichever app in the process served first, another test's.
    store = get_system_artifact_store(client.application.extensions[DASH_APP_EXTENSION])
    assert isinstance(store, BlobArtifactStore)
    store.dispose()

    response = client.post(
        "/api/v1/artifacts",
        data={"a": (io.BytesIO(b"x"), "a.png")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 503
    assert response.headers["Retry-After"]
