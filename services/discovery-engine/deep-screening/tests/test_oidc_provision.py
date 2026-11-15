from __future__ import annotations

import pytest

from deep_screening.oidc_provision import (
    DEFAULT_CLIENT_SCOPES,
    client_description,
    operator_username,
)


def test_only_platform_operator_can_receive_deep_screening_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_DSS_OPERATOR_USER", "platform-operator")
    assert operator_username() == "platform-operator"
    monkeypatch.setenv("AELEV_DSS_OPERATOR_USER", "deep-screening-operator")
    with pytest.raises(RuntimeError, match="DSS_OPERATOR_MUST_BE_PLATFORM_OPERATOR"):
        operator_username()


def test_owner_ui_client_has_exact_pkce_origin_and_audience() -> None:
    description = client_description(
        "deep-screening-ui",
        "http://127.0.0.1:18086/",
        audience="deep-screening",
    )
    assert description["redirectUris"] == [
        "http://127.0.0.1:18086",
        "http://127.0.0.1:18086/*",
    ]
    assert description["webOrigins"] == ["http://127.0.0.1:18086"]
    assert description["attributes"]["aelev.owner"] == "deep-screening"
    assert description["attributes"]["pkce.code.challenge.method"] == "S256"
    assert description["defaultClientScopes"] == list(DEFAULT_CLIENT_SCOPES)
    mapper = description["protocolMappers"][0]
    assert mapper["config"]["included.custom.audience"] == "deep-screening"


def test_owner_ui_client_rejects_foreign_audience_and_remote_http() -> None:
    with pytest.raises(RuntimeError, match="DSS_EXACT_AUDIENCE_REQUIRED"):
        client_description(
            "deep-screening-ui",
            "http://127.0.0.1:18086",
            audience="platform-ui",
        )
    with pytest.raises(RuntimeError, match="DSS_UI_PUBLIC_URL_INVALID"):
        client_description(
            "deep-screening-ui",
            "http://deep.example/",
            audience="deep-screening",
        )
