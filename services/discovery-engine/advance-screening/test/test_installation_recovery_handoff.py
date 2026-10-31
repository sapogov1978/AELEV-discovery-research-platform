"""Budget transfer confirmation never resets history or starts a replacement."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from test_installation_activation import fixture as activation_fixture
from test_installation_lifecycle import fixture as lifecycle_fixture

from advance_screening import installation_activation as activation
from advance_screening import installation_recovery_handoff as handoff

_REGISTERED = activation_fixture
_LIFECYCLE_REGISTERED = lifecycle_fixture


@pytest.fixture
def fixture(request: pytest.FixtureRequest) -> dict[str, Any]:
    return request.getfixturevalue("activation_fixture")


def run(
    fixture: dict[str, Any], receipt: dict[str, Any] | None = None
) -> dict[str, Any]:
    value = {
        "owner": "advance-screening",
        "schema_version": 1,
        "activation": fixture["document"],
        "action": "prepare" if receipt is None else "confirm",
    }
    if receipt is not None:
        value["receipt"] = receipt
    return handoff.run(value, fixture["docker"], "test-engine", fixture["root"])


def public_replace(
    fixture: dict[str, Any], *, count: int | None = None
) -> dict[str, Any]:
    """Only a fake public boundary changes native policy; owner code never does."""
    document = fixture["document"]
    context = fixture["root"] / "runtime-activation" / activation.digest(document)
    report = activation.public(context / "result.json")
    source = document["snapshot"]["handover"]["recovery"]
    targets: dict[str, Any] = {}
    for index, (role, released) in enumerate(sorted(report["roles"].items())):
        baseline = source["targets"][released["name"]]
        limit = max(0, 3 - baseline["attempts"])
        row = fixture["records"][released["container_id"]]
        if count is None or index < count:
            row["HostConfig"]["RestartPolicy"] = {
                "Name": "on-failure" if limit else "no",
                "MaximumRetryCount": limit,
            }
        created = activation.public(context / role / "replacement" / "created.json")
        targets[released["name"]] = {
            "expected": {
                "id": released["container_id"],
                "image": released["image"],
                "project": fixture["docker"].project,
                "service": "advance-screening-" + role,
                "config_hash": created["config_hash"],
            },
            "attempts": baseline["attempts"],
            "native_count": 0,
            "policy_limit": limit,
            "blocked": not bool(limit),
            "code": "REPLACED_BUDGET_PRESERVED" if limit else "CIRCUIT_OPEN",
            "target_digest": "f" * 64,
        }
    return {"schema_version": 1, "daemon_id": "test-engine", "targets": targets}


def test_prepare_confirm_repeat_preserve_every_attempt_and_predecessor(
    fixture: dict[str, Any],
) -> None:
    prepared = run(fixture)
    assert prepared["code"] == "ASC_INSTALL_RECOVERY_HANDOFF_PREPARED"
    assert prepared["request"]["action"] == "replace"
    assert len(prepared["request"]["targets"]) == 9
    assert {r["previous_native_count"] for r in prepared["request"]["targets"]} == {3}
    count = len(fixture["events"])
    receipt = public_replace(fixture)
    completed = run(fixture, receipt)
    assert completed["recovery_transferred"] is True
    assert completed["predecessors_retained"] is True
    assert (
        completed["installation_ready"] is False and completed["queue_resumed"] is False
    )
    assert len(fixture["events"]) == count == 27
    assert run(fixture) == prepared and run(fixture, receipt) == completed
    assert len(fixture["events"]) == count and fixture["migrator"].call_count == 1
    assert all(
        row["container_id"] in fixture["records"] for row in fixture["old"].values()
    )


def test_partial_public_replace_can_resume_without_reactivation(
    fixture: dict[str, Any],
) -> None:
    prepared = run(fixture)
    public_replace(fixture, count=1)
    count = len(fixture["events"])
    assert run(fixture) == prepared
    assert run(fixture, public_replace(fixture))["recovery_transferred"] is True
    assert len(fixture["events"]) == count


@pytest.mark.parametrize(
    "defect",
    ["attempts", "quota", "id", "image", "hash", "native", "pending", "blocked"],
)
def test_wrong_public_receipt_never_confirms_or_restarts(
    fixture: dict[str, Any], defect: str
) -> None:
    run(fixture)
    receipt = public_replace(fixture)
    row = next(iter(receipt["targets"].values()))
    if defect == "attempts":
        row["attempts"] = -1
    elif defect == "quota":
        row["policy_limit"] = 4
    elif defect in {"id", "image"}:
        row["expected"][defect] = "changed"
    elif defect == "hash":
        row["expected"]["config_hash"] = "a" * 64
    elif defect == "native":
        row["native_count"] = True
    elif defect == "pending":
        row["code"] = "REPLACEMENT_POLICY_PENDING"
    else:
        row["blocked"] = not row["blocked"]
    count = len(fixture["events"])
    with pytest.raises(ValueError, match="BUDGET_UNCONFIRMED"):
        run(fixture, receipt)
    assert len(fixture["events"]) == count


def test_receipt_cannot_hide_real_policy_or_process_drift(
    fixture: dict[str, Any],
) -> None:
    run(fixture)
    receipt = public_replace(fixture)
    name = next(iter(receipt["targets"]))
    record = fixture["records"][receipt["targets"][name]["expected"]["id"]]
    record["HostConfig"]["RestartPolicy"] = {"Name": "always", "MaximumRetryCount": 0}
    count = len(fixture["events"])
    with pytest.raises(ValueError, match="REPLACEMENT_CHANGED"):
        run(fixture, receipt)
    assert len(fixture["events"]) == count


def test_finished_new_role_is_not_started_to_make_confirmation_pass(
    fixture: dict[str, Any],
) -> None:
    run(fixture)
    receipt = public_replace(fixture)
    row = next(iter(receipt["targets"].values()))
    fixture["records"][row["expected"]["id"]]["State"].update(
        Running=False, Status="exited"
    )
    count = len(fixture["events"])
    with pytest.raises(ValueError, match="NOT_READY"):
        run(fixture, receipt)
    assert len(fixture["events"]) == count


def test_fresh_model_failure_preserves_budget_and_waits_without_reapplying_runtime(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run(fixture)
    receipt = public_replace(fixture)
    probe = activation.probe
    monkeypatch.setattr(
        activation,
        "probe",
        Mock(side_effect=ValueError("ASC_INSTALL_MODEL_HOST_NOT_READY")),
    )
    count = len(fixture["events"])
    with pytest.raises(ValueError, match="HOST_NOT_READY"):
        run(fixture, receipt)
    monkeypatch.setattr(activation, "probe", probe)
    assert run(fixture, receipt)["recovery_transferred"] is True
    assert len(fixture["events"]) == count and fixture["migrator"].call_count == 1


def test_confirm_requires_own_preparation_and_same_source(
    fixture: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="NOT_PREPARED"):
        run(fixture, {})
    assert not fixture["events"]
    run(fixture)
    receipt = public_replace(fixture)
    context = (
        fixture["root"] / "runtime-activation" / activation.digest(fixture["document"])
    )
    path: Path = context / "recovery-request.json"
    raw = path.read_bytes()
    path.write_bytes(raw + b" ")
    # JSON whitespace alone is accepted only as parsing, then frozen bytes are
    # still checked by the existing preserve gate before publishing a result.
    with pytest.raises(ValueError, match="RECEIPT_CHANGED"):
        run(fixture, receipt)


def test_native_count_already_accounted_by_public_operator_is_not_reset(
    fixture: dict[str, Any],
) -> None:
    run(fixture)
    receipt = public_replace(fixture)
    target = next(r for r in receipt["targets"].values() if r["policy_limit"] == 3)
    target.update(attempts=1, native_count=1, policy_limit=2)
    row = fixture["records"][target["expected"]["id"]]
    row["RestartCount"] = 1
    row["State"]["StartedAt"] = "2026-10-22T12:05:01Z"
    row["HostConfig"]["RestartPolicy"] = {"Name": "on-failure", "MaximumRetryCount": 2}
    assert run(fixture, receipt)["recovery_transferred"] is True


@pytest.mark.parametrize("accounted", [False, True])
def test_owner_restart_without_native_counter_requires_public_budget_evidence(
    fixture: dict[str, Any],
    accounted: bool,
) -> None:
    run(fixture)
    receipt = public_replace(fixture)
    target = next(r for r in receipt["targets"].values() if r["policy_limit"] == 3)
    fixture["records"][target["expected"]["id"]]["State"][
        "StartedAt"
    ] = "2026-10-22T12:05:01Z"
    if accounted:
        target.update(attempts=1, policy_limit=2)
        fixture["records"][target["expected"]["id"]]["HostConfig"]["RestartPolicy"] = {
            "Name": "on-failure",
            "MaximumRetryCount": 2,
        }
        assert run(fixture, receipt)["recovery_transferred"] is True
    else:
        with pytest.raises(ValueError, match="NOT_READY"):
            run(fixture, receipt)


@pytest.mark.parametrize("attempts", [0, 2, 3, 674])
def test_automatic_confirmation_preserves_mode_without_lifetime_ceiling(
    fixture: dict[str, Any], attempts: int
) -> None:
    run(fixture)
    context = (
        fixture["root"] / "runtime-activation" / activation.digest(fixture["document"])
    )
    report = activation.public(context / "result.json")
    source = copy.deepcopy(fixture["document"]["snapshot"]["handover"]["recovery"])
    receipt = public_replace(fixture)
    for name, baseline in source["targets"].items():
        baseline.update(automatic_recovery=True, attempts=attempts, policy_limit=0)
        receipt["targets"][name].update(
            automatic_recovery=True,
            attempts=attempts,
            policy_limit=0,
            blocked=False,
            code="AUTOMATIC_REPLACED",
        )
    pending = handoff.pending_budgets(source)
    assert all(row["policies"] == [handoff.disabled()] for row in pending.values())
    budgets = handoff.confirmed_budgets(
        receipt, source, report, context, fixture["docker"]
    )
    assert all(row["policies"] == [handoff.disabled()] for row in budgets.values())
    assert all(row["attempts"] == attempts for row in receipt["targets"].values())


@pytest.mark.parametrize(
    "defect", ["mode", "missing_mode", "type", "native", "hold", "pending", "history"]
)
def test_automatic_confirmation_refuses_drift_holds_and_unknown_results(
    fixture: dict[str, Any], defect: str
) -> None:
    run(fixture)
    context = (
        fixture["root"] / "runtime-activation" / activation.digest(fixture["document"])
    )
    report = activation.public(context / "result.json")
    source = copy.deepcopy(fixture["document"]["snapshot"]["handover"]["recovery"])
    receipt = public_replace(fixture)
    for name, baseline in source["targets"].items():
        baseline.update(automatic_recovery=True, attempts=674, policy_limit=0)
        receipt["targets"][name].update(
            automatic_recovery=True,
            attempts=674,
            policy_limit=0,
            blocked=False,
            code="AUTOMATIC_REPLACED",
        )
    row = next(iter(receipt["targets"].values()))
    if defect == "mode":
        row["automatic_recovery"] = False
    elif defect == "missing_mode":
        del row["automatic_recovery"]
    elif defect == "type":
        row["automatic_recovery"] = 1
    elif defect == "native":
        row["policy_limit"] = 1
    elif defect == "hold":
        row.update(blocked=True, code="OPERATOR_SUSPENDED")
    elif defect == "pending":
        row["code"] = "REPLACEMENT_POLICY_PENDING"
    else:
        row["attempts"] = 673
    with pytest.raises(ValueError, match="BUDGET_UNCONFIRMED"):
        handoff.confirmed_budgets(receipt, source, report, context, fixture["docker"])
