"""Owner-local process commands without caller-generated technical keys."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from advance_screening.api import create_app
from advance_screening.auth import OperatorIdentity
from advance_screening.repository import ROLES, Repository


def browser(repository: Repository) -> TestClient:
    auth = Mock()
    auth.authenticate.return_value = OperatorIdentity(
        "operator", frozenset({"discovery.web.operator"})
    )
    return TestClient(
        create_app(repository, auth, issuer="https://identity.invalid", client_id="own")
    )


@pytest.mark.parametrize("role", ROLES)
def test_headerless_process_command_preserves_audit_and_revision_guard(
    repository: Repository, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    client = browser(repository)
    headers = {"Authorization": "Bearer opaque"}
    with repository.engine.connect() as connection:
        before = {
            str(row.role): int(row.revision)
            for row in connection.execute(
                text("SELECT role,revision FROM process_control")
            )
        }
    body = {
        "action": "PAUSE",
        "expected_revision": before[role],
        "rationale": "Synthetic operator command",
    }
    path = f"/processes/{role}/commands"
    key = UUID("f0e79856-51f2-40dd-8620-35c222fa1af4")
    with monkeypatch.context() as patched:
        patched.setattr("advance_screening.api.uuid4", lambda: key)
        first = client.post(path, headers=headers, json=body)
    assert first.status_code == 202
    command_id = first.json()["command_id"]
    assert UUID(command_id).version == 4
    saved_headers = {**headers, "Idempotency-Key": str(key)}
    assert client.post(path, headers=saved_headers, json=body).json() == first.json()
    assert (
        client.post(
            path, headers=saved_headers, json={**body, "rationale": "Changed"}
        ).status_code
        == 409
    )
    assert client.post(path, headers=headers, json=body).status_code == 409
    with repository.engine.connect() as connection:
        after = {
            str(row.role): int(row.revision)
            for row in connection.execute(
                text("SELECT role,revision FROM process_control")
            )
        }
        row = connection.execute(
            text(
                "SELECT role,actor_id,expected_revision,rationale "
                "FROM process_control_command WHERE command_id=:id"
            ),
            {"id": command_id},
        ).one()
        assert tuple(row) == (role, "operator", before[role], body["rationale"])
        assert (
            connection.execute(
                text("SELECT count(*) FROM process_control_command")
            ).scalar_one()
            == 1
        )
    assert after == {**before, role: before[role] + 1}


def test_two_headerless_commands_apply_only_one_revision(
    repository: Repository,
) -> None:
    client = browser(repository)
    with repository.engine.connect() as connection:
        revision = connection.execute(
            text("SELECT revision FROM process_control WHERE role='worker'")
        ).scalar_one()
    barrier = Barrier(2)

    def submit(_number: int) -> int:
        barrier.wait(timeout=10)
        return client.post(
            "/processes/worker/commands",
            headers={"Authorization": "Bearer opaque"},
            json={
                "action": "PAUSE",
                "expected_revision": revision,
                "rationale": "Concurrent synthetic command",
            },
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, range(2))) == [202, 409]
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM process_control_command")
            ).scalar_one()
            == 1
        )
        assert (
            connection.execute(
                text("SELECT revision FROM process_control WHERE role='worker'")
            ).scalar_one()
            == revision + 1
        )


def test_invalid_role_and_reset_keep_their_existing_errors(
    repository: Repository,
) -> None:
    client = browser(repository)
    headers = {"Authorization": "Bearer opaque"}
    body = {"action": "PAUSE", "expected_revision": 2, "rationale": "Test"}
    assert (
        client.post(
            "/processes/unknown/commands", headers=headers, json=body
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/processes/worker/commands",
            headers=headers,
            json={**body, "action": "RESET"},
        ).json()["detail"]
        == "ASC_RESET_NOT_SUPPORTED"
    )
    with repository.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM process_control_command")
            ).scalar_one()
            == 0
        )
