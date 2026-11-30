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
from dlboard.conftest import EVERY_ARTIFACT_BACKEND, ArtifactBackend
from dlboard.plugins.data_stores._thumbnails import THUMBNAIL_SIDE, make_thumbnail, thumbnail_ref
from dlboard.plugins.data_stores.tests.conftest import ingest, wait_until

if TYPE_CHECKING:
    from pathlib import Path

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
    experiment_id: int,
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
