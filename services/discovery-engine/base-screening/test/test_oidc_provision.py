from __future__ import annotations

import pytest

from base_screening.oidc_provision import (
    DEFAULT_CLIENT_SCOPES,
    client_description,
    operator_username,
)


def test_only_platform_operator_can_receive_base_screening_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_BSS_OPERATOR_USER", "platform-operator")
    assert operator_username() == "platform-operator"
    monkeypatch.setenv("AELEV_BSS_OPERATOR_USER", "base-screening-operator")
    with pytest.raises(RuntimeError, match="BSS_OPERATOR_MUST_BE_PLATFORM_OPERATOR"):
        operator_username()


def test_ui_client_uses_exact_origin_and_wildcard_callback() -> None:
    description = client_description(
        "base-screening-ui",
        "Base Screening",
        "http://127.0.0.1:18084/",
        audience="base-screening",
    )
    assert description["redirectUris"] == [
        "http://127.0.0.1:18084",
        "http://127.0.0.1:18084/*",
    ]
    assert description["webOrigins"] == ["http://127.0.0.1:18084"]
    assert description["attributes"]["aelev.owner"] == "base-screening"
    assert description["defaultClientScopes"] == list(DEFAULT_CLIENT_SCOPES)
    assert "basic" in description["defaultClientScopes"]
    assert "roles" in description["defaultClientScopes"]


def test_swagger_client_uses_exact_oauth_callback() -> None:
    description = client_description(
        "base-screening-swagger",
        "Base Screening Swagger",
        "http://127.0.0.1:18182/docs",
        audience="base-screening",
        swagger=True,
    )
    assert description["redirectUris"] == ["http://127.0.0.1:18182/docs"]
    assert description["webOrigins"] == ["http://127.0.0.1:18182"]
    assert (
        description["protocolMappers"][0]["config"]["included.custom.audience"]
        == "base-screening"
    )
