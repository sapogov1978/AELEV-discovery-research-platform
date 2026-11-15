"""Validate the exact Deep Screening operator audience and realm role."""

from __future__ import annotations

import ssl
from dataclasses import dataclass
from typing import cast

import jwt
from jwt import PyJWKClient


@dataclass(frozen=True, slots=True)
class OperatorIdentity:
    subject: str
    roles: frozenset[str]


class OidcAuthenticator:
    def __init__(
        self, *, issuer: str, audience: str, jwks_url: str, ca_file: str
    ) -> None:
        if audience != "deep-screening":
            raise ValueError("DSS_EXACT_AUDIENCE_REQUIRED")
        if not issuer.startswith("https://") or not jwks_url.startswith("https://"):
            raise ValueError("DSS_OIDC_HTTPS_REQUIRED")
        self.issuer, self.audience = issuer, audience
        self.jwks = PyJWKClient(
            jwks_url,
            cache_keys=True,
            ssl_context=ssl.create_default_context(cafile=ca_file),
        )

    def authenticate(self, token: str) -> OperatorIdentity:
        try:
            key = self.jwks.get_signing_key_from_jwt(token)
            claims = cast(
                dict[str, object],
                jwt.decode(
                    token,
                    key.key,
                    algorithms=["RS256", "ES256"],
                    audience=self.audience,
                    issuer=self.issuer,
                    options={"require": ["exp", "iat", "iss", "sub", "aud"]},
                ),
            )
        except jwt.PyJWTError as error:
            raise ValueError("invalid OIDC bearer token") from error
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject:
            raise ValueError("OIDC token has no subject")
        access = claims.get("realm_access")
        roles: set[str] = set()
        if isinstance(access, dict):
            raw_roles = cast(dict[str, object], access).get("roles")
            if isinstance(raw_roles, list):
                roles.update(
                    role
                    for role in cast(list[object], raw_roles)
                    if isinstance(role, str)
                )
        return OperatorIdentity(subject, frozenset(roles))
