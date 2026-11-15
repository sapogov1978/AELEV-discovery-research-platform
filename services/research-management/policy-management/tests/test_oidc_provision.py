from __future__ import annotations

import pytest

from policy_management import oidc_provision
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
    assert description["defaultClientScopes"] == ["basic", "roles"]


def test_existing_client_receives_required_default_scope_mappings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []

    def call(
        _opener: object,
        url: str,
        *,
        method: str = "GET",
        token: str | None = None,
        **_kwargs: object,
    ) -> tuple[int, object | None]:
        assert token == "admin-token"
        calls.append((method, url))
        if url.endswith("/client-scopes"):
            return 200, [
                {"id": "scope-basic", "name": "basic"},
                {"id": "scope-roles", "name": "roles"},
                {"id": "scope-email", "name": "email"},
            ]
        return 204, None

    monkeypatch.setattr(oidc_provision, "_call", call)
    oidc_provision.ensure_default_client_scopes(
        object(),  # type: ignore[arg-type]
        "https://identity.example/admin/realms/aelev",
        "client-uuid",
        "admin-token",
    )

    assert calls == [
        ("GET", "https://identity.example/admin/realms/aelev/client-scopes"),
        (
            "PUT",
            "https://identity.example/admin/realms/aelev/clients/client-uuid/"
            "default-client-scopes/scope-basic",
        ),
        (
            "PUT",
            "https://identity.example/admin/realms/aelev/clients/client-uuid/"
            "default-client-scopes/scope-roles",
        ),
    ]
