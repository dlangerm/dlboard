"""End-to-end: artifacts logged through the REST client -- uploaded, or linked by ref -- land intact."""

from __future__ import annotations

import time
from http import HTTPStatus
from typing import TYPE_CHECKING

import pytest
import requests
from pydantic import AnyUrl
from urllib3 import encode_multipart_formdata

from dlboard import models
from dlboard.client._rest_api import BasicDlboardAPI
from dlboard.conftest import dispose_stores
from dlboard.plugins import BUILTIN_BACKEND, LOCAL_AUTH
from dlboard.plugins.data_stores import filesystem, sqlite
from dlboard.serve import app as build_app

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from dash import Dash
    from flask.testing import FlaskClient

    from dlboard.conftest import BackendServer

_INGEST_TIMEOUT_S = 10
_INSIDE_THE_FIRST_PARTS_HEADERS = 60
"""Where the test cuts an upload short: before any file is opened for it, which werkzeug would leave unclosed."""


def test_a_batch_of_same_key_artifacts_is_stored_with_each_ones_own_bytes(
    backend_server: BackendServer, tmp_path: Path
) -> None:
    """A training run logs one image per step under one key, and they all arrive in one batch."""
    api = BasicDlboardAPI(backend_server.url)
    experiment = api.get_or_create_experiment(api.get_or_create_project("p").id, "e")
    run = api.create_run(models.NewRun(experiment_id=experiment.id))
    blobs = {step: bytes([step + 1]) * 64 for step in range(3)}
    pairs: list[tuple[models.NewArtifact, Path]] = []
    for step, blob in blobs.items():
        path = tmp_path / f"{step}.bin"
        path.write_bytes(blob)
        pairs.append(
            (
                models.NewArtifact(
                    key="img", fname=path.name, run_id=run.id, experiment_id=experiment.id, step=step
                ),
                path,
            )
        )

    api.log_artifact_batch(pairs)

    # The server records an uploaded artifact's ref asynchronously (see `BlobArtifactStore`).
    deadline = time.monotonic() + _INGEST_TIMEOUT_S
    while len(
        stored := list(backend_server.store.fetch_artifacts(experiment_id=experiment.id, run_ids=None))
    ) < len(blobs):
        assert time.monotonic() < deadline, f"only {len(stored)} of {len(blobs)} artifacts were recorded"
        time.sleep(0.1)
    stored_blobs = {
        artifact.step: (tmp_path / "artifacts" / str(AnyUrl(artifact.ref).path).lstrip("/")).read_bytes()
        for artifact in stored
    }
    assert stored_blobs == blobs


def test_a_link_into_the_stores_own_space_round_trips(backend_server: BackendServer, tmp_path: Path) -> None:
    """A client that already wrote a blob into the artifact store's own space may just link it."""
    api = BasicDlboardAPI(backend_server.url)
    experiment = api.get_or_create_experiment(api.get_or_create_project("p").id, "e")
    run = api.create_run(models.NewRun(experiment_id=experiment.id))
    blob = tmp_path / "artifacts" / "already-uploaded.bin"
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(b"already here")
    ref = AnyUrl(f"file:///{blob.relative_to(tmp_path / 'artifacts')}")

    api.log_artifact_batch(
        [
            (
                models.NewArtifact(
                    key="img", fname=blob.name, run_id=run.id, experiment_id=experiment.id, step=0
                ),
                ref,
            )
        ]
    )

    (stored,) = backend_server.store.fetch_artifacts(experiment_id=experiment.id, run_ids=None)
    assert stored.ref == str(ref)


def test_linking_a_ref_outside_the_stores_own_space_is_rejected(
    backend_server: BackendServer, tmp_path: Path
) -> None:
    """A ref the store didn't write and doesn't allowlist must never be servable through it."""
    api = BasicDlboardAPI(backend_server.url)
    experiment = api.get_or_create_experiment(api.get_or_create_project("p").id, "e")
    run = api.create_run(models.NewRun(experiment_id=experiment.id))
    foreign = AnyUrl("file:///etc/passwd")

    with pytest.raises(requests.HTTPError) as exc_info:
        api.log_artifact_batch(
            [
                (
                    models.NewArtifact(
                        key="img", fname="passwd", run_id=run.id, experiment_id=experiment.id, step=0
                    ),
                    foreign,
                )
            ]
        )

    assert exc_info.value.response is not None
    assert exc_info.value.response.status_code == 400
    assert list(backend_server.store.fetch_artifacts(experiment_id=experiment.id, run_ids=None)) == []


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Dash]:
    monkeypatch.setenv("DLBOARD_SQLITE_LOCATION", str(tmp_path / "db.sqlite"))
    monkeypatch.setenv("DLBOARD_ARTIFACT_STORE_LOCATION", str(tmp_path / "artifacts"))
    built = build_app([sqlite, filesystem, *LOCAL_AUTH, *BUILTIN_BACKEND])
    yield built
    dispose_stores(built)


def test_an_upload_cut_short_is_refused_not_answered_as_landed(app: Dash) -> None:
    """
    A client that gave up partway (a write timeout on a slow link) leaves a body that parses to no parts at all.

    Granian hands the app what arrived, as a terminated stream, which this test client does too.
    """
    body, content_type = encode_multipart_formdata(
        [("0", ("a.png", b"x" * 4096, "application/octet")), ("0.json", ("a.png", "{}", "application/json"))]
    )

    client: FlaskClient = app.server.test_client()
    reply = client.post(
        "/api/v1/artifacts",
        data=body[:_INSIDE_THE_FIRST_PARTS_HEADERS],
        content_type=content_type,
        environ_base={"wsgi.input_terminated": True},
    )

    assert reply.status_code == HTTPStatus.BAD_REQUEST
    assert "cut short" in reply.get_json()["error"]
