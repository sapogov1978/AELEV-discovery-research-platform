"""Transient model failures preserve causes without exposing HTTP content."""

from __future__ import annotations

import http.client
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from advance_screening import qwen
from advance_screening.observability import JsonFormatter
from advance_screening.queue import Lease
from advance_screening.qwen_failures import QwenFailure, safe_code
from advance_screening.worker import Worker


@pytest.fixture
def client(tmp_path: Path) -> qwen.ModelClient:
    (tmp_path / "connection.json").write_text(
        json.dumps(
            {
                "owner": "advance-screening",
                "model_digest": "model",
                "transport": "desktop-loopback",
                "host": "host.docker.internal",
                "port": 18189,
            }
        )
    )
    (tmp_path / "api.key").write_text("synthetic-private-test-key")
    value = qwen.ModelClient(tmp_path, "model")
    value.expected_engine = "engine"
    status(value)
    return value


def status(client: qwen.ModelClient, **changes: Any) -> None:
    (client.root / "status.json").write_text(
        json.dumps(
            {
                "owner": "advance-screening",
                "model_digest": "model",
                "engine_digest": "engine",
                "state": "READY",
                "updated_at": datetime.now(UTC).isoformat(),
                **changes,
            }
        )
    )


def test_completion_retries_same_bytes_with_bounded_pauses(
    client: qwen.ModelClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = Mock(
        side_effect=[
            QwenFailure("ASC_QWEN_TIMEOUT"),
            QwenFailure("ASC_QWEN_CONNECTION_INTERRUPTED"),
            {"choices": []},
        ]
    )
    pause = Mock()
    monkeypatch.setattr(client, "_request", request)
    monkeypatch.setattr(qwen, "sleep", pause)
    payload = {"messages": [{"content": "same immutable material"}]}
    assert client.request("/v1/chat/completions", payload) == {"choices": []}
    assert request.call_count == 3
    assert len({call.args[1] for call in request.call_args_list}) == 1
    assert [call.args[0] for call in pause.call_args_list] == [30, 60]
    assert [item["code"] for item in client.attempts] == [
        "ASC_QWEN_TIMEOUT",
        "ASC_QWEN_CONNECTION_INTERRUPTED",
        "OK",
    ]


def test_exhaustion_retains_exact_last_cause_and_attempts(
    client: qwen.ModelClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = Mock(side_effect=QwenFailure("ASC_QWEN_RUNTIME_NOT_READY"))
    pause = Mock()
    monkeypatch.setattr(client, "_request", request)
    monkeypatch.setattr(qwen, "sleep", pause)
    with pytest.raises(QwenFailure, match="RUNTIME_NOT_READY") as raised:
        client.request("/v1/chat/completions", {})
    assert request.call_count == 3 and pause.call_count == 2
    assert len(raised.value.attempts) == 3
    assert raised.value.attempts[-1]["retry_after_seconds"] == 0


@pytest.mark.parametrize("path", ["/v1/models", "/apply-template", "/tokenize"])
def test_noninference_request_never_loops(
    client: qwen.ModelClient, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    request = Mock(side_effect=QwenFailure("ASC_QWEN_TIMEOUT"))
    pause = Mock()
    monkeypatch.setattr(client, "_request", request)
    monkeypatch.setattr(qwen, "sleep", pause)
    with pytest.raises(QwenFailure):
        client.request(path)
    assert request.call_count == 1
    pause.assert_not_called()


@pytest.mark.parametrize("code", ["AUTH_REJECTED", "RESPONSE_INVALID", "HTTP_ERROR"])
def test_permanent_failure_not_retried(
    client: qwen.ModelClient, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    request = Mock(side_effect=QwenFailure("ASC_QWEN_" + code))
    monkeypatch.setattr(client, "_request", request)
    pause = Mock()
    monkeypatch.setattr(qwen, "sleep", pause)
    with pytest.raises(QwenFailure, match=code):
        client.request("/v1/chat/completions", {})
    assert request.call_count == 1
    pause.assert_not_called()


def test_memory_stop_survives_transport_failure_without_calling_blocked_model(
    client: qwen.ModelClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    status(
        client, state="BLOCKED_MEMORY", reason="HOST_MEMORY_PRESSURE_OR_PROCESS_BUDGET"
    )
    request = Mock(side_effect=QwenFailure("ASC_QWEN_CONNECTION_INTERRUPTED"))
    monkeypatch.setattr(client, "_request", request)
    monkeypatch.setattr(qwen, "sleep", Mock())
    with pytest.raises(QwenFailure, match="HOST_MEMORY_PRESSURE") as raised:
        client.request("/v1/chat/completions", {})
    assert request.call_count == 1
    assert len(raised.value.attempts) == 3


def test_lost_lease_cancels_retry(
    client: qwen.ModelClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = Mock(side_effect=QwenFailure("ASC_QWEN_TIMEOUT"))
    monkeypatch.setattr(client, "_request", request)
    monkeypatch.setattr(qwen, "sleep", Mock())
    client.retry_allowed = lambda: False
    with pytest.raises(QwenFailure, match="RETRY_CANCELLED"):
        client.request("/v1/chat/completions", {})
    assert request.call_count == 1


@pytest.mark.parametrize(
    "change,code",
    [
        ({"engine_digest": "other"}, "IDENTITY_OR_HEARTBEAT_INVALID"),
        ({"state": "STOPPED"}, "HOST_STOPPED"),
        ({"state": "STARTING"}, "HOST_STARTING"),
        (
            {"state": "BLOCKED_MEMORY", "reason": "HOST_MEMORY_BUDGET_UNAVAILABLE"},
            "HOST_MEMORY_BUDGET_UNAVAILABLE",
        ),
        ({"state": "FAILED", "reason": "private unknown error"}, "HOST_NOT_READY"),
        (
            {"updated_at": (datetime.now(UTC) - timedelta(minutes=2)).isoformat()},
            "IDENTITY_OR_HEARTBEAT_INVALID",
        ),
    ],
)
def test_ready_errors_are_specific_but_bounded(
    client: qwen.ModelClient, change: dict[str, Any], code: str
) -> None:
    status(client, **change)
    with pytest.raises(QwenFailure, match=code):
        client.host_status("engine")


@pytest.mark.parametrize("hours", [1, 24, 720])
def test_terminal_stopped_report_remains_a_negative_state_not_identity_failure(
    client: qwen.ModelClient, hours: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    status(
        client,
        state="STOPPED",
        updated_at=(datetime.now(UTC) - timedelta(hours=hours)).isoformat(),
    )
    request = Mock()
    monkeypatch.setattr(client, "_request", request)
    screener = qwen.QwenScreener.__new__(qwen.QwenScreener)
    screener.client = client
    screener.release = {"model_sha256": "model", "engine_sha256": "engine"}
    with pytest.raises(QwenFailure, match="ASC_QWEN_HOST_STOPPED"):
        screener.ready()
    request.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        {"owner": "foreign"},
        {"model_digest": "other"},
        {"engine_digest": "other"},
        {"adapter_digest": "other"},
        {"updated_at": "future"},
    ],
)
def test_terminal_stop_does_not_hide_identity_or_future_time_errors(
    client: qwen.ModelClient, change: dict[str, Any]
) -> None:
    if change.get("updated_at") == "future":
        change = {"updated_at": (datetime.now(UTC) + timedelta(minutes=1)).isoformat()}
    status(client, state="STOPPED", **change)
    with pytest.raises(QwenFailure, match="IDENTITY_OR_HEARTBEAT_INVALID"):
        client.host_status("engine")


@pytest.mark.parametrize(
    "state_value", ["READY", "STARTING", "BLOCKED_MEMORY", "FAILED"]
)
def test_nonterminal_or_other_reports_still_require_fresh_heartbeat(
    client: qwen.ModelClient,
    state_value: str,
) -> None:
    status(
        client,
        state=state_value,
        updated_at=(datetime.now(UTC) - timedelta(hours=1)).isoformat(),
    )
    with pytest.raises(QwenFailure, match="IDENTITY_OR_HEARTBEAT_INVALID"):
        client.host_status("engine")


@pytest.mark.parametrize(
    "exception,code",
    [
        (TimeoutError("private endpoint"), "TIMEOUT"),
        (ConnectionRefusedError("private endpoint"), "CONNECTION_REFUSED"),
        (http.client.RemoteDisconnected("private endpoint"), "CONNECTION_INTERRUPTED"),
        (OSError("private endpoint"), "TRANSPORT_ERROR"),
    ],
)
def test_transport_exception_text_is_not_retained(
    client: qwen.ModelClient,
    monkeypatch: pytest.MonkeyPatch,
    exception: Exception,
    code: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    connection = Mock()
    connection.request.side_effect = exception
    monkeypatch.setattr(
        qwen.http.client, "HTTPConnection", Mock(return_value=connection)
    )
    with pytest.raises(QwenFailure, match=code) as raised:
        client.request("/v1/models")
    assert "private" not in str(raised.value)
    record = json.loads(JsonFormatter().format(caplog.records[-1]))
    assert record["reason_code"] == "ASC_QWEN_" + code
    assert record["attempt_count"] == 1
    assert record["retry_seconds"] == 0
    assert "private" not in json.dumps(record)
    connection.close.assert_called_once()


@pytest.mark.parametrize(
    "http_status,code",
    [
        (401, "AUTH_REJECTED"),
        (403, "AUTH_REJECTED"),
        (429, "RUNTIME_BUSY"),
        (503, "RUNTIME_NOT_READY"),
        (502, "UPSTREAM_UNAVAILABLE"),
        (500, "HTTP_ERROR"),
    ],
)
def test_http_response_body_never_becomes_error_code(
    client: qwen.ModelClient,
    monkeypatch: pytest.MonkeyPatch,
    http_status: int,
    code: str,
) -> None:
    connection = Mock()
    connection.getresponse.return_value = Mock(
        status=http_status, read=Mock(return_value=b"private body")
    )
    monkeypatch.setattr(
        qwen.http.client, "HTTPConnection", Mock(return_value=connection)
    )
    with pytest.raises(QwenFailure, match=code) as raised:
        client.request("/v1/models")
    assert "private" not in json.dumps(raised.value.attempts)


def test_unknown_error_is_sanitized() -> None:
    assert (
        safe_code(ValueError("credentials in arbitrary failure"))
        == "ASC_QWEN_RUNTIME_UNAVAILABLE"
    )


def test_outer_diagnostic_deadline_is_not_retried_as_socket_timeout(
    client: qwen.ModelClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = Mock(side_effect=RuntimeError("DIAGNOSTIC_DEADLINE_EXCEEDED"))
    pause = Mock()
    monkeypatch.setattr(client, "_request", request)
    monkeypatch.setattr(qwen, "sleep", pause)
    with pytest.raises(RuntimeError, match="DIAGNOSTIC_DEADLINE_EXCEEDED"):
        client.request("/v1/chat/completions", {})
    assert request.call_count == 1
    pause.assert_not_called()


def test_worker_preserves_specific_model_failure_and_retry_trail() -> None:
    repository = Mock()
    worker = Worker(repository, Path("unused"), "digest")
    worker.queue = Mock()
    worker.screener = Mock()
    trail = [{"attempt": 1, "code": "ASC_QWEN_TIMEOUT", "retry_after_seconds": 0}]
    worker.screener.classify.side_effect = QwenFailure("ASC_QWEN_TIMEOUT", trail)
    lease = Lease("job", "frontier", 1, 1, "worker", {})
    assert not worker.execute(lease)
    worker.queue.fail.assert_called_once_with(
        lease, "ASC_QWEN_TIMEOUT", model_attempts=trail
    )
    repository.processes.mark_completed.assert_not_called()


@pytest.mark.parametrize(
    "code",
    [
        "ASC_QWEN_HOST_STOPPED",
        "ASC_QWEN_HOST_MEMORY_BUDGET_UNAVAILABLE",
        "ASC_QWEN_CONNECTION_REFUSED",
    ],
)
def test_unavailable_model_never_claims_ages_or_fails_incoming_jobs(
    monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    from advance_screening import worker as module

    repository = Mock()
    worker = Worker(repository, Path("unused"), "digest", loader=Mock())
    worker.queue = Mock()
    worker.screener = Mock(spec=qwen.QwenScreener)
    worker.screener.classifier = Mock(model_ref="synthetic-model")
    worker.screener.info = {}
    worker.screener.ready.side_effect = QwenFailure(code)
    monkeypatch.setattr(module, "presence", Mock())
    for _ in range(3):
        assert not worker.once()
    assert worker.blocker == code
    worker.queue.claim.assert_not_called()
    worker.queue.fail.assert_not_called()
    worker.queue.complete.assert_not_called()
    repository.processes.work.assert_not_called()
    repository.processes.mark_completed.assert_not_called()
