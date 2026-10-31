"""Waiting observes one real transfer journal and simulated native readiness."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
import test_model_transfer as previous

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_model_wait as waiting  # noqa: E402

installation = previous.installation
connection_fixture = previous.connection_fixture
transfer_fixture = previous.fixture


class Clock:
    def __init__(self) -> None:
        self.elapsed = 0.0
        self.sleeps: list[float] = []
        self.update: Callable[[], None] | None = None

    def pause(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.elapsed += seconds
        if self.update is not None:
            self.update()


@pytest.fixture
def fixture(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    data: dict[str, Any] = request.getfixturevalue("transfer_fixture")
    previous.run(data)
    status = {
        "owner": "advance-screening",
        "state": "READY",
        "backend": "metal",
        "supervisor_pid": 1235,
        "updated_at": datetime.now(UTC).isoformat(),
        "model_digest": data["candidate"]["model_digest"],
        "engine_digest": data["candidate"]["binary_digest"],
        "adapter_digest": None,
    }
    artifacts.save(data["root"] / "status.json", status)
    clock = Clock()
    monkeypatch.setattr(
        waiting,
        "time",
        SimpleNamespace(monotonic=lambda: clock.elapsed, sleep=clock.pause),
    )
    monkeypatch.setattr(waiting, "WAIT_SECONDS", 5)
    monkeypatch.setattr(waiting, "POLL_SECONDS", 1)
    ready = Mock(return_value=True)
    report = Mock()
    monkeypatch.setattr(waiting.runtime, "ready", ready)
    monkeypatch.setattr(waiting, "report", report)
    return {**data, "status": status, "clock": clock, "ready": ready, "report": report}


def save(data: dict[str, Any], **changes: Any) -> None:
    artifacts.save(data["root"] / "status.json", {**data["status"], **changes})


def test_ready_requires_live_exact_registration_fresh_report_and_engine(
    fixture: dict[str, Any],
) -> None:
    root = fixture["root"]
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    waiting.until_ready(root)
    fixture["ready"].assert_called_once_with(fixture["candidate"])
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
    assert fixture["events"] == ["disable", "bootout", "apply", "start"]
    assert not fixture["clock"].sleeps


@pytest.mark.parametrize(
    "state", ["BLOCKED_MEMORY", "STARTING", "WAITING_NATIVE_BRIDGE"]
)
def test_recoverable_wait_continues_without_another_model_action(
    fixture: dict[str, Any], state: str
) -> None:
    save(fixture, state=state)
    fixture["clock"].update = lambda: save(fixture)
    waiting.until_ready(fixture["root"])
    assert fixture["clock"].sleeps == [1]
    fixture["report"].assert_called_once_with(state, 0)
    assert fixture["events"] == ["disable", "bootout", "apply", "start"]


@pytest.mark.parametrize("case", ["old-pid", "stale", "missing"])
def test_old_or_missing_status_cannot_skip_wait(
    fixture: dict[str, Any], case: str
) -> None:
    if case == "old-pid":
        save(fixture, supervisor_pid=1234)
    elif case == "stale":
        save(fixture, updated_at="2000-01-01T00:00:00+00:00")
    else:
        (fixture["root"] / "status.json").unlink()

    def update() -> None:
        fixture["ready"].assert_not_called()
        save(fixture)

    fixture["clock"].update = update
    waiting.until_ready(fixture["root"])
    assert fixture["clock"].sleeps == [1]


def test_http_unready_does_not_become_ready_from_status_alone(
    fixture: dict[str, Any],
) -> None:
    fixture["ready"].side_effect = [False, True]
    waiting.until_ready(fixture["root"])
    assert fixture["clock"].sleeps == [1]
    assert fixture["ready"].call_count == 2


@pytest.mark.parametrize("state", ["FAILED", "STOPPED"])
def test_terminal_host_state_never_restarts_or_waits(
    fixture: dict[str, Any], state: str
) -> None:
    save(fixture, state=state)
    with pytest.raises(ValueError, match="MODEL_HOST_" + state):
        waiting.until_ready(fixture["root"])
    assert not fixture["clock"].sleeps
    fixture["ready"].assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("owner", "foreign"),
        ("backend", "cpu"),
        ("model_digest", "changed"),
        ("engine_digest", "changed"),
        ("adapter_digest", "changed"),
    ],
)
def test_identity_drift_fails_before_http(
    fixture: dict[str, Any], field: str, value: str
) -> None:
    save(fixture, **{field: value})
    with pytest.raises(ValueError, match="MODEL_HOST_IDENTITY_CHANGED"):
        waiting.until_ready(fixture["root"])
    fixture["ready"].assert_not_called()


def test_timeout_preserves_configuration_and_journals(fixture: dict[str, Any]) -> None:
    save(fixture, state="BLOCKED_MEMORY")
    root = fixture["root"]
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(ValueError, match="MODEL_WAIT_EXPIRED"):
        waiting.until_ready(root)
    assert fixture["clock"].elapsed == 5
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
    assert fixture["events"] == ["disable", "bootout", "apply", "start"]


def test_configuration_change_during_wait_is_not_restored(
    fixture: dict[str, Any],
) -> None:
    save(fixture, state="BLOCKED_MEMORY")
    changed = {**fixture["candidate"], "port": 19999}
    fixture["clock"].update = lambda: artifacts.save(
        fixture["root"] / "config.json", changed
    )
    with pytest.raises(ValueError, match="MODEL_WAIT_CONFIGURATION_CHANGED"):
        waiting.until_ready(fixture["root"])
    assert json.loads((fixture["root"] / "config.json").read_bytes()) == changed


def test_interruption_never_reissues_stop_or_start(fixture: dict[str, Any]) -> None:
    save(fixture, state="BLOCKED_MEMORY")

    def interrupt() -> None:
        raise KeyboardInterrupt

    fixture["clock"].update = interrupt
    with pytest.raises(KeyboardInterrupt):
        waiting.until_ready(fixture["root"])
    assert fixture["events"] == ["disable", "bootout", "apply", "start"]


def test_lost_registration_is_not_inferred_from_a_status_file(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        waiting.observation,
        "registered",
        Mock(side_effect=ValueError("ASC_INSTALL_MODEL_BOOTSTRAP_EVIDENCE_INVALID")),
    )
    with pytest.raises(ValueError, match="BOOTSTRAP_EVIDENCE_INVALID"):
        waiting.until_ready(fixture["root"])
    fixture["ready"].assert_not_called()


def test_wait_requires_a_started_transfer(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(waiting.transfer, "started", Mock(return_value=False))
    with pytest.raises(ValueError, match="MODEL_WAIT_NOT_STARTED"):
        waiting.until_ready(fixture["root"])
    fixture["ready"].assert_not_called()


def test_progress_is_public_and_cannot_imply_admission(
    capsys: pytest.CaptureFixture[str],
) -> None:
    waiting.report("BLOCKED_MEMORY", 61.5)
    captured = capsys.readouterr()
    assert not captured.out
    assert json.loads(captured.err) == {
        "owner": "advance-screening",
        "code": "ASC_INSTALL_MODEL_WAITING",
        "state": "BLOCKED_MEMORY",
        "waited_seconds": 61,
        "installation_ready": False,
        "queue_resumed": False,
    }


@pytest.mark.parametrize(
    "change",
    [{"state": "untrusted-private-marker"}, {"state": []}, {"updated_at": False}],
)
def test_malformed_report_is_not_printed_or_used(
    fixture: dict[str, Any], change: dict[str, Any]
) -> None:
    save(fixture, **change)
    with pytest.raises(ValueError, match="MODEL_HOST_REPORT_INVALID"):
        waiting.until_ready(fixture["root"])
    fixture["ready"].assert_not_called()
    fixture["report"].assert_not_called()


def test_config_drift_during_http_probe_cannot_release_gate(
    fixture: dict[str, Any],
) -> None:
    def changed(_config: dict[str, Any]) -> bool:
        artifacts.save(
            fixture["root"] / "config.json", {**fixture["candidate"], "port": 19999}
        )
        return True

    fixture["ready"].side_effect = changed
    with pytest.raises(ValueError, match="MODEL_WAIT_CONFIGURATION_CHANGED"):
        waiting.until_ready(fixture["root"])


def test_progress_is_bounded_to_state_changes_and_one_minute(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    save(fixture, state="BLOCKED_MEMORY")
    monkeypatch.setattr(waiting, "WAIT_SECONDS", 125)
    monkeypatch.setattr(waiting, "POLL_SECONDS", 30)
    with pytest.raises(ValueError, match="MODEL_WAIT_EXPIRED"):
        waiting.until_ready(fixture["root"])
    assert [call.args for call in fixture["report"].call_args_list] == [
        ("BLOCKED_MEMORY", 0),
        ("BLOCKED_MEMORY", 60),
        ("BLOCKED_MEMORY", 120),
    ]
