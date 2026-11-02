from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi.testclient import TestClient

from policy_management.api import create_app
from policy_management.auth import Identity


@dataclass
class FakeAuthenticator:
    roles: frozenset[str]

    def authenticate(self, token: str) -> Identity:
        assert token
        return Identity("operator-1", self.roles)


class FakeRepository:
    def __init__(self) -> None:
        self.created: dict[str, object] | None = None

    def ready(self) -> None:
        return None

    def policies(self) -> list[dict[str, object]]:
        return []

    def policy(self, version: int) -> dict[str, object]:
        if version == 404:
            raise KeyError(version)
        return {"version": version}

    def localizations(self) -> list[dict[str, object]]:
        return []

    def metrics(self) -> dict[str, int | float]:
        return {
            "LOCALIZATION_PENDING": 0,
            "LOCALIZATION_RETRIES_TOTAL": 2,
            "TRANSLATION_LINE_FAILURES_TOTAL": 1,
            "TRANSLATION_EXECUTION_COUNT": 3,
            "TRANSLATION_EXECUTION_SUM_SECONDS": 12.5,
        }

    def create_policy(self, draft: Any, *, actor: str) -> dict[str, object]:
        self.created = {"title": draft.definition.title, "actor": actor}
        return self.created

    def replace_policy(
        self, version: int, definition: Any, *, actor: str
    ) -> dict[str, object]:
        return {
            "version": version + 1,
            "title": definition.title,
            "actor": actor,
        }

    def withdraw_policy(self, version: int, *, actor: str) -> dict[str, object]:
        return {"version": version, "actor": actor, "state": "WITHDRAWN"}

    def activate(self, version: int, *, actor: str) -> dict[str, object]:
        return {"version": version, "actor": actor}

    def request_localization(self, **values: object) -> dict[str, object]:
        return values

    def retry_localization(self, **values: object) -> dict[str, object]:
        return values


def client(roles: frozenset[str]) -> tuple[TestClient, FakeRepository]:
    repository = FakeRepository()
    app = create_app(
        repository,  # type: ignore[arg-type]
        authenticator=FakeAuthenticator(roles),
        oidc_issuer="https://identity.example/realms/aelev",
        oidc_client_id="policy-management-swagger",
    )
    return TestClient(app), repository


def test_reader_cannot_create_policy() -> None:
    api, _ = client(frozenset({"policy.operator"}))
    response = api.post(
        "/policies",
        headers={"Authorization": "Bearer test"},
        json={
            "definition": {
                "title": "Policy",
                "description": "Topic description",
                "source_language": "en",
                "positive_terms": ["climate observatory"],
                "negative_terms": ["casino"],
                "target_actions": ["review a public document"],
            },
        },
    )
    assert response.status_code == 403


def test_admin_can_create_policy() -> None:
    api, repository = client(frozenset({"policy.admin"}))
    response = api.post(
        "/policies",
        headers={"Authorization": "Bearer test"},
        json={
            "definition": {
                "title": "Policy",
                "description": "Topic description",
                "source_language": "en",
                "positive_terms": ["climate observatory"],
                "negative_terms": ["casino"],
                "target_actions": ["review a public document"],
            },
        },
    )
    assert response.status_code == 201
    assert repository.created == {
        "title": "Policy",
        "actor": "operator-1",
    }


def test_operator_can_read_one_exact_policy_version() -> None:
    api, _ = client(frozenset({"policy.operator"}))
    response = api.get("/policies/7", headers={"Authorization": "Bearer test"})
    assert response.status_code == 200
    assert response.json() == {"version": 7}

    opaque_identifier = api.get(
        "/policies/policy-1", headers={"Authorization": "Bearer test"}
    )
    assert opaque_identifier.status_code == 422


def test_admin_replaces_a_draft_with_a_new_version() -> None:
    api, _ = client(frozenset({"policy.admin"}))
    response = api.put(
        "/policies/7",
        headers={"Authorization": "Bearer test"},
        json={
            "title": "Replacement",
            "description": "Replacement description",
            "source_language": "en",
            "positive_terms": ["climate observatory"],
            "negative_terms": ["casino"],
            "target_actions": ["review a public document"],
        },
    )
    assert response.status_code == 201
    assert response.json() == {
        "version": 8,
        "title": "Replacement",
        "actor": "operator-1",
    }


def test_admin_withdraws_a_draft_without_returning_deleted_content() -> None:
    api, _ = client(frozenset({"policy.admin"}))
    response = api.delete("/policies/7", headers={"Authorization": "Bearer test"})
    assert response.status_code == 204
    assert response.content == b""


def test_reader_cannot_replace_or_withdraw_policy() -> None:
    api, _ = client(frozenset({"policy.operator"}))
    definition = {
        "title": "Replacement",
        "description": "Replacement description",
        "source_language": "en",
        "positive_terms": ["climate observatory"],
        "negative_terms": ["casino"],
        "target_actions": ["review a public document"],
    }
    assert (
        api.put(
            "/policies/7",
            headers={"Authorization": "Bearer test"},
            json=definition,
        ).status_code
        == 403
    )
    assert (
        api.delete("/policies/7", headers={"Authorization": "Bearer test"}).status_code
        == 403
    )


def test_localization_request_requires_only_target_language() -> None:
    api, _ = client(frozenset({"policy.operator"}))
    response = api.post(
        "/localizations",
        headers={"Authorization": "Bearer test"},
        json={"target_language": "ru"},
    )
    assert response.status_code == 202
    assert response.json()["target_language"] == "ru"


def test_operator_can_request_fresh_localization_attempt() -> None:
    api, _ = client(frozenset({"policy.operator"}))
    response = api.post(
        "/localizations/ru/retry",
        headers={"Authorization": "Bearer test"},
    )
    assert response.status_code == 202
    assert response.json()["target_language"] == "ru"


def test_metrics_separate_localization_state_from_queue_health() -> None:
    api, _ = client(frozenset())
    response = api.get("/metrics")
    assert response.status_code == 200
    assert 'aelev_pms_localizations{state="PENDING"} 0' in response.text
    assert 'aelev_pms_localizations{state="OUTBOX_PENDING"}' not in response.text
    assert "aelev_pms_outbox_pending 0" in response.text
    assert "aelev_pms_outbox_oldest_age_seconds 0" in response.text
    assert "# HELP aelev_pms_outbox_oldest_age_seconds Longest pending event" in (
        response.text
    )
    assert "# HELP aelev_pms_localization_pending_age_seconds Longest unfinished" in (
        response.text
    )
    assert "aelev_pms_localization_retries_total 2" in response.text
    assert "aelev_pms_translation_line_failures_total 1" in response.text
    assert "aelev_pms_translation_execution_seconds_sum 12.5" in response.text
    assert "aelev_pms_localization_duration_seconds" not in response.text


def test_status_exposes_api_version_outside_resource_paths() -> None:
    api, _ = client(frozenset())
    response = api.get("/status")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "policy-management",
        "api_version": "0.2.0",
    }


def test_swagger_bootstraps_own_pkce_sso_without_persisting_tokens() -> None:
    api, _ = client(frozenset())
    page = api.get("/docs")
    script = api.get("/docs/init.js")
    assert page.status_code == 200
    assert "./docs/assets/swagger-ui-bundle.js" in page.text
    assert script.status_code == 200
    assert "policy-management-swagger" in script.text
    assert "code_challenge_method" in script.text
    assert 'response_mode: "fragment"' in script.text
    assert "window.location.hash" in script.text
    assert "window.location.search" not in script.text
    assert 'request.headers.Authorization = "Bearer " + accessToken' in script.text
    assert "persistAuthorization: false" in script.text
    assert "sessionStorage" not in script.text
    assert "localStorage" not in script.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]


def test_openapi_exposes_complete_audit_preserving_policy_crud() -> None:
    api, _ = client(frozenset())
    document = api.get("/openapi.json").json()
    paths = document["paths"]
    assert set(paths["/policies"]) >= {"get", "post"}
    assert set(paths["/policies/{version}"]) >= {"get", "put", "delete"}
    assert "post" in paths["/policies/{version}/activate"]
    assert "/status" in paths
    assert not any(path.startswith("/v3/") for path in paths)
    exact_parameters = paths["/policies/{version}"]["get"]["parameters"]
    assert [parameter["name"] for parameter in exact_parameters] == ["version"]
    assert exact_parameters[0]["schema"]["type"] == "integer"
    assert exact_parameters[0]["schema"]["minimum"] == 1
    parameters = paths["/localizations"]["post"].get("parameters", [])
    assert all(parameter["name"] != "Idempotency-Key" for parameter in parameters)
    localization = document["components"]["schemas"]["LocalizationCommand"]
    assert set(localization["properties"]) == {"target_language"}
    assert localization["required"] == ["target_language"]
