"""Removal intents preserve every old byte and never restart a replacement."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from test_installation_activation import fixture as activation_fixture
from test_installation_lifecycle import fixture as lifecycle_fixture
from test_installation_recovery_handoff import public_replace

from advance_screening import installation_activation as activation
from advance_screening import installation_recovery_handoff as recovery
from advance_screening import installation_retirement as retirement
from advance_screening.installation_docker import Docker
from advance_screening.installation_files import atomic
from advance_screening.installation_journal import Journal
from advance_screening.installation_state import ROLES as STATE_ROLES
from advance_screening.installation_state_archive import Snapshot, archive_proof
from advance_screening.json_codec import encode

_REGISTERED = activation_fixture
_LIFECYCLE_REGISTERED = lifecycle_fixture


@pytest.fixture
def fixture(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    data: dict[str, Any] = request.getfixturevalue("activation_fixture")
    actor = data["actor"]
    source = tmp_path / "archive-source"
    source.mkdir()
    (source / "journal").write_bytes(b"exact-old-journal")
    generation: dict[str, Any] = {}
    proofs: dict[str, Any] = {}
    snapshots: dict[str, Snapshot] = {}
    for role, (writer, _) in STATE_ROLES.items():
        old = actor.stopped[writer]
        generation[role] = {
            **actor.volumes[role],
            **{
                key: old[key]
                for key in (
                    "image_id",
                    "started_at",
                    "finished_at",
                    "restart_count",
                    "restart_policy",
                )
            },
        }
        journal = Journal(
            tmp_path / "archive" / role,
            installation_id=actor.docker.installation_id,
            role="control",
            project=actor.docker.project,
            daemon_id="test-engine",
            public_plan={
                "owner": "advance-screening",
                "schema_version": 1,
                "source_role": role,
                "source_generation": activation.digest(generation[role]),
            },
        )
        snapshots[role] = Snapshot(source, journal, deadline=time.monotonic() + 120)
        proofs[role] = snapshots[role].run()
    stopped = data["stopped_gate"].return_value
    stopped["state_archives"] = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": actor.docker.installation_id,
        "code": "ASC_INSTALL_STATE_BACKUPS_VERIFIED_NOT_DEPLOYED",
        "generation_sha256": activation.digest(generation),
        "volumes": proofs,
        "runtime_switched": False,
        "queue_resumed": False,
    }
    handover = data["document"]["snapshot"]["handover"]
    atomic(
        data["root"]
        / "existing-handover"
        / activation.digest(handover)
        / "result.json",
        encode(stopped),
    )
    cutover = data["snapshot"].return_value
    cutover["handover_sha256"] = activation.digest(stopped)
    atomic(
        data["root"]
        / "cutover-snapshots"
        / activation.digest(data["document"]["snapshot"])
        / "result.json",
        encode(cutover),
    )
    verify_calls: list[str] = []

    def verify_archive(**kwargs: Any) -> dict[str, Any]:
        role = kwargs["role"]
        verify_calls.append(role)
        assert kwargs["generation"] == activation.digest(generation[role])
        return snapshots[role].verified_archive(kwargs["proof"])

    data["docker"].verify_state_archive.side_effect = verify_archive
    log_calls: list[str] = []

    def logs(identifier: str, path: Path, *, deadline: float) -> dict[str, Any]:
        assert deadline > time.monotonic()
        log_calls.append(identifier)
        atomic(path, b"fixture-old-logs")
        return {
            "container_id": identifier,
            "format": "docker-logs-raw-stream",
            **archive_proof(path, deadline),
        }

    monkeypatch.setattr(retirement, "capture", logs)
    original = data["docker"]._execute.side_effect
    removes: list[str] = []
    post_remove = Mock()

    def execute(args: Any, payload: Any) -> bytes:
        if list(args[:2]) != ["container", "rm"]:
            return original(args, payload)
        assert len(args) == 3 and payload is None
        identifier = args[2]
        removes.append(identifier)
        role = data["records"][identifier]["Config"]["Labels"][
            "com.docker.compose.service"
        ].removeprefix("advance-screening-")
        path = data["actors"][0].journal(role, "retirement").path
        assert b'"result":"INTENT"' in path.read_bytes().splitlines()[-1]
        if data["fail"].pop("before_remove", False):
            raise ValueError("ASC_INSTALL_DOCKER_DEADLINE")
        data["records"].pop(identifier)
        post_remove()
        if data["fail"].pop("after_remove", False):
            raise ValueError("ASC_INSTALL_DOCKER_DEADLINE")
        return identifier.encode()

    data["docker"]._execute = Mock(side_effect=execute)

    def remove(row: dict[str, Any], gen: str) -> None:
        Docker.remove_predecessor(data["docker"], row, gen)

    data["docker"].remove_predecessor.side_effect = remove
    recovery.run(
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "action": "prepare",
            "activation": data["document"],
        },
        data["docker"],
        "test-engine",
        data["root"],
    )
    receipt = public_replace(data)
    return {
        **data,
        "receipt": receipt,
        "removes": removes,
        "log_calls": log_calls,
        "archive_snapshots": snapshots,
        "verify_calls": verify_calls,
        "post_remove": post_remove,
    }


def run(data: dict[str, Any], *, allowed: bool = True) -> dict[str, Any]:
    return retirement.run(
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "action": "retire-predecessors",
            "activation": data["document"],
            "receipt": data["receipt"],
            "allow_remove_stopped_predecessors": allowed,
        },
        data["docker"],
        "test-engine",
        data["root"],
    )


def test_all_nine_removals_follow_preservation_and_repeat_is_read_only(
    fixture: dict[str, Any],
) -> None:
    result = run(fixture)
    assert (
        result["predecessors_removed"]
        and not result["installation_ready"]
        and not result["queue_resumed"]
    )
    assert len(fixture["removes"]) == len(fixture["log_calls"]) == 9
    assert set(fixture["removes"]) == {
        row["container_id"] for row in fixture["old"].values()
    }
    assert run(fixture) == result and len(fixture["removes"]) == 9
    report = recovery.run(
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "action": "confirm",
            "activation": fixture["document"],
            "receipt": fixture["receipt"],
        },
        fixture["docker"],
        "test-engine",
        fixture["root"],
    )
    assert report["predecessors_retained"] is False
    assert len(fixture["events"]) == 27


def test_permission_is_explicit_before_any_retirement_action(
    fixture: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="NOT_AUTHORIZED"):
        run(fixture, allowed=False)
    assert not fixture["removes"] and not fixture["log_calls"]


@pytest.mark.parametrize("when", ["before_remove", "after_remove"])
def test_lost_remove_response_reconciles_exact_absence_and_never_restarts(
    fixture: dict[str, Any], when: str
) -> None:
    fixture["fail"][when] = True
    with pytest.raises(ValueError, match="DOCKER_DEADLINE"):
        run(fixture)
    assert run(fixture)["predecessors_removed"]
    assert len(fixture["removes"]) == (10 if when == "before_remove" else 9)
    assert len(fixture["events"]) == 27


def test_unrecorded_missing_source_is_not_adopted(fixture: dict[str, Any]) -> None:
    fixture["records"].pop(next(iter(fixture["old"].values()))["container_id"])
    with pytest.raises(ValueError, match="PREDECESSOR_MISSING"):
        run(fixture)
    assert not fixture["removes"]


def test_bad_old_archive_deletes_nothing(fixture: dict[str, Any]) -> None:
    old = fixture["archive_snapshots"]["telemetry-data"]
    path = old.journal.root / "snapshot-1.tar"
    with path.open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(ValueError, match="ARCHIVE_CONTENT_MISMATCH"):
        run(fixture)
    assert not fixture["removes"] and not fixture["log_calls"]


def test_missing_rollback_image_blocks_before_logs_or_removal(
    fixture: dict[str, Any],
) -> None:
    original = fixture["docker"].inspect.side_effect
    old_image = next(iter(fixture["old"].values()))["image_id"]

    def inspect(kind: str, name: str) -> dict[str, Any] | None:
        return None if kind == "image" and name == old_image else original(kind, name)

    fixture["docker"].inspect.side_effect = inspect
    with pytest.raises(ValueError, match="ROLLBACK_IMAGE_MISSING"):
        run(fixture)
    assert not fixture["removes"] and not fixture["log_calls"]


def test_late_changed_old_role_prevents_the_first_removal(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    original = retirement.capture

    def capture(identifier: str, path: Path, *, deadline: float) -> dict[str, Any]:
        value = original(identifier, path, deadline=deadline)
        if len(fixture["log_calls"]) == 9:
            fixture["records"][identifier]["HostConfig"]["ReadonlyRootfs"] = False
        return value

    monkeypatch.setattr(retirement, "capture", capture)
    with pytest.raises(ValueError, match="RUNTIME_UNSAFE"):
        run(fixture)
    assert not fixture["removes"]


def test_three_failed_exact_removal_attempts_exhaust_without_new_quota(
    fixture: dict[str, Any],
) -> None:
    for _ in range(3):
        fixture["fail"]["before_remove"] = True
        with pytest.raises(ValueError, match="DOCKER_DEADLINE"):
            run(fixture)
    with pytest.raises(ValueError, match="ATTEMPTS_EXHAUSTED"):
        run(fixture)
    assert len(fixture["removes"]) == 3 and len(fixture["log_calls"]) == 9
    assert all(
        old["container_id"] in fixture["records"] for old in fixture["old"].values()
    )


def test_logs_drift_after_one_removal_prevents_the_rest(
    fixture: dict[str, Any],
) -> None:
    def corrupt() -> None:
        if fixture["post_remove"].call_count == 1:
            path = fixture["actors"][0].root / "api/retirement/docker-logs-1.bin"
            path.write_bytes(b"changed")

    fixture["post_remove"].side_effect = corrupt
    with pytest.raises(ValueError, match="RETIREMENT_LOG_CHANGED"):
        run(fixture)
    assert len(fixture["removes"]) == 1


def test_preserved_logs_without_our_remove_intent_do_not_authorize_absence(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = retirement.remove_one
    monkeypatch.setattr(
        retirement,
        "remove_one",
        Mock(side_effect=ValueError("ASC_INSTALL_FIXTURE_STOP")),
    )
    with pytest.raises(ValueError, match="FIXTURE_STOP"):
        run(fixture)
    assert len(fixture["log_calls"]) == 9 and not fixture["removes"]
    monkeypatch.setattr(retirement, "remove_one", original)
    fixture["records"].pop(fixture["old"]["api"]["container_id"])
    with pytest.raises(ValueError, match="ABSENCE_NOT_OWNED"):
        run(fixture)
