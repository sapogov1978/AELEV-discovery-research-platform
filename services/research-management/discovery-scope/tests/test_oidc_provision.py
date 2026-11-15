from __future__ import annotations

import pytest

from discovery_scope.oidc_provision import (
    DEFAULT_CLIENT_SCOPES,
    client_description,
    operator_username,
)


def test_only_platform_operator_can_receive_discovery_scope_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_DSC_OPERATOR_USER", "platform-operator")
    assert operator_username() == "platform-operator"
    monkeypatch.setenv("AELEV_DSC_OPERATOR_USER", "scope-operator")
    with pytest.raises(RuntimeError, match="DSC_OPERATOR_MUST_BE_PLATFORM_OPERATOR"):
        operator_username()


def test_owner_ui_client_has_exact_pkce_origin_and_audience() -> None:
    description = client_description(
        "discovery-scope-ui",
        "http://127.0.0.1:18089/",
        audience="discovery-scope",
    )
    assert description["redirectUris"] == [
        "http://127.0.0.1:18089",
        "http://127.0.0.1:18089/*",
    ]
    assert description["webOrigins"] == ["http://127.0.0.1:18089"]
    assert description["attributes"]["aelev.owner"] == "discovery-scope"
    assert description["attributes"]["pkce.code.challenge.method"] == "S256"
    assert description["defaultClientScopes"] == list(DEFAULT_CLIENT_SCOPES)
    mapper = description["protocolMappers"][0]
    assert mapper["config"]["included.custom.audience"] == "discovery-scope"


def test_owner_ui_client_rejects_foreign_audience_and_remote_http() -> None:
    with pytest.raises(RuntimeError, match="DSC_EXACT_AUDIENCE_REQUIRED"):
        client_description(
            "discovery-scope-ui",
            "http://127.0.0.1:18089",
            audience="platform-ui",
        )
    with pytest.raises(RuntimeError, match="DSC_UI_PUBLIC_URL_INVALID"):
        client_description(
            "discovery-scope-ui",
            "http://scope.example/",
            audience="discovery-scope",
        )
