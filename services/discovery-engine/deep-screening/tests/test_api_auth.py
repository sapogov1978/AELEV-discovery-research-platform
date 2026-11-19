"""Operator authority remains exact after ASGI migration."""

import pytest
from http_contract_fixture import FixtureAuthenticator

from deep_screening.api import AuthorizationError, authorize
from deep_screening.auth import OperatorIdentity


def test_owner_api_requires_bearer_token() -> None:
    with pytest.raises(AuthorizationError) as error:
        authorize("", FixtureAuthenticator())
    assert error.value.status == 401


def test_owner_api_requires_exact_operator_role() -> None:
    with pytest.raises(AuthorizationError) as error:
        authorize("Bearer no-role", FixtureAuthenticator())
    assert error.value.status == 403
    assert str(error.value) == "DSS_OPERATOR_FORBIDDEN"


def test_owner_api_uses_authenticated_subject_as_actor() -> None:
    assert authorize("Bearer valid", FixtureAuthenticator()) == OperatorIdentity(
        "signed-actor", frozenset({"discovery.web.operator"})
    )
