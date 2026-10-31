"""Stop intents, lost replies and cold journals never create another writer."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import pytest
from test_installation_state_quiescence import fixture as state_fixture

from advance_screening import installation_handover as handover
from advance_screening.installation_docker import Docker
from advance_screening.json_codec import encode


@pytest.mark.parametrize("mode", [False, True])
def test_public_mode_is_accepted_without_releasing_the_operator_hold(
    fixture: dict[str, Any], mode: bool
) -> None:
    document = fixture["document"]
    for target in document["recovery"]["targets"].values():
        target["automatic_recovery"] = mode
    _, receipt, _ = handover.validate(document, fixture["docker"], "test-engine")
    assert all(
        row["automatic_recovery"] is mode
        and row["blocked"] is True
        and row["code"] == "OPERATOR_SUSPENDED"
        for row in receipt["targets"].values()
    )


@pytest.mark.parametrize("invalid", [0, 1, "true", None])
def test_public_mode_requires_a_boolean(
    fixture: dict[str, Any], invalid: object
) -> None:
    document = fixture["document"]
    next(iter(document["recovery"]["targets"].values()))["automatic_recovery"] = invalid
    with pytest.raises(ValueError, match="RECOVERY_NOT_SUSPENDED"):
        handover.validate(document, fixture["docker"], "test-engine")


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    docker, inventory, records = state_fixture()
    for row in records.values():
        row["Config"]["Labels"]["com.docker.compose.config-hash"] = "b" * 64
        row["State"].update(Running=True, Status="running")
        row["HostConfig"]["RestartPolicy"] = dict(handover.DISABLED)
    targets = {
        row["name"].removeprefix("/"): {
            "expected": {
                "id": row["container_id"],
                "image": row["image_id"],
                "project": docker.project,
                "service": "advance-screening-" + row["role"],
                "config_hash": "b" * 64,
            },
            "attempts": 3,
            "native_count": row["restart_count"],
            "policy_limit": 3,
            "blocked": True,
            "code": "OPERATOR_SUSPENDED",
            "target_digest": "d" * 64,
        }
        for row in inventory["containers"]
    }
    document = {
        "owner": "advance-screening",
        "schema_version": 1,
        "inventory": inventory,
        "image_id": "sha256:" + "a" * 64,
        "recovery": {
            "schema_version": 1,
            "daemon_id": "test-engine",
            "targets": targets,
        },
    }
    root = tmp_path / "operator"
    commands: list[list[str]] = []
    fail: dict[str, Any] = {}

    def execute(arguments: Any, payload: bytes | None) -> bytes:
        assert payload is None
        args = list(arguments)
        assert args[:4] in (
            ["container", "stop", "--time", "60"],
            ["container", "update", "--restart", "no"],
        )
        assert len(args) == 5 and args[-1] in records
        row = records[args[-1]]
        role = row["Config"]["Labels"]["com.docker.compose.service"].removeprefix(
            "advance-screening-"
        )
        history = next(
            root.glob("existing-handover/*/" + role + "/installation-history.jsonl")
        )
        assert json.loads(history.read_text().splitlines()[-1])["result"] == "INTENT"
        commands.append(args)
        if args[1] == "update":
            if fail.pop("before_policy", False):
                raise ValueError("ASC_INSTALL_DOCKER_DEADLINE")
            row["HostConfig"]["RestartPolicy"] = dict(handover.DISABLED)
            if fail.pop("after_policy", False):
                raise ValueError("ASC_INSTALL_DOCKER_DEADLINE")
            return args[-1].encode()
        if fail.pop("before_dispatch", False):
            raise ValueError("ASC_INSTALL_DOCKER_DEADLINE")
        row["State"].update(
            Running=False,
            Status="exited",
            ExitCode=0,
            Error="",
            FinishedAt="2026-10-22T12:00:00Z",
        )
        if fail.pop("after_dispatch", False):
            raise ValueError("ASC_INSTALL_DOCKER_DEADLINE")
        return args[-1].encode()

    docker._execute = Mock(side_effect=execute)

    def stop(row: dict[str, Any]) -> None:
        Docker.stop_predecessor(cast(Docker, docker), row)

    docker.stop_predecessor.side_effect = stop

    def disable(row: dict[str, Any]) -> None:
        Docker.disable_predecessor(cast(Docker, docker), row)

    docker.disable_predecessor.side_effect = disable
    archive_calls: list[bool] = []

    def archive(*_: Any) -> dict[str, Any]:
        assert all(not row["State"]["Running"] for row in records.values())
        archive_calls.append(True)
        return {"code": "software-fixture-archive", "verified": True}

    monkeypatch.setattr(handover, "backup", archive)
    return dict(
        docker=docker,
        document=document,
        records=records,
        root=root,
        commands=commands,
        archive_calls=archive_calls,
        fail=fail,
    )


def run(fixture: dict[str, Any]) -> dict[str, Any]:
    return handover.run(
        fixture["document"], fixture["docker"], "test-engine", fixture["root"]
    )


def test_training_barrier_spans_every_stop_but_is_released_before_archive(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = [False]
    checks: list[int] = []
    original = fixture["docker"]._execute.side_effect
    archive = handover.backup

    @contextmanager
    def barrier() -> Generator[Any]:
        held[0] = True
        try:
            yield lambda: checks.append(len(fixture["commands"]))
        finally:
            held[0] = False

    def execute(*args: Any) -> bytes:
        assert held[0]
        return original(*args)

    def backup(*args: Any) -> dict[str, Any]:
        assert not held[0] and len(fixture["commands"]) == 9
        return archive(*args)

    fixture["docker"]._execute.side_effect = execute
    monkeypatch.setattr(handover, "backup", backup)
    handover.run(
        fixture["document"],
        fixture["docker"],
        "test-engine",
        fixture["root"],
        quiescence=barrier(),
    )
    assert len(checks) == 19 and checks[-1] == 9 and not held[0]


def test_busy_training_barrier_changes_no_native_policy_or_container(
    fixture: dict[str, Any],
) -> None:
    native_policies(fixture)

    @contextmanager
    def barrier() -> Generator[Any]:
        raise ValueError("ASC_INSTALL_TRAINING_QUIESCENCE_BUSY")
        yield  # pragma: no cover

    with pytest.raises(ValueError, match="QUIESCENCE_BUSY"):
        handover.run(
            fixture["document"],
            fixture["docker"],
            "test-engine",
            fixture["root"],
            quiescence=barrier(),
        )
    assert not fixture["commands"] and not fixture["archive_calls"]


def test_lost_training_barrier_preserves_partial_stop_for_same_intent_retry(
    fixture: dict[str, Any],
) -> None:
    @contextmanager
    def barrier() -> Generator[Any]:
        def check() -> None:
            if len(fixture["commands"]) >= 1:
                raise ValueError("ASC_INSTALL_TRAINING_QUIESCENCE_DATABASE_UNAVAILABLE")

        yield check

    with pytest.raises(ValueError, match="QUIESCENCE_DATABASE_UNAVAILABLE"):
        handover.run(
            fixture["document"],
            fixture["docker"],
            "test-engine",
            fixture["root"],
            quiescence=barrier(),
        )
    assert len(fixture["commands"]) == 1 and not fixture["archive_calls"]
    assert len(run(fixture)["stopped"]) == 9 and len(fixture["commands"]) == 9


def native_policies(fixture: dict[str, Any]) -> None:
    for row in fixture["document"]["inventory"]["containers"]:
        row["restart_policy"] = {"Name": "on-failure", "MaximumRetryCount": 2}
        fixture["records"][row["container_id"]]["HostConfig"]["RestartPolicy"] = dict(
            row["restart_policy"]
        )


def test_suspended_receipt_explicitly_disables_native_policy_before_any_stop(
    fixture: dict[str, Any],
) -> None:
    native_policies(fixture)
    assert len(run(fixture)["stopped"]) == 9
    assert [c[1] for c in fixture["commands"]] == ["update"] * 9 + ["stop"] * 9
    assert all(
        r["HostConfig"]["RestartPolicy"] == handover.DISABLED
        for r in fixture["records"].values()
    )


def test_lost_native_policy_reply_is_reconciled_without_another_update(
    fixture: dict[str, Any],
) -> None:
    native_policies(fixture)
    fixture["fail"]["after_policy"] = True
    with pytest.raises(ValueError, match="DOCKER_DEADLINE"):
        run(fixture)
    assert len(run(fixture)["stopped"]) == 9
    assert sum(c[1] == "update" for c in fixture["commands"]) == 9


def test_native_policy_has_three_attempts_without_new_stop_authority(
    fixture: dict[str, Any],
) -> None:
    native_policies(fixture)
    for _ in range(3):
        fixture["fail"]["before_policy"] = True
        with pytest.raises(ValueError, match="DOCKER_DEADLINE"):
            run(fixture)
    with pytest.raises(ValueError, match="POLICY_ATTEMPTS_EXHAUSTED"):
        run(fixture)
    assert [c[1] for c in fixture["commands"]] == ["update"] * 3


def test_policy_intent_does_not_adopt_an_external_manual_stop(
    fixture: dict[str, Any],
) -> None:
    native_policies(fixture)
    fixture["fail"]["after_policy"] = True
    with pytest.raises(ValueError, match="DOCKER_DEADLINE"):
        run(fixture)
    identifier = fixture["commands"][0][-1]
    fixture["records"][identifier]["State"].update(
        Running=False,
        Status="exited",
        ExitCode=0,
        Error="",
        FinishedAt="2026-10-22T12:00:00Z",
    )
    with pytest.raises(ValueError, match="UNOWNED_STOP_PRESERVED"):
        run(fixture)
    assert len(fixture["commands"]) == 1


def test_completed_legacy_stop_chain_is_not_rewritten_with_a_late_policy_phase(
    fixture: dict[str, Any],
) -> None:
    expected = run(fixture)
    for path in fixture["root"].glob(
        "existing-handover/*/*/installation-history.jsonl"
    ):
        records = [json.loads(line) for line in path.read_bytes().splitlines()]
        previous = "0" * 64
        raw: list[bytes] = []
        for index, row in enumerate(
            (r for r in records if r["phase"] != "configuration"), 1
        ):
            row.pop("digest")
            row.update(sequence=index, previous=previous)
            previous = hashlib.sha256(encode(row)).hexdigest()
            row["digest"] = previous
            raw.append(encode(row))
        path.write_bytes(b"\n".join(raw) + b"\n")
    before = {str(p): p.read_bytes() for p in fixture["root"].rglob("*") if p.is_file()}
    assert run(fixture) == expected
    assert (
        handover.completed(
            fixture["document"], fixture["docker"], "test-engine", fixture["root"]
        )
        == expected
    )
    assert before == {
        str(p): p.read_bytes() for p in fixture["root"].rglob("*") if p.is_file()
    }


def test_all_nine_exact_stops_precede_archive_and_repeat_does_not_stop_again(
    fixture: dict[str, Any],
) -> None:
    before = copy.deepcopy(fixture["document"])
    result = run(fixture)
    assert result["code"] == "ASC_INSTALL_HANDOVER_QUIESCED_NOT_DEPLOYED"
    assert not result["queue_resumed"] and not result["runtime_switched"]
    assert len(result["stopped"]) == len(handover.ORDER) == 9
    assert fixture["document"] == before
    ids = {
        row["container_id"]: row["role"] for row in before["inventory"]["containers"]
    }
    assert [ids[args[-1]] for args in fixture["commands"]] == list(handover.ORDER)
    assert run(fixture) == result
    assert len(fixture["commands"]) == 9 and len(fixture["archive_calls"]) == 2


def test_lost_stop_reply_reconciles_same_finished_instance(
    fixture: dict[str, Any],
) -> None:
    fixture["fail"]["after_dispatch"] = True
    with pytest.raises(ValueError, match="DOCKER_DEADLINE"):
        run(fixture)
    assert len(fixture["commands"]) == 1 and fixture["archive_calls"] == []
    assert len(run(fixture)["stopped"]) == 9
    assert len(fixture["commands"]) == 9


def test_completed_gate_is_read_only_and_never_finishes_a_partial_handover(
    fixture: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="HANDOVER_NOT_COMPLETE"):
        handover.completed(
            fixture["document"], fixture["docker"], "test-engine", fixture["root"]
        )
    assert not fixture["commands"]
    expected = run(fixture)
    root = fixture["root"]
    before = {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }
    assert (
        handover.completed(fixture["document"], fixture["docker"], "test-engine", root)
        == expected
    )
    assert before == {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }
    assert len(fixture["commands"]) == 9


def test_unconfirmed_live_stop_is_not_dispatched_twice(fixture: dict[str, Any]) -> None:
    fixture["fail"]["before_dispatch"] = True
    with pytest.raises(ValueError, match="DOCKER_DEADLINE"):
        run(fixture)
    with pytest.raises(ValueError, match="AMBIGUOUS_OPERATION"):
        run(fixture)
    assert len(fixture["commands"]) == 1 and fixture["archive_calls"] == []


@pytest.mark.parametrize(
    "defect", ["receipt", "count", "policy", "hash", "image", "stopped", "shared"]
)
def test_preflight_defect_stops_nothing(fixture: dict[str, Any], defect: str) -> None:
    row = fixture["records"][
        fixture["document"]["inventory"]["containers"][-1]["container_id"]
    ]
    proof = next(iter(fixture["document"]["recovery"]["targets"].values()))
    if defect == "receipt":
        proof["code"] = "CIRCUIT_OPEN"
    elif defect == "count":
        proof["native_count"] += 1
    elif defect == "policy":
        row["HostConfig"]["RestartPolicy"] = {
            "Name": "on-failure",
            "MaximumRetryCount": 3,
        }
    elif defect == "hash":
        row["Config"]["Labels"]["com.docker.compose.config-hash"] = "c" * 64
    elif defect == "image":
        row["Image"] = "sha256:" + "f" * 64
    elif defect == "stopped":
        row["State"].update(
            Running=False,
            Status="exited",
            ExitCode=0,
            Error="",
            FinishedAt="2026-10-22T12:00:00Z",
        )
    else:
        fixture["docker"].volume_consumers.return_value = ["unknown"]
        fixture["docker"].volume_consumers.side_effect = None
    with pytest.raises(ValueError):
        run(fixture)
    assert fixture["commands"] == fixture["archive_calls"] == []


def test_restarted_or_changed_completed_instance_is_not_adopted(
    fixture: dict[str, Any],
) -> None:
    run(fixture)
    row = next(iter(fixture["records"].values()))
    row["State"].update(Running=True, StartedAt="2026-10-22T13:00:00Z")
    with pytest.raises(ValueError, match="PREDECESSOR_CHANGED"):
        run(fixture)
    assert len(fixture["commands"]) == 9


def test_archive_retry_only_rechecks_stopped_sources(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = handover.backup
    calls = [0]

    def unavailable(*args: Any) -> dict[str, Any]:
        calls[0] += 1
        if calls[0] == 1:
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_UNCONFIRMED")
        return original(*args)

    monkeypatch.setattr(handover, "backup", unavailable)
    with pytest.raises(ValueError, match="ARCHIVE_UNCONFIRMED"):
        run(fixture)
    assert len(run(fixture)["stopped"]) == 9
    assert len(fixture["commands"]) == 9
