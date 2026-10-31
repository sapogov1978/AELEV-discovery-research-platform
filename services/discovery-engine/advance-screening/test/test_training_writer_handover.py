"""Partial training-writer stops reuse the exact full handover intent chain."""

from __future__ import annotations

import copy
from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any

import pytest
from test_installation_handover import fixture as handover_fixture
from test_installation_handover import native_policies

from advance_screening import installation_handover as handover

fixture = handover_fixture


def stop(fixture: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    return handover.stop_training_writers(
        fixture["document"],
        fixture["docker"],
        "test-engine",
        fixture["root"],
        quiescence=kwargs.get("barrier", nullcontext(lambda: None)),
    )


def verify(fixture: dict[str, Any]) -> dict[str, Any]:
    return handover.training_writers_completed(
        fixture["document"], fixture["docker"], "test-engine", fixture["root"]
    )


def roles(fixture: dict[str, Any]) -> list[str]:
    return [
        fixture["records"][cmd[-1]]["Config"]["Labels"]["com.docker.compose.service"]
        for cmd in fixture["commands"]
    ]


def files(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_partial_stop_leaves_seven_roles_and_archives_untouched(
    fixture: dict[str, Any],
) -> None:
    report = stop(fixture)
    assert set(report["stopped"]) == {"api", "trainer"}
    assert report["code"] == "ASC_INSTALL_TRAINING_WRITERS_STOPPED_NOT_DEPLOYED"
    assert report["runtime_switched"] is False and report["queue_resumed"] is False
    assert roles(fixture) == ["advance-screening-api", "advance-screening-trainer"]
    assert sum(row["State"]["Running"] for row in fixture["records"].values()) == 7
    assert not fixture["archive_calls"]
    before = files(fixture["root"])
    assert verify(fixture) == report
    assert files(fixture["root"]) == before
    assert stop(fixture) == report
    assert files(fixture["root"]) == before
    assert len(fixture["commands"]) == 2
    with pytest.raises(ValueError, match="NOT_COMPLETE"):
        handover.completed(
            fixture["document"], fixture["docker"], "test-engine", fixture["root"]
        )


def test_full_handover_continues_the_same_two_stop_chains(
    fixture: dict[str, Any],
) -> None:
    partial = stop(fixture)
    histories = {
        str(p): p.read_bytes()
        for p in fixture["root"].glob(
            "existing-handover/*/api/installation-history.jsonl"
        )
    }
    full = handover.run(
        fixture["document"], fixture["docker"], "test-engine", fixture["root"]
    )
    assert len(fixture["commands"]) == 9
    assert roles(fixture).count("advance-screening-api") == 1
    assert roles(fixture).count("advance-screening-trainer") == 1
    assert len(full["stopped"]) == 9
    assert all(full["stopped"][r] == sha for r, sha in partial["stopped"].items())
    assert all(Path(p).read_bytes() == raw for p, raw in histories.items())
    assert len(fixture["archive_calls"]) == 1
    assert verify(fixture) == partial


def test_sql_barrier_is_held_for_every_partial_mutation(
    fixture: dict[str, Any],
) -> None:
    native_policies(fixture)
    held = [False]
    execute = fixture["docker"]._execute.side_effect

    def guarded(*args: Any) -> bytes:
        assert held[0]
        return execute(*args)

    fixture["docker"]._execute.side_effect = guarded

    @contextmanager
    def barrier() -> Generator[Any]:
        held[0] = True
        try:
            yield lambda: None
        finally:
            held[0] = False

    stop(fixture, barrier=barrier())
    assert len(fixture["commands"]) == 4
    assert roles(fixture) == ["advance-screening-api", "advance-screening-trainer"] * 2
    for row in fixture["document"]["inventory"]["containers"]:
        actual = fixture["records"][row["container_id"]]["HostConfig"]["RestartPolicy"]
        assert actual == (
            handover.DISABLED
            if row["role"] in handover.TRAINING_WRITERS
            else row["restart_policy"]
        )


def test_busy_barrier_has_no_stop_or_policy_effect(fixture: dict[str, Any]) -> None:
    native_policies(fixture)

    @contextmanager
    def barrier() -> Generator[Any]:
        raise ValueError("ASC_INSTALL_TRAINING_QUIESCENCE_BUSY")
        yield  # pragma: no cover

    with pytest.raises(ValueError, match="QUIESCENCE_BUSY"):
        stop(fixture, barrier=barrier())
    assert not fixture["commands"]


def test_lost_guard_after_first_stop_preserves_intent_and_resumes(
    fixture: dict[str, Any],
) -> None:
    @contextmanager
    def barrier() -> Generator[Any]:
        def check() -> None:
            if fixture["commands"]:
                raise ValueError("ASC_INSTALL_TRAINING_QUIESCENCE_DATABASE_UNAVAILABLE")

        yield check

    with pytest.raises(ValueError, match="DATABASE_UNAVAILABLE"):
        stop(fixture, barrier=barrier())
    assert len(fixture["commands"]) == 1
    with pytest.raises(FileNotFoundError):
        verify(fixture)
    assert len(stop(fixture)["stopped"]) == 2
    assert len(fixture["commands"]) == 2


def test_guard_exit_failure_does_not_publish_proof(fixture: dict[str, Any]) -> None:
    @contextmanager
    def barrier() -> Generator[Any]:
        yield lambda: None
        raise ValueError("ASC_INSTALL_TRAINING_QUIESCENCE_DATABASE_UNAVAILABLE")

    with pytest.raises(ValueError, match="DATABASE_UNAVAILABLE"):
        stop(fixture, barrier=barrier())
    assert len(fixture["commands"]) == 2
    with pytest.raises(FileNotFoundError):
        verify(fixture)
    stop(fixture)
    assert len(fixture["commands"]) == 2


def test_lost_stop_reply_never_stops_api_twice(fixture: dict[str, Any]) -> None:
    fixture["fail"]["after_dispatch"] = True
    with pytest.raises(ValueError, match="DOCKER_DEADLINE"):
        stop(fixture)
    stop(fixture)
    assert len(fixture["commands"]) == 2


def test_ambiguous_stop_is_not_redispatched(fixture: dict[str, Any]) -> None:
    fixture["fail"]["before_dispatch"] = True
    with pytest.raises(ValueError, match="DOCKER_DEADLINE"):
        stop(fixture)
    with pytest.raises(ValueError, match="AMBIGUOUS_OPERATION_REQUIRES_REVIEW"):
        stop(fixture)
    assert len(fixture["commands"]) == 1


@pytest.mark.parametrize("role", ["api", "trainer", "ui"])
def test_any_unowned_stop_prevents_partial_mutation(
    fixture: dict[str, Any], role: str
) -> None:
    row = next(
        row
        for row in fixture["document"]["inventory"]["containers"]
        if row["role"] == role
    )
    fixture["records"][row["container_id"]]["State"].update(
        Running=False,
        Status="exited",
        ExitCode=0,
        Error="",
        FinishedAt="2026-10-22T12:00:00Z",
    )
    with pytest.raises(ValueError, match="UNOWNED_STOP"):
        stop(fixture)
    assert not fixture["commands"]


@pytest.mark.parametrize("role", ["api", "trainer"])
def test_restarted_writer_invalidates_completed_proof(
    fixture: dict[str, Any], role: str
) -> None:
    stop(fixture)
    row = next(
        row
        for row in fixture["document"]["inventory"]["containers"]
        if row["role"] == role
    )
    fixture["records"][row["container_id"]]["State"].update(
        Running=True, Status="running"
    )
    with pytest.raises(ValueError, match="RESTARTED"):
        verify(fixture)
    assert len(fixture["commands"]) == 2


def test_changed_ninth_scope_blocks_both_writer_stops(fixture: dict[str, Any]) -> None:
    before = copy.deepcopy(fixture["document"])
    last = fixture["document"]["inventory"]["containers"][-1]
    name = last["name"].removeprefix("/")
    fixture["document"]["recovery"]["targets"][name]["expected"]["config_hash"] = (
        "e" * 64
    )
    with pytest.raises(ValueError, match="PREDECESSOR_CHANGED"):
        stop(fixture)
    assert not fixture["commands"]
    fixture["document"] = before


def test_modified_partial_receipt_is_not_repaired(fixture: dict[str, Any]) -> None:
    stop(fixture)
    receipt = next(fixture["root"].glob("existing-handover/*/training-writers.json"))
    receipt.write_bytes(b'{"owner":"other"}')
    before = receipt.read_bytes()
    with pytest.raises(ValueError, match="RECEIPT_CHANGED"):
        verify(fixture)
    assert receipt.read_bytes() == before
