from __future__ import annotations

import pytest

from discovery_scope.api import AuthorizationError, authorize
from discovery_scope.auth import OperatorIdentity


class FakeAuthenticator:
    def __init__(self, identity: OperatorIdentity | None) -> None:
        self.identity = identity

    def authenticate(self, token: str) -> OperatorIdentity:
        if token != "valid" or self.identity is None:
            raise ValueError("invalid token")
        return self.identity


def test_authorize_returns_signed_subject_for_auditing() -> None:
    identity = OperatorIdentity(
        "operator-subject", frozenset({"discovery.scope.operator"})
    )
    assert authorize("Bearer valid", FakeAuthenticator(identity)) == identity


@pytest.mark.parametrize(
    ("header", "authenticator", "status", "code"),
    [
        ("", FakeAuthenticator(None), 401, "DSC_BEARER_REQUIRED"),
        ("Bearer invalid", FakeAuthenticator(None), 401, "DSC_BEARER_INVALID"),
        ("Bearer valid", None, 503, "DSC_OIDC_UNAVAILABLE"),
        (
            "Bearer valid",
            FakeAuthenticator(OperatorIdentity("subject", frozenset())),
            403,
            "DSC_OPERATOR_FORBIDDEN",
        ),
    ],
)
def test_authorize_fails_closed(
    header: str,
    authenticator: FakeAuthenticator | None,
    status: int,
    code: str,
) -> None:
    with pytest.raises(AuthorizationError) as captured:
        authorize(header, authenticator)
    assert captured.value.status == status
    assert captured.value.code == code
