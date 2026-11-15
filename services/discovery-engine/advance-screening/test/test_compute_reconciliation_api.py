"""Authenticated operator routes use owner versions and backend-issued command IDs."""

from __future__ import annotations

from unittest.mock import Mock

from fastapi.testclient import TestClient
from sqlalchemy import text
from test_compute_reconciliation import command, held

from advance_screening.api import create_app
from advance_screening.auth import OperatorIdentity
from advance_screening.repository import Repository


def browser(repository: Repository, *, operator: bool = True) -> TestClient:
    auth = Mock()
    auth.authenticate.return_value = OperatorIdentity(
        "verified-owner-subject",
        frozenset({"discovery.web.operator"} if operator else {"foreign.operator"}),
    )
    return TestClient(
        create_app(
            repository,
            auth,
            issuer="https://identity.invalid",
            client_id="advance-screening-swagger",
        )
    )


def test_compute_journal_requires_operator_authority(repository: Repository) -> None:
    _queue, lease, _submission, _service, detail = held(repository)
    route = f"/jobs/{lease.job_id}/compute-submissions/{detail['submission_id']}"
    client = browser(repository)
    for path in [
        "/compute-submissions",
        route,
        f"/jobs/{lease.job_id}/compute-submissions",
    ]:
        assert client.get(path).status_code == 401
        assert (
            browser(repository, operator=False)
            .get(path, headers={"Authorization": "Bearer synthetic"})
            .status_code
            == 403
        )
    assert (
        client.post(route + "/reconciliation", json=command(detail)).status_code == 401
    )


def test_http_command_uses_verified_actor_and_replays_backend_key(
    repository: Repository,
) -> None:
    _queue, lease, _submission, _service, detail = held(repository)
    client = browser(repository)
    headers = {"Authorization": "Bearer synthetic"}
    route = f"/jobs/{lease.job_id}/compute-submissions/{detail['submission_id']}"
    page = client.get("/compute-submissions", headers=headers)
    assert page.status_code == 200 and page.json()["total"] == 1
    actual = client.get(route, headers=headers).json()
    body = command(actual)
    prepared = {**headers, "Idempotency-Key": actual["command_ids"]["RETRY"]}
    response = client.post(route + "/reconciliation", json=body, headers=prepared)
    assert response.status_code == 200
    assert response.json()["actor"] == "verified-owner-subject"
    assert (
        client.post(route + "/reconciliation", json=body, headers=prepared).json()
        == response.json()
    )
    assert client.get("/compute-submissions", headers=headers).json()["total"] == 0
    assert (
        client.get("/compute-submissions?state=ALL", headers=headers).json()["total"]
        == 1
    )
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_compute_reconciliation")
            ).scalar_one()
            == 1
        )


def test_http_body_cannot_override_actor(repository: Repository) -> None:
    _queue, lease, _submission, _service, detail = held(repository)
    route = (
        f"/jobs/{lease.job_id}/compute-submissions/"
        f"{detail['submission_id']}/reconciliation"
    )
    response = browser(repository).post(
        route,
        json={**command(detail), "actor": "spoofed"},
        headers={"Authorization": "Bearer synthetic"},
    )
    assert response.status_code == 422
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM stage_compute_reconciliation")
            ).scalar_one()
            == 0
        )


def test_preview_does_not_allow_resolution(repository: Repository) -> None:
    _queue, lease, _submission, _service, detail = held(repository)
    repository.mode = "PREVIEW"
    route = f"/jobs/{lease.job_id}/compute-submissions/{detail['submission_id']}"
    client = browser(repository)
    headers = {"Authorization": "Bearer synthetic"}
    assert client.get(route, headers=headers).json()["can_reconcile"] is False
    assert (
        client.post(
            route + "/reconciliation", json=command(detail), headers=headers
        ).status_code
        == 409
    )


def test_openapi_describes_the_explicit_resolution_contract(
    repository: Repository,
) -> None:
    schema = create_app(
        repository, Mock(), issuer="https://identity.invalid", client_id="owner-swagger"
    ).openapi()
    route = "/jobs/{job_id}/compute-submissions/{submission_id}/reconciliation"
    operation = schema["paths"][route]["post"]
    assert "409" in operation["responses"]
    model = schema["components"]["schemas"]["ComputeReconciliationCommand"]
    assert model["additionalProperties"] is False
    assert set(model["required"]) == {
        "action",
        "expected_job_version",
        "expected_submission_version",
        "rationale",
    }
