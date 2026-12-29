"""A picture's thumbnail (#783): made as the picture is stored, served in its place when asked for, deleted with it."""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from PIL import Image
from pydantic import AnyUrl
from werkzeug.datastructures import FileStorage

from dlboard import models
from dlboard.conftest import (
    EVERY_ARTIFACT_BACKEND,
    ArtifactBackend,
    create_entity_chain,
    dispose_stores,
    run_task,
)
from dlboard.plugins import BUILTIN_BACKEND, LOCAL_AUTH
from dlboard.plugins.data_stores import filesystem, sqlite
from dlboard.plugins.data_stores._blob_store import ThumbnailTask, blob_key
from dlboard.plugins.data_stores._thumbnails import THUMBNAIL_SIDE, make_thumbnail, thumbnail_ref
from dlboard.plugins.data_stores.filesystem import FSBlobs
from dlboard.plugins.data_stores.tests.conftest import ingest, wait_until
from dlboard.serve import SQLStoreBase, get_system_data_store
from dlboard.serve import app as build_app

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from dash import Dash

    from dlboard.conftest import MakeBlobStore
    from dlboard.plugins.data_stores._blob_store import BlobBackend
    from dlboard.plugins.data_stores.sqlite import SQLLiteStore


@pytest.fixture(params=EVERY_ARTIFACT_BACKEND)
def artifact_backend(request: pytest.FixtureRequest) -> ArtifactBackend:
    """Every backend: each writes and deletes the thumbnail through its own `BlobBackend`."""
    return request.param


def _png(width: int, height: int, mode: str = "RGB") -> bytes:
    out = io.BytesIO()
    Image.new("RGBA", (width, height), (200, 30, 30, 128)).convert(mode).save(out, "PNG")
    return out.getvalue()


@settings(max_examples=20, deadline=None)
@given(
    width=st.integers(1, 1600), height=st.integers(1, 1600), mode=st.sampled_from(["RGB", "RGBA", "L", "P"])
)
def test_a_picture_bigger_than_a_thumbnail_is_made_one_of_its_proportions_and_a_smaller_one_is_not(
    tmp_path_factory: pytest.TempPathFactory, width: int, height: int, mode: str
) -> None:
    where = tmp_path_factory.mktemp("thumbnail")
    picture, thumbnail = where / "picture.png", where / "thumbnail"
    picture.write_bytes(_png(width, height, mode))
    with Image.open(picture) as source:
        see_through = source.mode in {"RGBA", "LA"} or "transparency" in source.info

    made = make_thumbnail(picture, thumbnail)

    assert made is (max(width, height) > THUMBNAIL_SIDE)
    assert thumbnail.exists() is made
    if made:
        with Image.open(thumbnail) as small:
            assert small.format == "WEBP"
            assert max(small.size) == THUMBNAIL_SIDE
            assert abs(small.width * height - small.height * width) <= max(
                width, height
            )  # within a pixel's rounding
            assert ("A" in small.mode) is see_through  # a picture's see-through parts stay see-through


def test_a_file_named_like_a_picture_that_is_not_one_is_given_no_thumbnail(tmp_path: Path) -> None:
    picture = tmp_path / "picture.png"
    picture.write_bytes(b"not a picture")

    assert not make_thumbnail(picture, tmp_path / "thumbnail")
    assert not (tmp_path / "thumbnail").exists()


def test_an_uploaded_picture_gets_a_thumbnail_that_is_served_for_it_and_deleted_with_it(
    store: SQLLiteStore,
    experiment_id: models.ExperimentId,
    blob_backend: BlobBackend,
    make_blob_store: MakeBlobStore,
) -> None:
    run = store.create_run(models.NewRun(experiment_id=experiment_id))
    artifact_store = make_blob_store(blob_backend, 10)
    ingest(artifact_store, store)
    uploads = {"big.png": _png(1200, 800), "small.png": _png(64, 64), "notes.txt": b"a few words"}
    artifact_store.log_artifacts(
        [
            (
                models.NewArtifact(key="img", fname=name, run_id=run.id, experiment_id=experiment_id, step=0),
                FileStorage(io.BytesIO(content), filename=name),
            )
            for name, content in uploads.items()
        ]
    )
    wait_until(lambda: len(list(store.fetch_artifacts(experiment_id, run_ids=None))) == len(uploads))

    stored = {a.fname: a for a in store.fetch_artifacts(experiment_id, run_ids=None)}
    assert {name: a.has_thumbnail for name, a in stored.items()} == {
        "big.png": True,
        "small.png": False,  # no bigger than a thumbnail: shown as it is
        "notes.txt": False,
    }
    big = AnyUrl(stored["big.png"].ref)
    assert blob_backend.exists(thumbnail_ref(big))
    assert not blob_backend.exists(thumbnail_ref(AnyUrl(stored["small.png"].ref)))

    artifact_store.delete_artifact(big)

    assert not blob_backend.exists(big)
    assert not blob_backend.exists(thumbnail_ref(big))


def _stored(backend: BlobBackend, where: Path, name: str, content: bytes) -> AnyUrl:
    """`content` written to `backend` as a picture an earlier upload stored, before thumbnails were made."""
    staged = where / f"staged-{name}"
    staged.write_bytes(content)
    ref = backend.ref_for(blob_key(models.ExperimentId(1), models.RunId(1), "img", 0, name))
    backend.write(staged, ref)
    return ref


def test_a_picture_stored_before_is_made_its_thumbnail_from_the_store_and_one_that_cannot_be_is_not(
    blob_backend: BlobBackend, tmp_path: Path, make_blob_store: MakeBlobStore
) -> None:
    blobs = make_blob_store(blob_backend, 1)
    big = _stored(blob_backend, tmp_path, "big.png", _png(1200, 800))
    gone = blob_backend.ref_for(blob_key(models.ExperimentId(1), models.RunId(1), "img", 0, "gone.png"))

    def artifact(ref: AnyUrl, fname: str) -> models.Artifact:
        return models.Artifact(key="img", fname=fname, run_id=1, experiment_id=1, step=0, ref=str(ref))

    assert blobs.thumbnail_of(artifact(big, "big.png"))
    assert blob_backend.exists(thumbnail_ref(big))
    assert not blobs.thumbnail_of(
        artifact(gone, "gone.png")
    )  # its blob is gone: shown whole, never tried again


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Dash]:
    monkeypatch.setenv("DLBOARD_SQLITE_LOCATION", str(tmp_path / "db.sqlite"))
    monkeypatch.setenv("DLBOARD_ARTIFACT_STORE_LOCATION", str(tmp_path / "artifacts"))
    built = build_app([sqlite, filesystem, *LOCAL_AUTH, *BUILTIN_BACKEND])
    yield built
    dispose_stores(built)


def test_the_backfill_looks_at_every_artifact_logged_before_thumbnails_once(
    app: Dash, tmp_path: Path
) -> None:
    store = get_system_data_store(app)
    assert isinstance(store, SQLStoreBase)
    _, experiment_id, run_id, _ = create_entity_chain(store)
    backend = FSBlobs(tmp_path / "artifacts")
    logged = {
        "big.png": _stored(backend, tmp_path, "big.png", _png(1200, 800)),
        "small.png": _stored(backend, tmp_path, "small.png", _png(64, 64)),
        "notes.txt": _stored(backend, tmp_path, "notes.txt", b"a few words"),
    }
    store.log_artifact_refs(
        models.Artifact(
            key=name, fname=name, run_id=run_id, experiment_id=experiment_id, step=0, ref=str(ref)
        )
        for name, ref in logged.items()
    )

    run_task(app, ThumbnailTask.BACKFILL)

    stored = {a.fname: a.has_thumbnail for a in store.fetch_artifacts(experiment_id, run_ids=None)}
    assert stored == {"big.png": True, "small.png": False, "notes.txt": False}
    assert backend.exists(thumbnail_ref(logged["big.png"]))
    assert store.artifacts_awaiting_thumbnails(limit=10) == []  # a run of it from now on finds nothing
