from __future__ import annotations

import pytest

from discovery_scope.auth import OidcAuthenticator


def test_authenticator_requires_exact_owner_audience_before_loading_ca() -> None:
    with pytest.raises(ValueError, match="DSC_EXACT_AUDIENCE_REQUIRED"):
        OidcAuthenticator(
            issuer="https://identity.invalid/realms/aelev",
            audience="platform-ui",
            jwks_url="https://identity.invalid/realms/aelev/certs",
            ca_file="/not-read",
        )


def test_authenticator_requires_https_before_loading_ca() -> None:
    with pytest.raises(ValueError, match="DSC_OIDC_HTTPS_REQUIRED"):
        OidcAuthenticator(
            issuer="http://identity.invalid/realms/aelev",
            audience="discovery-scope",
            jwks_url="http://identity.invalid/realms/aelev/certs",
            ca_file="/not-read",
        )
