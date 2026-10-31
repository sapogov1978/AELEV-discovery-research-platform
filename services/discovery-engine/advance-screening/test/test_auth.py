"""Own audience, issuer and claims remain mandatory even in preview."""

import ssl
import time
from typing import Any
from unittest.mock import Mock

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from advance_screening import auth


@pytest.fixture
def identity(monkeypatch: pytest.MonkeyPatch) -> Any:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    client = Mock()
    client.get_signing_key_from_jwt.return_value.key = key.public_key()
    monkeypatch.setattr(auth, "PyJWKClient", Mock(return_value=client))
    context = ssl.create_default_context()
    monkeypatch.setattr(auth.ssl, "create_default_context", Mock(return_value=context))
    verifier = auth.OidcAuthenticator(
        issuer="https://identity.invalid/realms/aelev",
        audience="advance-screening",
        jwks_url="https://identity.invalid/certs",
        ca_file="unused-in-fixture",
    )
    claims = {
        "iss": "https://identity.invalid/realms/aelev",
        "aud": "advance-screening",
        "sub": "operator",
        "iat": int(time.time()),
        "exp": int(time.time()) + 60,
        "realm_access": {"roles": ["discovery.web.operator"]},
    }
    return key, verifier, claims


def test_own_token_is_accepted(identity: Any) -> None:
    key, verifier, claims = identity
    result = verifier.authenticate(jwt.encode(claims, key, algorithm="RS256"))
    assert result.subject == "operator"
    assert result.roles == frozenset({"discovery.web.operator"})


@pytest.mark.parametrize(
    "changes",
    [
        {"aud": "base-screening"},
        {"iss": "https://foreign.invalid"},
        {"exp": 1},
        {"sub": ""},
    ],
)
def test_foreign_or_expired_token_fails(
    identity: Any, changes: dict[str, object]
) -> None:
    key, verifier, claims = identity
    with pytest.raises(ValueError):
        verifier.authenticate(jwt.encode({**claims, **changes}, key, algorithm="RS256"))


def test_foreign_configured_audience_fails_before_io() -> None:
    with pytest.raises(ValueError, match="EXACT_AUDIENCE"):
        auth.OidcAuthenticator(
            issuer="https://identity.invalid",
            audience="base-screening",
            jwks_url="https://identity.invalid/certs",
            ca_file="unused",
        )
