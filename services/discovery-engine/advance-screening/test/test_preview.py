"""Preview authorization and activation are independent of a running model."""

from typing import Any, cast
from unittest.mock import Mock
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from advance_screening.api import create_app
from advance_screening.auth import OperatorIdentity
from advance_screening.repository import ROLES, PreviewController, Repository


def client(roles: frozenset[str]) -> tuple[TestClient, Mock]:
    repository = Mock(spec=Repository)
    repository.owner = "advance-screening"
    repository.mode = "PREVIEW"
    repository.processing.return_value = {
        "processing_enabled": False,
        "activation_blocker": "ASC_PREVIEW_ACTIVATION_DISABLED",
    }
    repository.jobs.return_value = {"items": []}
    repository.processes = PreviewController(
        cast(Any, Mock()),
        roles=("consumer", "worker", "outbox", "durable-delivery"),
        reset=lambda _connection, _role: False,
    )
    repository.processes.overview = Mock(return_value={"processes": [], "workers": []})
    auth = Mock()
    auth.authenticate.return_value = OperatorIdentity("operator", roles)
    app = create_app(
        repository,
        auth,
        issuer="https://identity.invalid/realms/aelev",
        client_id="advance-screening-swagger",
    )
    return TestClient(app), repository


def test_probes_and_unauthenticated_reads() -> None:
    browser, _repository = client(frozenset())
    assert browser.get("/healthz").json() == {"status": "ok"}
    assert browser.get("/readyz").json() == {"status": "ready"}
    for path in (
        "/overview",
        "/jobs",
        "/jobs/job/evidence",
        "/delivery",
        "/publication",
        "/processes",
        "/egress-access",
    ):
        assert browser.get(path).status_code == 401
    # No lifespan was started: cold observation must not fabricate zero values.
    assert browser.get("/metrics").status_code == 503


def test_egress_report_requires_role_and_never_queries_domain_storage() -> None:
    denied, _ = client(frozenset({"foreign.operator"}))
    headers = {"Authorization": "Bearer opaque"}
    assert denied.get("/egress-access", headers=headers).status_code == 403
    allowed, repository = client(frozenset({"discovery.web.operator"}))
    response = allowed.get("/egress-access", headers=headers)
    assert response.status_code == 200
    assert response.json()["healthy"] is False
    assert response.json()["code"] == "RENEWAL_STATUS_UNAVAILABLE"
    repository.processing.assert_not_called()
    repository.jobs.assert_not_called()


def test_role_and_token_are_required() -> None:
    browser, _repository = client(frozenset({"foreign.operator"}))
    assert (
        browser.get("/overview", headers={"Authorization": "Bearer opaque"}).status_code
        == 403
    )
    allowed, _repository = client(frozenset({"discovery.web.operator"}))
    response = allowed.get("/overview", headers={"Authorization": "Bearer opaque"})
    assert response.status_code == 200
    assert response.json()["processing_enabled"] is False


@pytest.mark.parametrize("action", ["RESUME", "RESET"])
def test_activation_cannot_be_enabled_through_api(action: str) -> None:
    browser, _repository = client(frozenset({"discovery.web.operator"}))
    response = browser.post(
        "/processes/worker/commands",
        headers={"Authorization": "Bearer opaque"},
        json={"action": action, "expected_revision": 1, "rationale": "preview"},
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "ASC_PREVIEW_ACTIVATION_DISABLED"


def test_unready_database_is_not_an_inference_failure() -> None:
    browser, repository = client(frozenset())
    repository.verify_schema.side_effect = RuntimeError("unavailable")
    assert browser.get("/healthz").status_code == 200
    assert browser.get("/readyz").status_code == 503


def test_search_is_bounded_and_forwarded_with_pagination() -> None:
    browser, repository = client(frozenset({"discovery.web.operator"}))
    headers = {"Authorization": "Bearer opaque"}
    response = browser.get(
        "/jobs",
        params={"search": "example.org/a?x=%_", "selection": "rejected", "offset": 25},
        headers=headers,
    )
    assert response.status_code == 200
    assert repository.jobs.call_args.kwargs["search"] == "example.org/a?x=%_"
    assert repository.jobs.call_args.kwargs["selection"] == "rejected"
    assert repository.jobs.call_args.kwargs["offset"] == 25
    repository.jobs.reset_mock()
    assert (
        browser.get("/jobs", params={"search": "x" * 501}, headers=headers).status_code
        == 422
    )
    repository.jobs.assert_not_called()


def test_swagger_uses_own_pkce_and_no_browser_token_storage() -> None:
    browser, _repository = client(frozenset())
    script = browser.get("/docs/init.js").text
    assert "advance-screening-swagger" in script
    assert 'code_challenge_method: "S256"' in script
    assert 'const cookieName = "aelev_asc_swagger_pkce"' in script
    assert "localStorage" not in script
    assert "sessionStorage" not in script
    assert "history.replaceState" in script
    assert (
        "frame-ancestors 'none'"
        in browser.get("/docs").headers["content-security-policy"]
    )


def test_swagger_groups_all_job_operations_in_one_section() -> None:
    browser, repository = client(frozenset())
    response = browser.get("/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    assert any(tag["name"] == "Задания" for tag in schema["tags"])
    expected = {
        ("/jobs", "get"),
        ("/jobs/{job_id}", "get"),
        ("/jobs/{job_id}/evidence", "get"),
        ("/jobs/{job_id}/decision", "post"),
    }
    actual: set[tuple[str, str]] = set()
    for path, operations in schema["paths"].items():
        for method, operation in operations.items():
            if method not in {
                "get",
                "post",
                "put",
                "patch",
                "delete",
                "head",
                "options",
            }:
                continue
            is_job = path == "/jobs" or path.startswith("/jobs/")
            if is_job:
                actual.add((path, method))
                assert operation["tags"] == ["Задания"]
                assert operation["security"] == [{"HTTPBearer": []}]
            else:
                assert "Задания" not in operation.get("tags", [])
    assert actual == expected
    repository.jobs.assert_not_called()


def test_legacy_delivery_is_separate_from_current_publication_in_swagger() -> None:
    browser, repository = client(frozenset({"discovery.web.operator"}))
    schema = browser.get("/openapi.json").json()
    archive = next(tag for tag in schema["tags"] if tag["name"] == "Архив")
    assert "/publication" in archive["description"]
    delivery = schema["paths"]["/delivery"]["get"]
    assert delivery["tags"] == ["Архив"]
    assert delivery["summary"] == "История прежней доставки"
    assert "/publication" in delivery["description"]
    assert not delivery.get("deprecated", False)
    assert delivery["security"] == [{"HTTPBearer": []}]
    for path in ("/publication", "/overview"):
        current = schema["paths"][path]["get"]
        assert "Архив" not in current.get("tags", [])
        assert current["security"] == [{"HTTPBearer": []}]
    assert (
        schema["paths"]["/publication"]["get"]["summary"]
        == "Текущая публикация в Kafka"
    )
    assert browser.get("/delivery").status_code == 401
    response = browser.get("/delivery", headers={"Authorization": "Bearer opaque"})
    assert response.status_code == 503
    assert response.json()["detail"] == "receipt snapshot is not ready"
    repository.jobs.assert_not_called()


@pytest.mark.parametrize(
    "path", ["/jobs/{job_id}/decision", "/model/training", "/processes/{role}/commands"]
)
def test_command_key_is_not_operator_input_in_openapi(path: str) -> None:
    browser, _ = client(frozenset())
    schema = browser.get("/openapi.json").json()
    decision = schema["paths"][path]["post"]
    assert not any(
        p["name"].lower() == "idempotency-key" for p in decision.get("parameters", [])
    )
    assert decision["security"] == [{"HTTPBearer": []}]


def test_process_role_is_described_with_all_owned_processes() -> None:
    browser, _ = client(frozenset())
    command = browser.get("/openapi.json").json()["paths"][
        "/processes/{role}/commands"
    ]["post"]
    parameter = next(p for p in command["parameters"] if p["name"] == "role")
    assert parameter["in"] == "path" and parameter["required"]
    assert "не роль пользователя" in parameter["description"]
    for role in ROLES:
        assert f"`{role}`" in parameter["description"]
        assert f"`{role}`" in command["description"]
    assert "RESET` не поддерживается" in command["description"]
    assert "публикация подготовленных результатов" in command["description"]
    assert "прежних адресных сообщений" in command["description"]


def test_process_command_generates_a_backend_key_and_keeps_legacy_200_char_keys() -> (
    None
):
    browser, repository = client(frozenset({"discovery.web.operator"}))
    repository.processes.command = Mock(return_value={"result_revision": 3})
    body = {"action": "PAUSE", "expected_revision": 2, "rationale": "Operator request"}
    headers = {"Authorization": "Bearer opaque"}
    path = "/processes/worker/commands"
    assert browser.post(path, json=body).status_code == 401
    repository.processes.command.assert_not_called()
    assert browser.post(path, headers=headers, json=body).status_code == 202
    called = repository.processes.command.call_args
    assert called.args == ("worker",)
    assert UUID(called.kwargs["idempotency_key"]).version == 4
    assert called.kwargs["actor_id"] == "operator"
    for name, value in body.items():
        assert called.kwargs[name] == value
    assert (
        browser.post(
            path, headers={**headers, "Idempotency-Key": "x" * 200}, json=body
        ).status_code
        == 202
    )
    assert repository.processes.command.call_args.kwargs["idempotency_key"] == "x" * 200


@pytest.mark.parametrize("key", ["", "x" * 201])
def test_invalid_optional_process_key_is_rejected(key: str) -> None:
    browser, repository = client(frozenset({"discovery.web.operator"}))
    repository.processes.command = Mock()
    assert (
        browser.post(
            "/processes/worker/commands",
            headers={"Authorization": "Bearer opaque", "Idempotency-Key": key},
            json={"action": "PAUSE", "expected_revision": 2, "rationale": "Test"},
        ).status_code
        == 422
    )
    repository.processes.command.assert_not_called()


def test_process_command_without_key_requires_operator_permission() -> None:
    browser, repository = client(frozenset({"foreign.operator"}))
    repository.processes.command = Mock()
    assert (
        browser.post(
            "/processes/worker/commands",
            headers={"Authorization": "Bearer opaque"},
            json={"action": "PAUSE", "expected_revision": 2, "rationale": "Test"},
        ).status_code
        == 403
    )
    repository.processes.command.assert_not_called()


def test_training_generates_a_backend_key_and_preserves_saved_client_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser, repository = client(frozenset({"discovery.web.operator"}))
    repository.mode = "SERVICE"
    repository.engine = Mock()
    training = Mock()
    training.request.return_value = {"state": "PENDING", "job_id": "training"}
    monkeypatch.setattr(
        "advance_screening.api.TrainingService", Mock(return_value=training)
    )
    body = {"expected_corpus_digest": "sha256:" + "a" * 64}
    headers = {"Authorization": "Bearer opaque"}
    assert browser.post("/model/training", json=body).status_code == 401
    training.request.assert_not_called()
    assert (
        browser.post("/model/training", headers=headers, json=body).status_code == 202
    )
    generated = training.request.call_args.kwargs["idempotency_key"]
    assert UUID(generated).version == 4
    assert training.request.call_args.kwargs["actor"] == "operator"
    assert (
        training.request.call_args.kwargs["expected_corpus_digest"]
        == body["expected_corpus_digest"]
    )
    assert (
        browser.post(
            "/model/training",
            headers={**headers, "Idempotency-Key": "saved-training-key"},
            json=body,
        ).status_code
        == 202
    )
    assert training.request.call_args.kwargs["idempotency_key"] == "saved-training-key"


@pytest.mark.parametrize("key", ["", "x" * 161])
def test_invalid_optional_training_key_is_rejected(key: str) -> None:
    browser, repository = client(frozenset({"discovery.web.operator"}))
    repository.mode = "SERVICE"
    assert (
        browser.post(
            "/model/training",
            headers={"Authorization": "Bearer opaque", "Idempotency-Key": key},
            json={"expected_corpus_digest": "sha256:" + "a" * 64},
        ).status_code
        == 422
    )


def test_headerless_training_keeps_preview_and_permission_guards() -> None:
    body = {"expected_corpus_digest": "sha256:" + "a" * 64}
    headers = {"Authorization": "Bearer opaque"}
    denied, _ = client(frozenset({"foreign.operator"}))
    assert denied.post("/model/training", headers=headers, json=body).status_code == 403
    preview, _ = client(frozenset({"discovery.web.operator"}))
    assert (
        preview.post("/model/training", headers=headers, json=body).status_code == 409
    )


def test_decision_generates_a_backend_key_and_preserves_saved_client_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser, repository = client(frozenset({"discovery.web.operator"}))
    repository.mode = "SERVICE"
    repository.engine = Mock()
    review = Mock()
    review.decide.return_value = {"state": "COMPLETED", "job_id": "job"}
    monkeypatch.setattr(
        "advance_screening.api.OperatorReview", Mock(return_value=review)
    )
    body = {"action": "REJECT", "reason": "SUBJECT_MISMATCH", "expected_attempt": 1}
    headers = {"Authorization": "Bearer opaque"}
    assert browser.post("/jobs/job/decision", json=body).status_code == 401
    review.decide.assert_not_called()
    assert (
        browser.post("/jobs/job/decision", headers=headers, json=body).status_code
        == 200
    )
    generated = review.decide.call_args.kwargs["idempotency_key"]
    assert UUID(generated).version == 4
    assert review.decide.call_args.kwargs["expected_attempt"] == 1
    assert review.decide.call_args.kwargs["actor"] == "operator"
    assert (
        browser.post(
            "/jobs/job/decision",
            headers={**headers, "Idempotency-Key": "saved-client-key"},
            json=body,
        ).status_code
        == 200
    )
    assert review.decide.call_args.kwargs["idempotency_key"] == "saved-client-key"


@pytest.mark.parametrize("key", ["", "x" * 161])
def test_invalid_optional_decision_key_is_rejected(key: str) -> None:
    browser, repository = client(frozenset({"discovery.web.operator"}))
    repository.mode = "SERVICE"
    response = browser.post(
        "/jobs/job/decision",
        headers={"Authorization": "Bearer opaque", "Idempotency-Key": key},
        json={"action": "REJECT", "reason": "SUBJECT_MISMATCH", "expected_attempt": 1},
    )
    assert response.status_code == 422


def test_headerless_decision_keeps_preview_and_permission_guards() -> None:
    body = {"action": "REJECT", "reason": "SUBJECT_MISMATCH", "expected_attempt": 1}
    headers = {"Authorization": "Bearer opaque"}
    denied, _ = client(frozenset({"foreign.operator"}))
    assert (
        denied.post("/jobs/job/decision", headers=headers, json=body).status_code == 403
    )
    preview, _ = client(frozenset({"discovery.web.operator"}))
    assert (
        preview.post("/jobs/job/decision", headers=headers, json=body).status_code
        == 409
    )
