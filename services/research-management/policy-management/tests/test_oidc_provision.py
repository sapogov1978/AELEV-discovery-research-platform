from __future__ import annotations

import pytest

from policy_management.oidc_provision import client_description, operator_username


def test_only_platform_operator_can_receive_pms_roles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_PMS_OPERATOR_USER", "platform-operator")
    assert operator_username() == "platform-operator"
    monkeypatch.setenv("AELEV_PMS_OPERATOR_USER", "pms-operator")
    with pytest.raises(RuntimeError, match="PMS_OPERATOR_MUST_BE_PLATFORM_OPERATOR"):
        operator_username()


def test_swagger_client_accepts_exact_docs_callback() -> None:
    description = client_description(
        "policy-management-swagger",
        "Swagger",
        "http://127.0.0.1:18087/docs",
    )
    assert description["redirectUris"] == [
        "http://127.0.0.1:18087/docs",
        "http://127.0.0.1:18087/docs/*",
    ]
    assert description["webOrigins"] == ["http://127.0.0.1:18087"]
