"""Authentication and evidence guards on the cancellation reconciliation API."""

from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from base_screening.api import create_api
from base_screening.auth import OidcAuthenticator, OperatorIdentity
from base_screening.repository import Repository

BODY = {
    "expected_generation": 1,
    "expected_payload_digest": "sha256:" + "1" * 64,
    "rationale": "Retain the cancellation.",
}


@pytest.mark.parametrize(
    "token,roles,status",
    [
        (None, frozenset({"discovery.web.operator"}), 401),
        ("invalid", frozenset({"discovery.web.operator"}), 401),
        ("valid", frozenset[str](), 403),
        ("valid", frozenset({"discovery.web.operator"}), 202),
    ],
)
def test_route_requires_operator_and_passes_exact_evidence(
    token: str | None,
    roles: frozenset[str],
    status: int,
) -> None:
    repository = Mock(spec=Repository)
    repository._engine = Mock()
    repository.processes = Mock()
    repository.reconcile_cancelled_delivery.return_value = {
        "outcome": "CANCEL_RECORDED"
    }
    auth = Mock(spec=OidcAuthenticator)
    auth.authenticate.return_value = OperatorIdentity("operator", roles)
    if token == "invalid":
        auth.authenticate.side_effect = ValueError("invalid token")
    client = TestClient(
        create_api(
            repository,
            authenticator=auth,
            oidc_issuer="https://identity.example/realms/aelev",
            oidc_client_id="base-screening-swagger",
        )
    )
    try:
        headers = {"Idempotency-Key": "repair-exact-delivery"}
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        response = client.post(
            "/deliveries/exact-delivery/cancellation",
            headers=headers,
            json=BODY,
        )
        assert response.status_code == status
        if status == 202:
            repository.reconcile_cancelled_delivery.assert_called_once_with(
                "exact-delivery",
                actor_id="operator",
                idempotency_key="repair-exact-delivery",
                **BODY,
            )
        else:
            repository.reconcile_cancelled_delivery.assert_not_called()
    finally:
        client.close()


@pytest.mark.parametrize(
    "field,value",
    [
        ("expected_generation", True),
        ("expected_generation", 0),
        ("expected_payload_digest", "sha256:wrong"),
        ("rationale", ""),
    ],
)
def test_invalid_evidence_never_reaches_repository(field: str, value: object) -> None:
    repository = Mock(spec=Repository)
    repository._engine = Mock()
    repository.processes = Mock()
    auth = Mock(spec=OidcAuthenticator)
    auth.authenticate.return_value = OperatorIdentity(
        "operator",
        frozenset({"discovery.web.operator"}),
    )
    client = TestClient(
        create_api(
            repository,
            authenticator=auth,
            oidc_issuer="https://identity.example/realms/aelev",
            oidc_client_id="base-screening-swagger",
        )
    )
    try:
        response = client.post(
            "/deliveries/exact-delivery/cancellation",
            headers={"Authorization": "Bearer valid"},
            json=BODY | {field: value},
        )
        assert response.status_code == 422
        repository.reconcile_cancelled_delivery.assert_not_called()
    finally:
        client.close()
