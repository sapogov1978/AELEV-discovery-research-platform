from __future__ import annotations

import pytest

from zone_ingestion.oidc_provision import (
    DEFAULT_CLIENT_SCOPES,
    client_description,
    operator_username,
)


def test_only_platform_operator_can_receive_zone_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ZIS_OPERATOR_USER", "platform-operator")
    assert operator_username() == "platform-operator"
    monkeypatch.setenv("AELEV_ZIS_OPERATOR_USER", "zone-operator")
    with pytest.raises(RuntimeError, match="ZIS_OPERATOR_MUST_BE_PLATFORM_OPERATOR"):
        operator_username()


def test_ui_client_uses_exact_origin_and_wildcard_callback() -> None:
    description = client_description(
        "zone-ingestion-ui",
        "Zone Ingestion",
        "http://127.0.0.1:18083/",
        audience="zone-ingestion",
    )
    assert description["redirectUris"] == [
        "http://127.0.0.1:18083",
        "http://127.0.0.1:18083/*",
    ]
    assert description["webOrigins"] == ["http://127.0.0.1:18083"]
    assert description["attributes"]["aelev.owner"] == "zone-ingestion"
    assert description["defaultClientScopes"] == list(DEFAULT_CLIENT_SCOPES)
    assert "basic" in description["defaultClientScopes"]
    assert "roles" in description["defaultClientScopes"]


def test_swagger_client_uses_exact_oauth_callback() -> None:
    description = client_description(
        "zone-ingestion-swagger",
        "Zone Ingestion Swagger",
        "http://127.0.0.1:18181/docs",
        audience="zone-ingestion",
        swagger=True,
    )
    assert description["redirectUris"] == ["http://127.0.0.1:18181/docs"]
    assert description["webOrigins"] == ["http://127.0.0.1:18181"]
    assert (
        description["protocolMappers"][0]["config"]["included.custom.audience"]
        == "zone-ingestion"
    )
