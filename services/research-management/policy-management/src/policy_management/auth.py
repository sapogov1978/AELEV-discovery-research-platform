"""OIDC verification at the policy owner boundary."""

from __future__ import annotations

import ssl
from dataclasses import dataclass
from typing import Protocol, cast
from urllib.parse import urlsplit

import jwt
from jwt import PyJWKClient


@dataclass(frozen=True, slots=True)
class Identity:
    """Authenticated operator identity."""

    subject: str
    roles: frozenset[str]


class Authenticator(Protocol):
    """Authentication interface used by the HTTP application."""

    def authenticate(self, token: str) -> Identity: ...


class OidcAuthenticator:
    """Verify signed access tokens from one exact issuer and audience."""

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        jwks_url: str,
        ca_file: str | None = None,
    ) -> None:
        self.issuer = issuer.rstrip("/")
        self.audience = audience
        context = (
            ssl.create_default_context(cafile=ca_file)
            if urlsplit(jwks_url).scheme == "https"
            else None
        )
        self.keys = PyJWKClient(jwks_url, cache_keys=True, ssl_context=context)

    def authenticate(self, token: str) -> Identity:
        try:
            key = self.keys.get_signing_key_from_jwt(token)
            claims = cast(
                dict[str, object],
                jwt.decode(
                    token,
                    key.key,
                    algorithms=["RS256", "ES256"],
                    audience=self.audience,
                    issuer=self.issuer,
                    options={"require": ["exp", "iat", "iss", "sub"]},
                ),
            )
        except jwt.PyJWTError as error:
            raise ValueError("invalid bearer token") from error
        subject = str(claims["sub"])
        realm = claims.get("realm_access", {})
        roles_value: object = (
            cast(dict[str, object], realm).get("roles")
            if isinstance(realm, dict)
            else None
        )
        roles: list[object] = (
            cast(list[object], roles_value) if isinstance(roles_value, list) else []
        )
        return Identity(subject, frozenset(str(role) for role in roles))
