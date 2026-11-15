from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from policy_management import auth


def test_oidc_requires_exact_issuer_audience_and_signed_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: dict[str, Any] = {}
    ssl_context = object()

    class Keys:
        def __init__(self, url: str, *, cache_keys: bool, ssl_context: object) -> None:
            assert url == "https://identity.example/jwks"
            assert cache_keys
            assert ssl_context is ssl_context_value

        def get_signing_key_from_jwt(self, token: str) -> SimpleNamespace:
            assert token == "signed-token"
            return SimpleNamespace(key="public-key")

    def decode(
        token: str,
        key: object,
        *,
        algorithms: list[str],
        audience: str,
        issuer: str,
        options: dict[str, object],
    ) -> dict[str, object]:
        observed.update(
            token=token,
            key=key,
            algorithms=algorithms,
            audience=audience,
            issuer=issuer,
            options=options,
        )
        return {
            "sub": "operator-1",
            "realm_access": {"roles": ["policy.operator", "unrelated"]},
        }

    def create_context(*, cafile: str) -> object:
        assert cafile == "/run/secrets/oidc-ca"
        return ssl_context

    monkeypatch.setattr(auth, "PyJWKClient", Keys)
    monkeypatch.setattr(auth.jwt, "decode", decode)
    ssl_context_value = ssl_context
    monkeypatch.setattr(auth.ssl, "create_default_context", create_context)
    authenticator = auth.OidcAuthenticator(
        issuer="https://identity.example/realms/aelev/",
        audience="policy-management",
        jwks_url="https://identity.example/jwks",
        ca_file="/run/secrets/oidc-ca",
    )

    identity = authenticator.authenticate("signed-token")

    assert identity.subject == "operator-1"
    assert identity.roles == frozenset({"policy.operator", "unrelated"})
    assert observed == {
        "token": "signed-token",
        "key": "public-key",
        "algorithms": ["RS256", "ES256"],
        "audience": "policy-management",
        "issuer": "https://identity.example/realms/aelev",
        "options": {"require": ["exp", "iat", "iss", "sub"]},
    }


def test_oidc_normalizes_invalid_token_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    class Keys:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def get_signing_key_from_jwt(self, _token: str) -> SimpleNamespace:
            raise auth.jwt.MissingRequiredClaimError("sub")

    monkeypatch.setattr(auth, "PyJWKClient", Keys)
    authenticator = auth.OidcAuthenticator(
        issuer="https://identity.example/realms/aelev",
        audience="policy-management",
        jwks_url="https://identity.example/jwks",
    )

    with pytest.raises(ValueError, match="invalid bearer token"):
        authenticator.authenticate("token-without-sub")
