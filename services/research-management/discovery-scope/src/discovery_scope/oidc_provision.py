"""Provision the Discovery Scope browser client and operator permission."""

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
OWNER = "discovery-scope"
OPERATOR_ROLE = "discovery.scope.operator"
RESPONSE_LIMIT = 1024 * 1024
DEFAULT_CLIENT_SCOPES = (
    "web-origins",
    "acr",
    "roles",
    "profile",
    "basic",
    "email",
)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        fp.close()
        raise RuntimeError("DSC_OIDC_REDIRECT_FORBIDDEN")


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def operator_username() -> str:
    username = required("AELEV_DSC_OPERATOR_USER")
    if username != OPERATOR_USERNAME:
        raise RuntimeError("DSC_OPERATOR_MUST_BE_PLATFORM_OPERATOR")
    return username


def _representations(raw: object) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or any(
        not isinstance(item, dict) for item in cast(list[object], raw)
    ):
        raise RuntimeError("DSC_OIDC_RESPONSE_INVALID")
    return cast(list[dict[str, Any]], raw)


def _call(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    method: str = "GET",
    token: str | None = None,
    body: object | None = None,
    form: dict[str, str] | None = None,
) -> tuple[int, object | None]:
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise RuntimeError("DSC_OIDC_HTTPS_REQUIRED")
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
            raw = response.read(RESPONSE_LIMIT + 1)
            if len(raw) > RESPONSE_LIMIT:
                raise RuntimeError("DSC_OIDC_RESPONSE_TOO_LARGE")
            try:
                return response.status, json.loads(raw) if raw else None
            except (ValueError, UnicodeError):
                raise RuntimeError("DSC_OIDC_RESPONSE_INVALID") from None
    except urllib.error.HTTPError as error:
        try:
            if error.code == 404:
                return 404, None
            raise RuntimeError(f"DSC_OIDC_HTTP_{error.code}") from None
        finally:
            error.close()


def client_description(
    client_id: str, public_url: str, *, audience: str
) -> dict[str, Any]:
    parsed = urllib.parse.urlsplit(public_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or (
            parsed.scheme == "http"
            and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
        )
    ):
        raise RuntimeError("DSC_UI_PUBLIC_URL_INVALID")
    if audience != OWNER:
        raise RuntimeError("DSC_EXACT_AUDIENCE_REQUIRED")
    origin = parsed.scheme + "://" + parsed.netloc
    normalized = public_url.rstrip("/")
    return {
        "clientId": client_id,
        "protocol": "openid-connect",
        "name": "DRP Discovery Scope",
        "enabled": True,
        "publicClient": True,
        "standardFlowEnabled": True,
        "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False,
        "serviceAccountsEnabled": False,
        "fullScopeAllowed": False,
        "redirectUris": [normalized, normalized + "/*"],
        "webOrigins": [origin],
        "attributes": {
            "pkce.code.challenge.method": "S256",
            "post.logout.redirect.uris": origin + "/*",
            "aelev.owner": OWNER,
        },
        "protocolMappers": [
            {
                "name": "discovery-scope-audience",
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
    _, scopes_raw = _call(opener, realm + "/client-scopes", token=token)
    scopes = {
        str(item["name"]): str(item["id"])
        for item in _representations(scopes_raw)
        if isinstance(item.get("name"), str) and isinstance(item.get("id"), str)
    }
    missing = [name for name in DEFAULT_CLIENT_SCOPES if name not in scopes]
    if missing:
        raise RuntimeError(
            "DSC_OIDC_REQUIRED_CLIENT_SCOPE_MISSING:" + ",".join(missing)
        )
    _, current_raw = _call(
        opener,
        realm + "/clients/" + client_uuid + "/default-client-scopes",
        token=token,
    )
    current = {str(item["name"]) for item in _representations(current_raw)}
    for name in DEFAULT_CLIENT_SCOPES:
        if name not in current:
            _call(
                opener,
                realm
                + "/clients/"
                + client_uuid
                + "/default-client-scopes/"
                + scopes[name],
                method="PUT",
                token=token,
            )


def provision() -> None:
    username = operator_username()
    admin_url = required("AELEV_DSC_OIDC_ADMIN_URL").rstrip("/")
    realm_name = required("AELEV_DSC_UI_IDENTITY_REALM")
    audience = required("AELEV_DSC_OIDC_AUDIENCE")
    client_id = required("AELEV_DSC_UI_OIDC_CLIENT_ID")
    description = client_description(
        client_id,
        required("AELEV_DSC_PRESENTATION_UI_PUBLIC_URL"),
        audience=audience,
    )
    context = ssl.create_default_context(cafile="/run/secrets/status/identity-ca.crt")
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=context), NoRedirect()
    )
    _, token_raw = _call(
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
    if not isinstance(token_raw, dict):
        raise RuntimeError("DSC_OIDC_ADMIN_TOKEN_INVALID")
    token_value = cast(dict[str, object], token_raw).get("access_token")
    if not isinstance(token_value, str):
        raise RuntimeError("DSC_OIDC_ADMIN_TOKEN_INVALID")
    token = token_value
    realm = admin_url + "/admin/realms/" + urllib.parse.quote(realm_name, safe="")
    role_path = realm + "/roles/" + urllib.parse.quote(OPERATOR_ROLE, safe="")
    status, _ = _call(opener, role_path, token=token)
    if status == 404:
        _call(
            opener,
            realm + "/roles",
            method="POST",
            token=token,
            body={
                "name": OPERATOR_ROLE,
                "description": "Discovery Scope operator permission",
            },
        )
    _, role_raw = _call(opener, role_path, token=token)
    if not isinstance(role_raw, dict):
        raise RuntimeError("DSC_OIDC_OPERATOR_ROLE_INVALID")
    role_representation = cast(dict[str, object], role_raw)
    if role_representation.get("name") != OPERATOR_ROLE:
        raise RuntimeError("DSC_OIDC_OPERATOR_ROLE_INVALID")
    role = cast(dict[str, Any], role_representation)
    _, matches_raw = _call(
        opener,
        realm + "/clients?clientId=" + urllib.parse.quote(client_id, safe=""),
        token=token,
    )
    matches = _representations(matches_raw)
    if matches:
        attributes = matches[0].get("attributes")
        if (
            len(matches) != 1
            or not isinstance(attributes, dict)
            or cast(dict[str, object], attributes).get("aelev.owner") != OWNER
        ):
            raise RuntimeError("DSC_OIDC_CLIENT_OWNER_CONFLICT")
        client_uuid = str(matches[0]["id"])
        _call(
            opener,
            realm + "/clients/" + client_uuid,
            method="PUT",
            token=token,
            body=description,
        )
    else:
        _call(opener, realm + "/clients", method="POST", token=token, body=description)
        _, created_raw = _call(
            opener,
            realm + "/clients?clientId=" + urllib.parse.quote(client_id, safe=""),
            token=token,
        )
        created = _representations(created_raw)
        if len(created) != 1 or not isinstance(created[0].get("id"), str):
            raise RuntimeError("DSC_OIDC_CLIENT_CREATE_NOT_VISIBLE")
        client_uuid = cast(str, created[0]["id"])
    reconcile_default_client_scopes(opener, realm, client_uuid, token=token)
    _call(
        opener,
        realm + "/clients/" + client_uuid + "/scope-mappings/realm",
        method="POST",
        token=token,
        body=[role],
    )
    _, users_raw = _call(
        opener,
        realm
        + "/users?username="
        + urllib.parse.quote(username, safe="")
        + "&exact=true",
        token=token,
    )
    users = _representations(users_raw)
    if len(users) != 1 or users[0].get("enabled") is not True:
        raise RuntimeError("DSC_OPERATOR_NOT_FOUND")
    _call(
        opener,
        realm + "/users/" + str(users[0]["id"]) + "/role-mappings/realm",
        method="POST",
        token=token,
        body=[role],
    )


if __name__ == "__main__":
    provision()
