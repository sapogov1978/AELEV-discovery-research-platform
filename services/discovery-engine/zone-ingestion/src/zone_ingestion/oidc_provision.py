"""Provision Zone Ingestion public clients and operator permission once."""

from __future__ import annotations

import json
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, cast

OPERATOR_USERNAME = "platform-operator"
OWNER = "zone-ingestion"
DEFAULT_CLIENT_SCOPES = (
    "web-origins",
    "acr",
    "roles",
    "profile",
    "basic",
    "email",
)


def required(name: str) -> str:
    """Return one required non-secret environment value."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def operator_username() -> str:
    """Return the platform operator or fail before remote mutation."""
    username = required("AELEV_ZIS_OPERATOR_USER")
    if username != OPERATOR_USERNAME:
        raise RuntimeError("ZIS_OPERATOR_MUST_BE_PLATFORM_OPERATOR")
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


def client_description(
    client_id: str,
    name: str,
    public_url: str,
    *,
    audience: str,
    swagger: bool = False,
) -> dict[str, Any]:
    """Return one exact public PKCE client owned by Zone Ingestion."""
    parsed = urllib.parse.urlsplit(public_url)
    origin = parsed.scheme + "://" + parsed.netloc
    normalized = public_url.rstrip("/")
    redirects = [normalized] if swagger else [normalized, normalized + "/*"]
    return {
        "clientId": client_id,
        "name": name,
        "enabled": True,
        "publicClient": True,
        "standardFlowEnabled": True,
        "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": False,
        "fullScopeAllowed": False,
        "redirectUris": redirects,
        "webOrigins": [origin],
        "attributes": {
            "pkce.code.challenge.method": "S256",
            "post.logout.redirect.uris": origin + "/*",
            "aelev.owner": OWNER,
        },
        "protocolMappers": [
            {
                "name": "zone-ingestion-audience",
                "protocol": "openid-connect",
                "protocolMapper": "oidc-audience-mapper",
                "config": {
                    "included.custom.audience": audience,
                    "access.token.claim": "true",
                    "id.token.claim": "false",
                },
            }
        ],
        "defaultClientScopes": list(DEFAULT_CLIENT_SCOPES),
    }


def reconcile_default_client_scopes(
    opener: urllib.request.OpenerDirector,
    realm: str,
    client_uuid: str,
    *,
    token: str,
) -> None:
    """Attach the exact standard scopes required by an operator access token."""
    _, available_raw = _call(opener, realm + "/client-scopes", token=token)
    available = cast(list[dict[str, Any]], available_raw)
    identifiers = {
        str(item["name"]): str(item["id"])
        for item in available
        if isinstance(item.get("name"), str) and isinstance(item.get("id"), str)
    }
    missing = [name for name in DEFAULT_CLIENT_SCOPES if name not in identifiers]
    if missing:
        raise RuntimeError(
            "ZIS_OIDC_REQUIRED_CLIENT_SCOPE_MISSING:" + ",".join(missing)
        )
    _, current_raw = _call(
        opener,
        realm + "/clients/" + client_uuid + "/default-client-scopes",
        token=token,
    )
    current = {
        str(item["name"])
        for item in cast(list[dict[str, Any]], current_raw)
        if isinstance(item.get("name"), str)
    }
    for name in DEFAULT_CLIENT_SCOPES:
        if name not in current:
            _call(
                opener,
                realm
                + "/clients/"
                + client_uuid
                + "/default-client-scopes/"
                + identifiers[name],
                method="PUT",
                token=token,
            )


def provision() -> None:
    """Reconcile only owned clients, role, and the configured operator grant."""
    username = operator_username()
    admin_url = required("AELEV_ZIS_OIDC_ADMIN_URL").rstrip("/")
    realm_name = required("AELEV_ZIS_UI_IDENTITY_REALM")
    audience = required("AELEV_ZIS_OIDC_AUDIENCE")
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
        raise RuntimeError("ZIS_OIDC_ADMIN_TOKEN_INVALID")
    typed_token = cast(dict[str, object], token_response)
    if not isinstance(typed_token.get("access_token"), str):
        raise RuntimeError("ZIS_OIDC_ADMIN_TOKEN_INVALID")
    token = cast(str, typed_token["access_token"])
    realm = admin_url + "/admin/realms/" + urllib.parse.quote(realm_name, safe="")
    role_name = "discovery.zone.operator"
    role_path = realm + "/roles/" + urllib.parse.quote(role_name, safe="")
    status, _ = _call(opener, role_path, token=token)
    if status == 404:
        _call(
            opener,
            realm + "/roles",
            method="POST",
            token=token,
            body={
                "name": role_name,
                "description": "Zone Ingestion operator permission",
            },
        )
    _, operator_role = _call(opener, role_path, token=token)

    clients = (
        (
            required("AELEV_ZIS_UI_OIDC_CLIENT_ID"),
            "DRP Zone Ingestion",
            required("AELEV_ZIS_PRESENTATION_UI_PUBLIC_URL"),
            False,
        ),
        (
            required("AELEV_ZIS_OIDC_CLIENT_ID"),
            "DRP Zone Ingestion Swagger",
            required("AELEV_ZIS_PRESENTATION_UI_SWAGGER_URL"),
            True,
        ),
    )
    for client_id, name, public_url, swagger in clients:
        description = client_description(
            client_id,
            name,
            public_url,
            audience=audience,
            swagger=swagger,
        )
        _, matches = _call(
            opener,
            realm + "/clients?clientId=" + urllib.parse.quote(client_id, safe=""),
            token=token,
        )
        items = cast(list[dict[str, Any]], matches)
        if items:
            if (
                len(items) != 1
                or items[0].get("attributes", {}).get("aelev.owner") != OWNER
            ):
                raise RuntimeError("ZIS_OIDC_CLIENT_OWNER_CONFLICT")
            _call(
                opener,
                realm + "/clients/" + str(items[0]["id"]),
                method="PUT",
                token=token,
                body=description,
            )
            client_uuid = str(items[0]["id"])
        else:
            _call(
                opener,
                realm + "/clients",
                method="POST",
                token=token,
                body=description,
            )
            _, created = _call(
                opener,
                realm + "/clients?clientId=" + urllib.parse.quote(client_id, safe=""),
                token=token,
            )
            created_items = cast(list[dict[str, Any]], created)
            if len(created_items) != 1:
                raise RuntimeError("ZIS_OIDC_CLIENT_CREATE_NOT_VISIBLE")
            client_uuid = str(created_items[0]["id"])
        reconcile_default_client_scopes(
            opener,
            realm,
            client_uuid,
            token=token,
        )
        _call(
            opener,
            realm + "/clients/" + client_uuid + "/scope-mappings/realm",
            method="POST",
            token=token,
            body=[operator_role],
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
    if len(matches) != 1 or not matches[0].get("enabled"):
        raise RuntimeError("ZIS_OPERATOR_NOT_FOUND")
    _call(
        opener,
        realm + "/users/" + str(matches[0]["id"]) + "/role-mappings/realm",
        method="POST",
        token=token,
        body=[operator_role],
    )


if __name__ == "__main__":
    provision()
