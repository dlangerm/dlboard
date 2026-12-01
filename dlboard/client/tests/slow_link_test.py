"""
An upload over a link slower than the connect timeout lands, as long as it keeps moving.

A real socket, read slowly by the "server": the bug was in how the body reached it (one `sendall`, whose deadline was the
connect timeout), which no fake `requests` session can show.
"""

from __future__ import annotations

import socket
import threading
import time
from typing import TYPE_CHECKING, Final

import pytest

from dlboard import models
from dlboard.client import _rest_api as backend

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_UPLOAD_BYTES: Final = 12 * 1024 * 1024
"""More than the kernel lets a sender buffer (`tcp_wmem`'s 4 MB at most), so sending it has to wait on the reader."""
_READ_BYTES, _READ_EVERY_S = 128 * 1024, 0.005
"""The server takes 25 MB/s: 12 MB takes it ~0.3 s, three times the connect timeout, and no block waits more than 5 ms."""
_CONNECT_TIMEOUT_S: Final = "0.1"


class SlowServer:
    """Answers one request with a 200 once it has read the whole body, a little at a time."""

    def __init__(self) -> None:
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.received = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.listener.getsockname()[1]}"

    def serve_one(self) -> None:
        connection, _ = self.listener.accept()
        with connection:
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, _READ_BYTES)
            head = b""
            while b"\r\n\r\n" not in head:
                head += connection.recv(4096)
            headers, self.received = head.split(b"\r\n\r\n", 1)[0], len(head.split(b"\r\n\r\n", 1)[1])
            length = next(
                int(line.split(b":", 1)[1])
                for line in headers.split(b"\r\n")
                if line.lower().startswith(b"content-length:")
            )
            while self.received < length:
                time.sleep(_READ_EVERY_S)
                self.received += len(connection.recv(_READ_BYTES))
            connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")


@pytest.fixture
def server() -> Iterator[SlowServer]:
    slow = SlowServer()
    thread = threading.Thread(target=slow.serve_one, daemon=True)
    thread.start()
    with slow.listener:
        yield slow
    thread.join(timeout=5)


def test_an_upload_slower_than_the_connect_timeout_lands_while_it_keeps_moving(
    server: SlowServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: a batch of images over a slow link failed every retry once it took longer than the connect timeout."""
    monkeypatch.setenv("DLBOARD_CONNECT_TIMEOUT_S", _CONNECT_TIMEOUT_S)
    picture = tmp_path / "big.png"
    picture.write_bytes(bytes(_UPLOAD_BYTES))
    artifact = models.NewArtifact(key="eval/sample", fname="big.png", run_id=1, experiment_id=1, step=0)

    backend.BasicDlboardAPI(base_url=server.url).log_artifact_batch([(artifact, picture)])

    assert server.received > _UPLOAD_BYTES
