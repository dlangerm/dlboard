"""Tests for the REST client's request shaping (no real HTTP calls)."""

from __future__ import annotations

import contextlib
import json
import warnings
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

import pendulum
import pytest
import requests
from pydantic import SecretStr

from dlboard import models
from dlboard._content_encoding import ContentEncoding, decompress
from dlboard._wire import Resource
from dlboard.client import _rest_api as backend

if TYPE_CHECKING:
    from io import BytesIO


def test_create_path_joins_base_url_and_resource() -> None:
    assert backend.create_path(Resource.PROJECTS, base_url="http://host:1") == "http://host:1/api/v1/projects"


def test_entity_path_defaults_placeholder() -> None:
    assert (
        backend.entity_path(Resource.PROJECTS, base_url="http://host:1")
        == "http://host:1/api/v1/projects/<int:entity_id>"
    )


def test_entity_path_accepts_a_real_id() -> None:
    assert (
        backend.entity_path(Resource.RUNS, entity_id="7", base_url="http://host:1")
        == "http://host:1/api/v1/runs/7"
    )


def test_client_sends_resolved_username_header_on_every_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backend, "resolve_username", lambda: "alice")

    api = backend.BasicDlboardAPI()

    assert api._headers[backend.DLBOARD_USER_HEADER] == "alice"


def test_create_project_sends_the_user_header(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backend, "resolve_username", lambda: "alice")

    captured: dict[str, Any] = {}

    class _FakeResponse:
        status_code = 200
        ok = True

        def raise_for_status(self) -> None:
            return

        def json(self) -> dict[str, Any]:
            return {
                "id": 1,
                "name": "p",
                "description": "d",
                "created_by": None,
                "created_at": "2026-01-01T00:00:00+00:00",
                "deleted_by": None,
                "deleted_at": None,
            }

    def fake_request(_method: str, _url: str, **kwargs: Any) -> _FakeResponse:  # noqa: ANN401
        captured["headers"] = kwargs["headers"]
        return _FakeResponse()

    api = backend.BasicDlboardAPI()
    monkeypatch.setattr(api._session, "request", fake_request)

    api.create_project(models.NewProject(name="p", description="d"))

    assert captured["headers"][backend.DLBOARD_USER_HEADER] == "alice"


def test_an_api_key_over_plain_http_to_a_non_loopback_host_warns() -> None:
    with pytest.warns(UserWarning, match="plain HTTP"):
        backend.BasicDlboardAPI(base_url="http://example.com:8050", api_key=SecretStr("dlb_x"))


def test_an_api_key_over_https_does_not_warn() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        backend.BasicDlboardAPI(base_url="https://example.com:8050", api_key=SecretStr("dlb_x"))


def test_an_api_key_over_plain_http_to_loopback_does_not_warn() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        backend.BasicDlboardAPI(base_url="http://localhost:8050", api_key=SecretStr("dlb_x"))


def test_client_sends_a_timeout_on_every_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: a hung server used to block the training loop forever -- `requests` has no default."""
    captured: dict[str, Any] = {}

    class _FakeResponse:
        status_code = 200
        ok = True

        def raise_for_status(self) -> None:
            return

        def json(self) -> dict[str, Any]:
            return {"id": 1, "username": "me", "server_version": "0.0.0", "api_version": backend.API_VERSION}

    def fake_request(
        _method: str,
        _url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: Any = None,  # noqa: ANN401
        **_kwargs: Any,  # noqa: ANN401
    ) -> _FakeResponse:
        captured["timeout"] = timeout
        return _FakeResponse()

    api = backend.BasicDlboardAPI()
    monkeypatch.setattr(api._session, "request", fake_request)

    api.whoami()

    assert captured["timeout"] == (
        backend.ClientTimeoutSettings().connect_timeout_s,
        backend.ClientTimeoutSettings().read_timeout_s,
    )


class _Reply:
    """A bare `requests.Response` stand-in: a status, headers, and `raise_for_status` for 4xx/5xx."""

    def __init__(
        self, status_code: int, headers: dict[str, str] | None = None, body: dict[str, Any] | None = None
    ) -> None:
        self.status_code = status_code
        self.ok = status_code < 400
        self.reason = "reason"
        self.headers = headers or {}
        self._body = body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code), response=cast("requests.Response", self))

    def json(self) -> dict[str, Any]:
        return self._body or {
            "id": 7,
            "experiment_id": 1,
            "created_at": "2026-01-01T00:00:00+00:00",
            "status": "failed",
        }


@pytest.mark.parametrize(
    ("status_code", "raises"),
    [
        pytest.param(200, False, id="recorded"),
        pytest.param(404, False, id="a-server-without-the-route-or-a-run-that-is-gone"),
        pytest.param(500, True, id="a-real-failure"),
    ],
)
def test_finish_run_reports_how_a_run_ended_and_tolerates_a_server_that_cannot_record_it(
    monkeypatch: pytest.MonkeyPatch, status_code: int, *, raises: bool
) -> None:
    api = backend.BasicDlboardAPI(base_url="http://host:1")
    sent: dict[str, Any] = {}

    def _request(_method: str, url: str, **kwargs: Any) -> _Reply:  # noqa: ANN401
        sent.update(url=url, json=json.loads(cast("BytesIO", kwargs["data"]).getvalue()))
        return _Reply(status_code)

    monkeypatch.setattr(api._session, "request", _request)

    with pytest.raises(requests.HTTPError) if raises else contextlib.nullcontext():
        api.finish_run(7, models.RunStatus.FAILED)

    assert sent["url"] == "http://host:1/api/v1/runs/7/finish"
    assert sent["json"]["status"] == "failed"
    assert sent["json"]["ended_at"]  # stamped by this machine, like the run's created_at


def test_finish_run_sends_the_end_time_it_is_given(monkeypatch: pytest.MonkeyPatch) -> None:
    """For a run being backfilled or imported, whose end is not "now"."""
    api = backend.BasicDlboardAPI(base_url="http://host:1")
    sent: dict[str, Any] = {}

    def _request(_method: str, url: str, **kwargs: Any) -> _Reply:  # noqa: ANN401
        sent.update(url=url, json=json.loads(cast("BytesIO", kwargs["data"]).getvalue()))
        return _Reply(200)

    monkeypatch.setattr(api._session, "request", _request)

    api.finish_run(7, models.RunStatus.FINISHED, ended_at=pendulum.datetime(2026, 1, 1, 12, 30, tz="UTC"))

    assert sent["json"] == {"status": "finished", "ended_at": "2026-01-01T12:30:00Z"}


@pytest.mark.parametrize(
    ("headers", "body", "expected"),
    [
        pytest.param(
            {backend.REQUEST_ID_HEADER: "abc-123"}, None, "500 (server request id abc-123)", id="named"
        ),
        pytest.param({}, None, "500", id="not-named"),
        pytest.param({}, {"error": "project 'p' is locked"}, "500: project 'p' is locked", id="says-why"),
        pytest.param(
            {backend.REQUEST_ID_HEADER: "abc-123"},
            {"error": "no"},
            "500: no (server request id abc-123)",
            id="says-why-and-is-named",
        ),
    ],
)
def test_a_failed_request_says_why_and_names_the_servers_request_id_so_its_log_line_can_be_found(
    monkeypatch: pytest.MonkeyPatch, headers: dict[str, str], body: dict[str, Any] | None, expected: str
) -> None:
    api = backend.BasicDlboardAPI(base_url="http://host:1")
    reply = _Reply(500, headers, body)

    def _request(_method: str, _url: str, **_kwargs: Any) -> _Reply:  # noqa: ANN401
        return reply

    monkeypatch.setattr(api._session, "request", _request)

    with pytest.raises(requests.HTTPError) as caught:
        api.finish_run(7, models.RunStatus.FAILED)

    assert str(caught.value) == expected
    assert caught.value.response is reply  # what `is_rejection` reads


def _layer_artifact(key: str, fname: str, **tags: models.TagValue) -> models.NewArtifact:
    return models.NewArtifact(key=key, fname=fname, tags=tags, run_id=1, experiment_id=1, step=0)


@pytest.mark.parametrize(
    ("artifact", "warned"),
    [
        pytest.param(
            _layer_artifact(f"a{models.OVERLAY_KEY_SUFFIX}", "x.bin"),
            True,
            id="a-file-no-layer-is-drawn-from",
        ),
        pytest.param(
            _layer_artifact(f"a{models.OVERLAY_KEY_SUFFIX}", "x.png"), False, id="an-image-is-a-picture-layer"
        ),
        pytest.param(
            _layer_artifact(f"a{models.OVERLAY_KEY_SUFFIX}", "x.json", **{models.LAYER_KIND_TAG: "shapes"}),
            False,
            id="a-tagged-layer",
        ),
        pytest.param(_layer_artifact("a_overlay", "x.bin"), False, id="another-key"),
        pytest.param(
            _layer_artifact(f"a{models.OVERLAY_KEY_SUFFIX}/truth", "x.bin"), True, id="a-named-overlay-key"
        ),
    ],
)
def test_an_artifact_that_takes_the_overlay_key_suffix_but_cannot_be_a_layer_is_warned_about(
    monkeypatch: pytest.MonkeyPatch, artifact: models.NewArtifact, warned: bool
) -> None:
    api = backend.BasicDlboardAPI()
    monkeypatch.setattr(api, "_upload_artifacts", MagicMock())

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        api.log_artifact_batch([(artifact, Path(artifact.fname))])

    assert [artifact.key in str(w.message) for w in caught] == ([True] if warned else [])


@pytest.mark.parametrize(
    ("accepted", "compressed"),
    [
        pytest.param(["gzip", "zstd", "lz4"], True, id="zstd-among-others"),
        pytest.param(["gzip", "br"], False, id="none-this-client-has"),
        pytest.param(None, False, id="an-older-server-that-lists-none"),
    ],
)
def test_a_metric_batch_is_compressed_only_the_way_the_server_said_it_takes(
    monkeypatch: pytest.MonkeyPatch, accepted: list[str] | None, *, compressed: bool
) -> None:
    """#799: a client sends zstd only to a server that listed it in `whoami`, and a small body as it is."""
    api = backend.BasicDlboardAPI(base_url="http://host:1")
    sent: list[dict[str, Any]] = []
    identity = {"id": 1, "username": "me", "server_version": "0", "api_version": backend.API_VERSION}

    def _request(_method: str, url: str, **kwargs: Any) -> _Reply:  # noqa: ANN401
        sent.append(kwargs)
        listed: dict[str, list[str]] = {} if accepted is None else {"accepted_encodings": accepted}
        return _Reply(200, body={**identity, **listed} if url.endswith(backend.WHOAMI_PATH) else {"ok": True})

    monkeypatch.setattr(api._session, "request", _request)
    batch = [
        models.LoggedMetrics(
            experiment_id=1,
            run_id=2,
            step=step,
            metrics={"train/loss": 1 / (step + 1)},
            timestamp_utc=pendulum.now("UTC"),
        )
        for step in range(50)
    ]
    api.whoami()
    api.log_metric_batch(batch)
    api.heartbeat(2)

    big, small = sent[-2], sent[-1]
    assert big["headers"].get("Content-Encoding") == (ContentEncoding.ZSTD if compressed else None)
    body = cast("BytesIO", big["data"]).getvalue()
    plain = decompress(body, limit=10**7) if compressed else body
    assert json.loads(plain) == [m.model_dump(mode="json") for m in batch]
    assert "Content-Encoding" not in small["headers"]
