"""Provision Advance Screening public clients and operator permission once."""

from __future__ import annotations

import json
import logging
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, cast

OPERATOR_USERNAME = "platform-operator"
OWNER = "advance-screening"
OPERATOR_ROLE = "discovery.web.operator"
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
    """Never forward administrative credentials to a redirected endpoint."""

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
        raise RuntimeError("ASC_OIDC_REDIRECT_FORBIDDEN")


def opener_for(
    cafile: str | None = None, *, cadata: str | None = None
) -> urllib.request.OpenerDirector:
    """Use verified TLS and reject every administrative HTTP redirect."""
    context = ssl.create_default_context(cafile=cafile, cadata=cadata)
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=context), NoRedirect()
    )


def required(name: str) -> str:
    """Return one required non-secret environment value."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def operator_username() -> str:
    """Return the platform operator or fail before remote mutation."""
    username = required("AELEV_ASC_OPERATOR_USER")
    if username != OPERATOR_USERNAME:
        raise RuntimeError("ASC_OPERATOR_MUST_BE_PLATFORM_OPERATOR")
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
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise RuntimeError("ASC_OIDC_HTTPS_REQUIRED")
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
                raise RuntimeError("ASC_OIDC_RESPONSE_TOO_LARGE")
            try:
                return response.status, json.loads(raw) if raw else None
            except (ValueError, UnicodeError):
                raise RuntimeError("ASC_OIDC_RESPONSE_INVALID") from None
    except urllib.error.HTTPError as error:
        try:
            if error.code == 404:
                return 404, None
            raise RuntimeError(f"ASC_OIDC_HTTP_{error.code}") from None
        finally:
            error.close()


def call(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    method: str = "GET",
    token: str | None = None,
    body: object | None = None,
    form: dict[str, str] | None = None,
) -> tuple[int, object | None]:
    """Share the bounded administrative transport with the own installer."""
    return _call(opener, url, method=method, token=token, body=body, form=form)


def representations(raw: object) -> list[dict[str, Any]]:
    """Reject malformed administrative responses before interpreting ownership."""
    if not isinstance(raw, list) or any(
        not isinstance(item, dict) for item in cast(list[object], raw)
    ):
        raise RuntimeError("ASC_OIDC_RESPONSE_INVALID")
    return cast(list[dict[str, Any]], raw)


def available_scopes(
    opener: urllib.request.OpenerDirector, realm: str, *, token: str
) -> dict[str, str]:
    """Validate all required scopes before the first remote mutation."""
    _, raw = _call(opener, realm + "/client-scopes", token=token)
    identifiers: dict[str, str] = {}
    for item in representations(raw):
        name, identifier = item.get("name"), item.get("id")
        if isinstance(name, str) and isinstance(identifier, str) and identifier:
            if name in identifiers:
                raise RuntimeError("ASC_OIDC_CLIENT_SCOPE_AMBIGUOUS")
            identifiers[name] = identifier
    missing = [name for name in DEFAULT_CLIENT_SCOPES if name not in identifiers]
    if missing:
        raise RuntimeError(
            "ASC_OIDC_REQUIRED_CLIENT_SCOPE_MISSING:" + ",".join(missing)
        )
    return identifiers


def client_description(
    client_id: str,
    name: str,
    public_url: str,
    *,
    audience: str,
    swagger: bool = False,
) -> dict[str, Any]:
    """Return one exact public PKCE client owned by Advance Screening."""
    parsed = urllib.parse.urlsplit(public_url)
    origin = parsed.scheme + "://" + parsed.netloc
    normalized = public_url.rstrip("/")
    redirects = [normalized] if swagger else [normalized, normalized + "/*"]
    return {
        "clientId": client_id,
        "protocol": "openid-connect",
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
                "name": "advance-screening-audience",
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
    identifiers: dict[str, str] | None = None,
) -> None:
    """Attach the exact standard scopes required by an operator access token."""
    if identifiers is None:
        identifiers = available_scopes(opener, realm, token=token)
    _, current_raw = _call(
        opener,
        realm + "/clients/" + client_uuid + "/default-client-scopes",
        token=token,
    )
    current = {
        str(item["name"])
        for item in representations(current_raw)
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
    admin_url = required("AELEV_ASC_OIDC_ADMIN_URL").rstrip("/")
    realm_name = required("AELEV_ASC_UI_IDENTITY_REALM")
    audience = required("AELEV_ASC_OIDC_AUDIENCE")
    clients = (
        (
            required("AELEV_ASC_UI_OIDC_CLIENT_ID"),
            "DRP Advance Screening",
            required("AELEV_ASC_PRESENTATION_UI_PUBLIC_URL"),
            False,
        ),
        (
            required("AELEV_ASC_OIDC_CLIENT_ID"),
            "DRP Advance Screening Swagger",
            required("AELEV_ASC_PRESENTATION_UI_SWAGGER_URL"),
            True,
        ),
    )
    if clients[0][0] == clients[1][0]:
        raise RuntimeError("ASC_OIDC_CLIENT_IDS_MUST_DIFFER")
    descriptions = {
        client_id: client_description(
            client_id, name, public_url, audience=audience, swagger=swagger
        )
        for client_id, name, public_url, swagger in clients
    }
    opener = opener_for("/run/secrets/status/identity-ca.crt")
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
        raise RuntimeError("ASC_OIDC_ADMIN_TOKEN_INVALID")
    typed_token = cast(dict[str, object], token_response)
    if (
        not isinstance(typed_token.get("access_token"), str)
        or not typed_token["access_token"]
    ):
        raise RuntimeError("ASC_OIDC_ADMIN_TOKEN_INVALID")
    token = cast(str, typed_token["access_token"])
    realm = admin_url + "/admin/realms/" + urllib.parse.quote(realm_name, safe="")
    _, users = _call(
        opener,
        realm
        + "/users?username="
        + urllib.parse.quote(username, safe="")
        + "&exact=true",
        token=token,
    )
    operators = representations(users)
    if (
        len(operators) != 1
        or operators[0].get("username") != username
        or operators[0].get("enabled") is not True
        or not isinstance(operators[0].get("id"), str)
        or not operators[0]["id"]
    ):
        raise RuntimeError("ASC_OPERATOR_NOT_FOUND")
    scopes = available_scopes(opener, realm, token=token)
    existing_clients: dict[str, list[dict[str, Any]]] = {}
    for client_id, _, _, _ in clients:
        _, raw = _call(
            opener,
            realm + "/clients?clientId=" + urllib.parse.quote(client_id, safe=""),
            token=token,
        )
        items = representations(raw)
        if items:
            attributes = items[0].get("attributes")
            if (
                len(items) != 1
                or not isinstance(attributes, dict)
                or cast(dict[str, Any], attributes).get("aelev.owner") != OWNER
                or items[0].get("clientId") != client_id
                or not isinstance(items[0].get("id"), str)
                or not items[0]["id"]
            ):
                raise RuntimeError("ASC_OIDC_CLIENT_OWNER_CONFLICT")
        existing_clients[client_id] = items
    role_name = OPERATOR_ROLE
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
                "description": "Advance Screening operator permission",
            },
        )
    _, operator_role = _call(opener, role_path, token=token)
    if not isinstance(operator_role, dict):
        raise RuntimeError("ASC_OIDC_OPERATOR_ROLE_INVALID")
    role = cast(dict[str, Any], operator_role)
    if (
        role.get("name") != role_name
        or not isinstance(role.get("id"), str)
        or not role["id"]
        or role.get("clientRole") is not False
        or role.get("composite") is not False
    ):
        raise RuntimeError("ASC_OIDC_OPERATOR_ROLE_INVALID")
    for client_id, _, _, _ in clients:
        description = descriptions[client_id]
        items = existing_clients[client_id]
        if items:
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
            created_items = representations(created)
            if (
                len(created_items) != 1
                or created_items[0].get("clientId") != client_id
                or not isinstance(created_items[0].get("id"), str)
                or not created_items[0]["id"]
                or not isinstance(created_items[0].get("attributes"), dict)
                or created_items[0]["attributes"].get("aelev.owner") != OWNER
            ):
                raise RuntimeError("ASC_OIDC_CLIENT_CREATE_NOT_VISIBLE")
            client_uuid = str(created_items[0]["id"])
        reconcile_default_client_scopes(
            opener,
            realm,
            client_uuid,
            token=token,
            identifiers=scopes,
        )
        _call(
            opener,
            realm + "/clients/" + client_uuid + "/scope-mappings/realm",
            method="POST",
            token=token,
            body=[role],
        )

    _call(
        opener,
        realm + "/users/" + str(operators[0]["id"]) + "/role-mappings/realm",
        method="POST",
        token=token,
        body=[role],
    )


def main() -> int:
    """Expose only a bounded local reason, never arbitrary provider errors."""
    try:
        provision()
    except Exception as error:
        code = str(error)
        if (
            not isinstance(error, RuntimeError)
            or re.fullmatch(r"ASC_(?:OIDC|OPERATOR)_[A-Z0-9_]{1,96}", code) is None
        ):
            code = "ASC_OIDC_PROVISION_FAILED"
        logging.getLogger(__name__).error("%s", code)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
