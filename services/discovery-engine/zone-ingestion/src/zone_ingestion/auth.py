"""Fail-closed OIDC authentication for Zone Ingestion administration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import jwt
from jwt import PyJWKClient


@dataclass(frozen=True, slots=True)
class OperatorIdentity:
    subject: str
    roles: frozenset[str]


class OidcAuthenticator:
    def __init__(self, *, issuer: str, audience: str, jwks_url: str) -> None:
        self._issuer = issuer
        self._audience = audience
        self._jwks = PyJWKClient(jwks_url, cache_keys=True)

    def authenticate(self, bearer_token: str) -> OperatorIdentity:
        try:
            signing_key = self._jwks.get_signing_key_from_jwt(bearer_token)
            claims = cast(
                dict[str, object],
                jwt.decode(
                    bearer_token,
                    signing_key.key,
                    algorithms=["RS256", "ES256"],
                    audience=self._audience,
                    issuer=self._issuer,
                    options={"require": ["exp", "iat", "iss", "sub", "aud"]},
                ),
            )
        except jwt.PyJWTError as error:
            raise ValueError("invalid OIDC bearer token") from error
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject:
            raise ValueError("OIDC token has no subject")
        roles: set[str] = set()
        realm_access = claims.get("realm_access")
        if isinstance(realm_access, dict):
            raw_roles = cast(dict[str, object], realm_access).get("roles")
            if isinstance(raw_roles, list):
                roles.update(str(role) for role in cast(list[object], raw_roles))
        return OperatorIdentity(subject, frozenset(roles))
