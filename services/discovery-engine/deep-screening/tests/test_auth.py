from __future__ import annotations

import pytest

from deep_screening.auth import OidcAuthenticator


def test_authenticator_requires_exact_owner_audience_before_loading_ca() -> None:
    with pytest.raises(ValueError, match="DSS_EXACT_AUDIENCE_REQUIRED"):
        OidcAuthenticator(
            issuer="https://identity.invalid/realms/aelev",
            audience="platform-ui",
            jwks_url="https://identity.invalid/realms/aelev/certs",
            ca_file="/not-read",
        )


def test_authenticator_requires_https_before_loading_ca() -> None:
    with pytest.raises(ValueError, match="DSS_OIDC_HTTPS_REQUIRED"):
        OidcAuthenticator(
            issuer="http://identity.invalid/realms/aelev",
            audience="deep-screening",
            jwks_url="http://identity.invalid/realms/aelev/certs",
            ca_file="/not-read",
        )
