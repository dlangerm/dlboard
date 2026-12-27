"""A server that can't start says why, once, as a structured error on the span that failed."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from opentelemetry.trace import StatusCode
from structlog.testing import capture_logs

from dlboard._telemetry.traces import flush
from dlboard.serve import app as build_app
from dlboard.serve._backend._metric_read_settings import warn_of_retired_settings

if TYPE_CHECKING:
    from dash import Dash
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


class _Broken:
    @classmethod
    def plug(cls, app: Dash) -> None:
        msg = "the database is gone"
        raise ConnectionError(msg)


def test_a_plugin_that_fails_to_plug_is_logged_once_as_an_error_and_fails_the_startup_span(
    span_exporter: InMemorySpanExporter,
) -> None:
    with capture_logs() as logs, pytest.raises(ConnectionError, match="the database is gone"):
        build_app([_Broken])
    flush()

    (failure,) = [event for event in logs if event["log_level"] == "error"]
    assert failure["event"] == "dlboard could not start"
    assert failure["exc_info"]
    startup = next(s for s in span_exporter.get_finished_spans() if s.name == "dlboard.startup")
    assert startup.status.status_code is StatusCode.ERROR


def test_a_setting_that_no_longer_does_anything_is_said_so_of_if_it_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DLBOARD_METRIC_SAMPLE_SIZE", "4096")

    with capture_logs() as logs:
        warn_of_retired_settings()

    (warning,) = logs
    assert warning["log_level"] == "warning"
    assert warning["event"].startswith("DLBOARD_METRIC_SAMPLE_SIZE does nothing any more")
