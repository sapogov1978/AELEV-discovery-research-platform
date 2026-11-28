"""Explicit USER execution cannot fall back to the automatic cascade route."""

from __future__ import annotations

import json
from typing import cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from deep_screening import single_step
from deep_screening.contracts import digest
from deep_screening.model_connector import ModelConnector
from deep_screening.research import GatewayClient
from deep_screening.storage import Repository

TARGET = "https://example.test/research/"
POLICY = digest(b"published synthetic policy")


@pytest.mark.parametrize(
    "user_target,target_url,policy_ref,hold",
    [
        (False, TARGET, None, True),
        (False, None, POLICY, True),
        (True, TARGET, POLICY, False),
        (True, None, POLICY, True),
        (True, TARGET, None, True),
        (True, TARGET, "sha256:invalid", True),
        (True, "", POLICY, True),
    ],
)
def test_incomplete_user_request_is_refused_before_audit_or_external_work(
    monkeypatch: pytest.MonkeyPatch,
    user_target: bool,
    target_url: str | None,
    policy_ref: str | None,
    hold: bool,
) -> None:
    repository = MagicMock(spec=Repository)
    repository.engine = MagicMock()
    execute = MagicMock()
    monkeypatch.setattr(single_step, "run_once", execute)

    with pytest.raises(ValueError, match="DSS_SINGLE_STEP_USER_REQUEST_INVALID"):
        single_step.step(
            cast(Repository, repository),
            str(uuid4()),
            "chosen-user-job",
            "test operator",
            "One explicit USER target",
            cast(ModelConnector, object()),
            cast(GatewayClient, object()),
            user_target=user_target,
            target_url=target_url,
            policy_ref=policy_ref,
            review_before_publish=hold,
        )

    repository.engine.connect.assert_not_called()
    execute.assert_not_called()


@pytest.mark.parametrize(
    "extra",
    [
        ["--user-target", "--target-url", TARGET, "--policy-ref", POLICY],
        ["--target-url", TARGET, "--policy-ref", POLICY, "--review-before-publish"],
        ["--user-target", "--target-url", TARGET, "--review-before-publish"],
    ],
)
def test_cli_rejects_incomplete_user_mode_before_constructing_clients(
    monkeypatch: pytest.MonkeyPatch, extra: list[str]
) -> None:
    monkeypatch.setattr(
        "sys.argv",
        [
            "single_step",
            "--request-id",
            str(uuid4()),
            "--job-id",
            "chosen-user-job",
            "--actor",
            "test operator",
            "--rationale",
            "One explicit USER target",
            *extra,
        ],
    )
    repository = MagicMock()
    connector, gateway = MagicMock(), MagicMock()
    monkeypatch.setattr(single_step, "Repository", repository)
    monkeypatch.setattr(single_step.ModelConnector, "environment", connector)
    monkeypatch.setattr(single_step.GatewayClient, "environment", gateway)

    with pytest.raises(SystemExit) as error:
        single_step.main()

    assert error.value.code == 2
    repository.assert_not_called()
    connector.assert_not_called()
    gateway.assert_not_called()


def test_cli_passes_exact_explicit_user_command_to_the_native_step(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    request_id = str(uuid4())
    monkeypatch.setattr(
        "sys.argv",
        [
            "single_step",
            "--request-id",
            request_id,
            "--job-id",
            "chosen-user-job",
            "--actor",
            "test operator",
            "--rationale",
            "One explicit USER target",
            "--user-target",
            "--target-url",
            TARGET,
            "--policy-ref",
            POLICY,
            "--review-before-publish",
        ],
    )
    repository = MagicMock()
    connector, gateway = MagicMock(), MagicMock()
    execute = MagicMock(return_value={"synthetic": "operator command"})
    monkeypatch.setattr(single_step, "database_url", lambda: "disposable owner URL")
    monkeypatch.setattr(single_step, "Repository", MagicMock(return_value=repository))
    monkeypatch.setattr(
        single_step.ModelConnector, "environment", MagicMock(return_value=connector)
    )
    monkeypatch.setattr(
        single_step.GatewayClient, "environment", MagicMock(return_value=gateway)
    )
    monkeypatch.setattr(single_step, "step", execute)

    single_step.main()

    execute.assert_called_once_with(
        repository,
        request_id,
        "chosen-user-job",
        "test operator",
        "One explicit USER target",
        connector,
        gateway,
        review_before_publish=True,
        user_target=True,
        target_url=TARGET,
        policy_ref=POLICY,
    )
    repository.verify_schema.assert_called_once_with()
    repository.engine.dispose.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == {"synthetic": "operator command"}
