"""Provision PMS-owned public clients and operator roles once."""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, cast

from policy_management.environment import required

OPERATOR_USERNAME = "platform-operator"
DEFAULT_CLIENT_SCOPES = ("basic", "roles")


def operator_username() -> str:
    """Return the one platform human principal or fail before remote mutation."""
    username = required("AELEV_PMS_OPERATOR_USER")
    if username != OPERATOR_USERNAME:
        raise RuntimeError("PMS_OPERATOR_MUST_BE_PLATFORM_OPERATOR")
    return username


def _call(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    method: str = "GET",
    token: str | None = None,
    body: object | None = None,
    form: dict[str, str] | None = None,
) -> tuple[int, object | None]:
    headers: dict[str, str] = {}
    data: bytes | None = None
    if token:
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, separators=(",", ":")).encode()
    elif form is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        data = urllib.parse.urlencode(form).encode()
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener.open(request, timeout=20) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return 404, None
        raise


def client_description(client_id: str, name: str, public_url: str) -> dict[str, Any]:
    return {
        "clientId": client_id,
        "name": name,
        "enabled": True,
        "publicClient": True,
        "standardFlowEnabled": True,
        "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": False,
        "redirectUris": [public_url.rstrip("/"), public_url.rstrip("/") + "/*"],
        "webOrigins": [
            urllib.parse.urlsplit(public_url).scheme
            + "://"
            + urllib.parse.urlsplit(public_url).netloc
        ],
        "attributes": {
            "pkce.code.challenge.method": "S256",
            "post.logout.redirect.uris": public_url.rstrip("/") + "/*",
            "aelev.owner": "policy-management",
        },
        "protocolMappers": [
            {
                "name": "policy-management-audience",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-audience-mapper",
                "config": {
                    "included.custom.audience": "policy-management",
                    "access.token.claim": "true",
                    "id.token.claim": "false",
                },
            }
        ],
        "defaultClientScopes": list(DEFAULT_CLIENT_SCOPES),
    }


def ensure_default_client_scopes(
    opener: urllib.request.OpenerDirector,
    realm: str,
    client_uuid: str,
    token: str,
) -> None:
    """Reconcile mappings that Keycloak ignores in an existing client PUT."""
    _, available = _call(opener, realm + "/client-scopes", token=token)
    scopes = {
        str(item.get("name")): str(item.get("id"))
        for item in cast(list[dict[str, object]], available)
        if item.get("name") in DEFAULT_CLIENT_SCOPES and item.get("id")
    }
    if set(scopes) != set(DEFAULT_CLIENT_SCOPES):
        raise RuntimeError("PMS_OIDC_DEFAULT_CLIENT_SCOPE_MISSING")
    for name in DEFAULT_CLIENT_SCOPES:
        _call(
            opener,
            realm
            + "/clients/"
            + urllib.parse.quote(client_uuid, safe="")
            + "/default-client-scopes/"
            + urllib.parse.quote(scopes[name], safe=""),
            method="PUT",
            token=token,
        )


def provision() -> None:
    """Reconcile only PMS-owned clients and explicitly configured role grants."""
    username = operator_username()
    admin_url = required("AELEV_PMS_OIDC_ADMIN_URL").rstrip("/")
    realm_name = required("AELEV_PMS_OIDC_REALM")
    context = ssl.create_default_context(cafile="/run/secrets/status/identity-ca.crt")
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context))
    _, token_response = _call(
        opener,
        admin_url + "/realms/master/protocol/openid-connect/token",
        method="POST",
        form={
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": Path("/run/secrets/status-admin/admin-user")
            .read_text()
            .strip(),
            "password": Path("/run/secrets/status-admin/admin-password")
            .read_text()
            .strip(),
        },
    )
    if not isinstance(token_response, dict):
        raise RuntimeError("PMS_OIDC_ADMIN_TOKEN_INVALID")
    typed_token_response = cast(dict[str, object], token_response)
    if not isinstance(typed_token_response.get("access_token"), str):
        raise RuntimeError("PMS_OIDC_ADMIN_TOKEN_INVALID")
    token = cast(str, typed_token_response["access_token"])
    realm = admin_url + "/admin/realms/" + urllib.parse.quote(realm_name, safe="")

    for role_name in ("policy.operator", "policy.admin"):
        status, _ = _call(
            opener,
            realm + "/roles/" + urllib.parse.quote(role_name, safe=""),
            token=token,
        )
        if status == 404:
            _call(
                opener,
                realm + "/roles",
                method="POST",
                token=token,
                body={
                    "name": role_name,
                    "description": "Policy Management Service operator permission",
                },
            )

    clients = (
        (
            required("AELEV_PMS_UI_OIDC_CLIENT_ID"),
            "DRP Policy Management",
            required("AELEV_PMS_UI_PUBLIC_URL"),
        ),
        (
            required("AELEV_PMS_OIDC_CLIENT_ID"),
            "DRP Policy Management Swagger",
            required("AELEV_PMS_API_PUBLIC_URL"),
        ),
    )
    for client_id, name, public_url in clients:
        description = client_description(client_id, name, public_url)
        _, matches = _call(
            opener,
            realm + "/clients?clientId=" + urllib.parse.quote(client_id, safe=""),
            token=token,
        )
        items = cast(list[dict[str, Any]], matches)
        if items:
            if items[0].get("attributes", {}).get("aelev.owner") != "policy-management":
                raise RuntimeError("PMS_OIDC_CLIENT_OWNER_CONFLICT")
            _call(
                opener,
                realm + "/clients/" + str(items[0]["id"]),
                method="PUT",
                token=token,
                body=description,
            )
        else:
            _call(
                opener, realm + "/clients", method="POST", token=token, body=description
            )
        _, reconciled = _call(
            opener,
            realm + "/clients?clientId=" + urllib.parse.quote(client_id, safe=""),
            token=token,
        )
        exact_clients = cast(list[dict[str, Any]], reconciled)
        if len(exact_clients) != 1:
            raise RuntimeError("PMS_OIDC_CLIENT_RECONCILIATION_FAILED")
        ensure_default_client_scopes(
            opener, realm, str(exact_clients[0]["id"]), token
        )

    _, users = _call(
        opener,
        realm
        + "/users?username="
        + urllib.parse.quote(username, safe="")
        + "&exact=true",
        token=token,
    )
    matches = cast(list[dict[str, Any]], users)
    if len(matches) != 1:
        raise RuntimeError("PMS_OPERATOR_NOT_FOUND")
    grants: list[object] = []
    for role_name in ("policy.operator", "policy.admin"):
        _, role = _call(
            opener,
            realm + "/roles/" + urllib.parse.quote(role_name, safe=""),
            token=token,
        )
        grants.append(role)
    _call(
        opener,
        realm + "/users/" + str(matches[0]["id"]) + "/role-mappings/realm",
        method="POST",
        token=token,
        body=grants,
    )


if __name__ == "__main__":
    provision()
