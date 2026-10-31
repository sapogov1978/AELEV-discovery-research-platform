"""Install/repeat/crash and lost-authority barriers, without working resources."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from advance_screening.installation_journal import Journal, load

INSTALLATION = "75c2e784-dccd-47af-aeb7-cf5f8c627f65"


def journal(root: Path, **changes: Any) -> Journal:
    values: dict[str, Any] = {
        "installation_id": INSTALLATION,
        "role": "control",
        "project": "installation-test",
        "daemon_id": "test-daemon-id",
        "public_plan": {"owner": "advance-screening", "schema_version": 1},
        **changes,
    }
    return Journal(root, **values)


def test_read_only_journal_cannot_take_a_write_lease(tmp_path: Path) -> None:
    original = journal(tmp_path / "state")
    with original.exclusive():
        original.append("verify", "COMPLETE", "ASC_INSTALL_PHASE_VERIFIED")
    previous = original.path.read_bytes()
    reader = journal(original.root, read_only=True)
    assert reader.replay() == original.replay()
    with pytest.raises(ValueError, match="JOURNAL_READ_ONLY"), reader.exclusive():
        pytest.fail("read-only journal unexpectedly opened for mutation")
    assert original.path.read_bytes() == previous


def test_repeat_reads_actual_result_and_keeps_operation(tmp_path: Path) -> None:
    selected = journal(tmp_path / "state")
    ready = False
    operations: list[str] = []

    def apply(operation: str) -> None:
        nonlocal ready
        # Intention must be durable before touching the outside resource.
        record = json.loads(selected.path.read_bytes().splitlines()[-1])
        assert record["result"] == "INTENT"
        assert record["operation_id"] == operation
        operations.append(operation)
        ready = True

    with selected.exclusive():
        selected.perform(
            "database", apply=apply, verify=lambda: ready, repeat_safe=True
        )
    first = selected.path.read_bytes()
    restarted = journal(selected.root)
    with restarted.exclusive():
        restarted.perform(
            "database", apply=apply, verify=lambda: ready, repeat_safe=True
        )
    assert restarted.path.read_bytes() == first
    assert len(operations) == 1


def test_lost_ack_reconciles_without_second_external_action(tmp_path: Path) -> None:
    selected = journal(tmp_path / "state")
    ready = False

    def uncertain(_: str) -> None:
        nonlocal ready
        ready = True
        raise TimeoutError("a private provider response must never be recorded")

    with selected.exclusive(), pytest.raises(ValueError, match="UNCONFIRMED"):
        selected.perform(
            "identities", apply=uncertain, verify=lambda: ready, repeat_safe=False
        )
    selected = journal(selected.root)
    with selected.exclusive():
        selected.perform(
            "identities",
            apply=lambda _: pytest.fail("must only reconcile"),
            verify=lambda: ready,
            repeat_safe=False,
        )
    assert "private provider response" not in selected.path.read_text()
    assert selected.records[-1]["result"] == "COMPLETE"


def test_ambiguous_grant_is_not_retried(tmp_path: Path) -> None:
    selected = journal(tmp_path / "state")
    with selected.exclusive():
        selected.append("identities", "INTENT", "ASC_INSTALL_OPERATION_STARTED")
    with selected.exclusive(), pytest.raises(ValueError, match="REQUIRES_REVIEW"):
        selected.perform(
            "identities",
            apply=lambda _: pytest.fail("must not restore authorization"),
            verify=lambda: False,
            repeat_safe=False,
        )


def test_repeat_safe_step_keeps_exact_operation_id(tmp_path: Path) -> None:
    selected = journal(tmp_path / "state")
    with selected.exclusive():
        selected.append("topics", "INTENT", "ASC_INSTALL_OPERATION_STARTED")
        operation = selected.records[-1]["operation_id"]
    ready = False

    def apply(current: str) -> None:
        nonlocal ready
        assert current == operation
        ready = True

    with selected.exclusive():
        selected.perform("topics", apply=apply, verify=lambda: ready, repeat_safe=True)


def test_lost_completed_resource_stays_blocked(tmp_path: Path) -> None:
    selected = journal(tmp_path / "state")
    with selected.exclusive():
        selected.perform(
            "identities", apply=lambda _: None, verify=lambda: True, repeat_safe=False
        )
    with selected.exclusive(), pytest.raises(ValueError, match="RESOURCE_CHANGED"):
        selected.perform(
            "identities",
            apply=lambda _: pytest.fail("must not restore revoked identity"),
            verify=lambda: False,
            repeat_safe=True,
        )
    with selected.exclusive(), pytest.raises(ValueError, match="RESOURCE_CHANGED"):
        selected.perform(
            "identities", apply=lambda _: None, verify=lambda: True, repeat_safe=True
        )


@pytest.mark.parametrize(
    "change",
    [
        {"daemon_id": "another"},
        {"role": "compute"},
        {
            "public_plan": {
                "owner": "advance-screening",
                "schema_version": 1,
                "revision": 2,
            }
        },
    ],
)
def test_changed_scope_does_not_adopt_state(
    tmp_path: Path, change: dict[str, Any]
) -> None:
    selected = journal(tmp_path / "state")
    with selected.exclusive():
        pass
    before = (selected.root / "deployment-binding.json").read_bytes()
    with (
        pytest.raises(ValueError, match="MISMATCH|PRESERVED"),
        journal(selected.root, **change).exclusive(),
    ):
        pytest.fail("foreign deployment must be rejected")
    assert (selected.root / "deployment-binding.json").read_bytes() == before


def test_torn_history_is_preserved(tmp_path: Path) -> None:
    selected = journal(tmp_path / "state")
    with selected.exclusive():
        selected.append("database", "INTENT", "ASC_INSTALL_OPERATION_STARTED")
    original = selected.path.read_bytes()
    selected.path.write_bytes(original[:-1])
    with pytest.raises(ValueError, match="HISTORY_INVALID"), selected.exclusive():
        pass
    assert selected.path.read_bytes() == original[:-1]


def test_tampered_chain_is_rejected(tmp_path: Path) -> None:
    selected = journal(tmp_path / "state")
    with selected.exclusive():
        selected.append("database", "INTENT", "ASC_INSTALL_OPERATION_STARTED")
    selected.path.write_bytes(
        selected.path.read_bytes().replace(b'"INTENT"', b'"COMPLETE"')
    )
    with pytest.raises(ValueError, match="HISTORY_INVALID"), selected.exclusive():
        pass


def test_parallel_installer_is_rejected(tmp_path: Path) -> None:
    selected = journal(tmp_path / "state")
    with (
        selected.exclusive(),
        pytest.raises(ValueError, match="ALREADY_RUNNING"),
        journal(selected.root).exclusive(),
    ):
        pass


def test_json_reader_refuses_symlink_and_excess_size(tmp_path: Path) -> None:
    regular = tmp_path / "input.json"
    regular.write_text("{}")
    alias = tmp_path / "alias.json"
    alias.symlink_to(regular)
    with pytest.raises(OSError):
        load(alias)
    with pytest.raises(ValueError, match="DOCUMENT_INVALID"):
        load(regular, 1)
