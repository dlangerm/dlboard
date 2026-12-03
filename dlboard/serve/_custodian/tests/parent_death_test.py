"""A process whose server died before it could ask to die with it leaves at once, rather than starting up for nobody."""

from __future__ import annotations

import contextlib
import ctypes
import os
import sys
import time
from typing import TYPE_CHECKING

import psutil
import pytest

from dlboard._mp_context import SPAWN_CONTEXT
from dlboard.conftest import DEADLINE_S
from dlboard.serve._custodian._process import die_with_parent

if TYPE_CHECKING:
    from multiprocessing.synchronize import Event

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="reads the process tree as Linux has it"
)


def _starting(go: Event, parent_pid: int) -> None:
    """A child still starting when its parent dies: it asks only once told to, then starts up for good."""
    go.wait()
    die_with_parent(parent_pid)
    time.sleep(3600)  # building the app, and then serving: what an orphan must never get to


def _server(go: Event, child_pid: ctypes.c_long) -> None:
    child = SPAWN_CONTEXT.Process(target=_starting, args=(go, os.getpid()))
    child.start()
    child_pid.value = child.pid or 0
    time.sleep(3600)


def test_a_child_whose_server_died_while_it_was_starting_exits_instead_of_starting_up() -> None:
    go = SPAWN_CONTEXT.Event()
    child_pid: ctypes.c_long = SPAWN_CONTEXT.RawValue(ctypes.c_long, 0)
    server = SPAWN_CONTEXT.Process(target=_server, args=(go, child_pid))
    server.start()
    deadline = time.monotonic() + DEADLINE_S
    while not child_pid.value:
        assert time.monotonic() < deadline, "the server never started its child"
        time.sleep(0.05)
    child = psutil.Process(child_pid.value)
    try:
        server.kill()
        server.join()
        go.set()
        _, alive = psutil.wait_procs([child], timeout=DEADLINE_S)
        assert alive == []
    finally:
        with contextlib.suppress(psutil.NoSuchProcess):  # gone, as it should be
            child.kill()
