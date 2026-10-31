"""Private complete log capture; a partial file is never an acknowledgement."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from advance_screening import installation_container_logs as logs

IDENTIFIER = "a" * 64


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    payload = b"\x01\0\0\0\0\0\0\x05hello\x02\0\0\0\0\0\0\x05error"
    response = Mock(status=200, length=None)
    response.read.side_effect = [payload[:7], payload[7:], b""]
    client = Mock()
    client.getresponse.return_value = response
    factory = Mock(return_value=client)
    monkeypatch.setattr(logs, "Connection", factory)
    return dict(
        path=tmp_path / "docker-logs-1.bin",
        payload=payload,
        response=response,
        client=client,
        factory=factory,
    )


def capture(fixture: dict[str, Any]) -> dict[str, Any]:
    return logs.capture(IDENTIFIER, fixture["path"], deadline=time.monotonic() + 30)


def test_log_response_is_preserved_byte_for_byte_without_decoding(
    fixture: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    result = capture(fixture)
    assert fixture["path"].read_bytes() == fixture["payload"]
    assert result == {
        "container_id": IDENTIFIER,
        "format": "docker-logs-raw-stream",
        "file": "docker-logs-1.bin",
        "bytes": len(fixture["payload"]),
        "sha256": hashlib.sha256(fixture["payload"]).hexdigest(),
    }
    assert fixture["path"].stat().st_mode & 0o777 == 0o600
    assert fixture["client"].request.call_args.args == (
        "GET",
        "/v1.45/containers/"
        + IDENTIFIER
        + "/logs?stdout=1&stderr=1&timestamps=1&tail=all",
    )
    fixture["client"].close.assert_called_once_with()
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("mode", ["disconnect", "truncated", "capacity", "unavailable"])
def test_incomplete_response_keeps_partial_but_never_returns_proof(
    fixture: dict[str, Any],
    mode: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if mode == "disconnect":
        fixture["response"].read.side_effect = [b"prefix", OSError("not published")]
    elif mode == "truncated":
        fixture["response"].read.side_effect = [b"prefix", b""]
        fixture["response"].length = 4
    elif mode == "capacity":
        monkeypatch.setattr(logs, "MAX_BYTES", 1)
    else:
        fixture["response"].status = 403
    with pytest.raises(ValueError, match="ASC_INSTALL_CONTAINER_LOG_"):
        capture(fixture)
    if mode != "unavailable":
        assert fixture["path"].is_file()
    else:
        assert not fixture["path"].exists()
        fixture["response"].read.assert_not_called()
    fixture["client"].close.assert_called_once_with()


def test_existing_partial_is_never_overwritten(fixture: dict[str, Any]) -> None:
    fixture["path"].write_bytes(b"preserve partial")
    with pytest.raises(ValueError, match="UNCONFIRMED"):
        capture(fixture)
    assert fixture["path"].read_bytes() == b"preserve partial"


@pytest.mark.parametrize("invalid", ["identifier", "symlink", "filename", "deadline"])
def test_invalid_scope_does_not_contact_the_daemon(
    fixture: dict[str, Any],
    invalid: str,
) -> None:
    identifier, deadline = IDENTIFIER, time.monotonic() + 30
    path = fixture["path"]
    if invalid == "identifier":
        identifier = "../foreign"
    elif invalid == "symlink":
        path.symlink_to(path.with_name("foreign"))
    elif invalid == "filename":
        path = path.with_name("arbitrary-output")
    else:
        deadline = 0
    with pytest.raises(ValueError, match="SCOPE_INVALID"):
        logs.capture(identifier, path, deadline=deadline)
    fixture["factory"].assert_not_called()
