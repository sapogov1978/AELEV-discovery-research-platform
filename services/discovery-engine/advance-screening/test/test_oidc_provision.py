"""Administrative preflight and bounded credential-safe OIDC transport."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import copy
import http.server
import io
import json
import logging
import ssl
import threading
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock

import pytest

from advance_screening import oidc_provision as oidc
from advance_screening.installation_pki import authority, leaf


class Identity:
    """Existing public REST shapes, without a real realm or credentials."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, object]] = []
        self.users: object = [
            {"username": oidc.OPERATOR_USERNAME, "enabled": True, "id": "operator"}
        ]
        self.scopes: object = [
            {"name": name, "id": name} for name in oidc.DEFAULT_CLIENT_SCOPES
        ]
        self.clients: dict[str, list[dict[str, Any]]] = {"ui": [], "swagger": []}
        self.role: object = {
            "id": "permission",
            "name": oidc.OPERATOR_ROLE,
            "composite": False,
            "clientRole": False,
        }
        self.token: object = {"access_token": "fixture-access-token"}

    def call(self, _: object, url: str, **kwargs: Any) -> tuple[int, object]:
        method = kwargs.get("method", "GET")
        body = kwargs.get("body")
        self.calls.append((method, url, copy.deepcopy(body)))
        if url.endswith("/token"):
            return 200, self.token
        if "/users?" in url:
            return 200, self.users
        if url.endswith("/client-scopes"):
            return 200, self.scopes
        if "/clients?clientId=" in url:
            return 200, copy.deepcopy(self.clients[url.rsplit("=", 1)[1]])
        if "/roles/" in url:
            return (404, None) if self.role is None else (200, self.role)
        if method == "POST" and url.endswith("/roles"):
            self.role = {
                **cast(dict[str, Any], body),
                "id": "permission",
                "clientRole": False,
                "composite": False,
            }
            return 201, None
        if method == "POST" and url.endswith("/clients"):
            client = cast(dict[str, Any], body)
            self.clients[client["clientId"]] = [{**client, "id": client["clientId"]}]
            return 201, None
        if url.endswith("/default-client-scopes"):
            return 200, []
        if method in {"POST", "PUT"}:
            return 204, None
        raise AssertionError((method, url))

    def mutations(self) -> list[tuple[str, str, object]]:
        return [
            call
            for call in self.calls
            if call[0] != "GET" and not call[1].endswith("/token")
        ]


@pytest.fixture
def identity(monkeypatch: pytest.MonkeyPatch) -> Identity:
    values = {
        "OPERATOR_USER": oidc.OPERATOR_USERNAME,
        "OIDC_ADMIN_URL": "https://identity.invalid",
        "UI_IDENTITY_REALM": "aelev",
        "OIDC_AUDIENCE": "advance-screening",
        "UI_OIDC_CLIENT_ID": "ui",
        "OIDC_CLIENT_ID": "swagger",
        "PRESENTATION_UI_PUBLIC_URL": "http://localhost:18181",
        "PRESENTATION_UI_SWAGGER_URL": "http://localhost:18180/docs",
    }
    for name, value in values.items():
        monkeypatch.setenv("AELEV_ASC_" + name, value)
    result = Identity()
    monkeypatch.setattr(oidc, "_call", result.call)
    monkeypatch.setattr(oidc, "opener_for", MagicMock(return_value=object()))
    monkeypatch.setattr(Path, "read_text", MagicMock(return_value="fixture-only"))
    return result


@pytest.mark.parametrize("name", ["OIDC_CLIENT_ID", "PRESENTATION_UI_SWAGGER_URL"])
def test_all_inputs_required_before_first_request(
    identity: Identity, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.delenv("AELEV_ASC_" + name)
    with pytest.raises(RuntimeError, match="required"):
        oidc.provision()
    assert identity.calls == []


def test_client_ids_cannot_collide(
    identity: Identity, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AELEV_ASC_OIDC_CLIENT_ID", "ui")
    with pytest.raises(RuntimeError, match="CLIENT_IDS_MUST_DIFFER"):
        oidc.provision()
    assert identity.calls == []


@pytest.mark.parametrize(
    "users",
    [
        [],
        [{"username": "another", "enabled": True, "id": "operator"}],
        [{"username": oidc.OPERATOR_USERNAME, "enabled": False, "id": "operator"}],
        [{"username": oidc.OPERATOR_USERNAME, "enabled": True, "id": ""}],
        [{"username": oidc.OPERATOR_USERNAME, "enabled": 1, "id": "operator"}],
    ],
)
def test_invalid_operator_never_mutates(identity: Identity, users: object) -> None:
    identity.users = users
    identity.role = None
    with pytest.raises(RuntimeError, match="OPERATOR_NOT_FOUND"):
        oidc.provision()
    assert identity.mutations() == []


@pytest.mark.parametrize("scopes", [[], {}, [None], [{"name": "roles", "id": ""}]])
def test_invalid_scopes_never_mutate(identity: Identity, scopes: object) -> None:
    identity.scopes = scopes
    identity.role = None
    with pytest.raises(RuntimeError, match="SCOPE_MISSING|RESPONSE_INVALID"):
        oidc.provision()
    assert identity.mutations() == []


@pytest.mark.parametrize("attributes", [None, [], {"aelev.owner": "other"}])
def test_foreign_second_client_blocks_changes_to_first(
    identity: Identity, attributes: object
) -> None:
    identity.clients["ui"] = [
        {"id": "ui", "clientId": "ui", "attributes": {"aelev.owner": oidc.OWNER}}
    ]
    identity.clients["swagger"] = [
        {"id": "swagger", "clientId": "swagger", "attributes": attributes}
    ]
    identity.role = None
    with pytest.raises(RuntimeError, match="CLIENT_OWNER_CONFLICT"):
        oidc.provision()
    assert identity.mutations() == []


@pytest.mark.parametrize("field", ["composite", "clientRole", "id", "name"])
def test_invalid_existing_role_not_granted(identity: Identity, field: str) -> None:
    role = cast(dict[str, Any], identity.role)
    role[field] = True if field in {"composite", "clientRole"} else ""
    with pytest.raises(RuntimeError, match="OPERATOR_ROLE_INVALID"):
        oidc.provision()
    assert identity.mutations() == []


@pytest.mark.parametrize("create_role", [True, False])
def test_provision_and_repeat_preserve_public_pkce_contract(
    identity: Identity, create_role: bool
) -> None:
    if create_role:
        identity.role = None
    oidc.provision()
    assert set(identity.clients) == {"ui", "swagger"}
    for client_id, entries in identity.clients.items():
        assert len(entries) == 1
        client = entries[0]
        assert client["publicClient"] is True
        assert client["fullScopeAllowed"] is False
        assert client["directAccessGrantsEnabled"] is False
        assert client["attributes"]["pkce.code.challenge.method"] == "S256"
        assert client["defaultClientScopes"] == list(oidc.DEFAULT_CLIENT_SCOPES)
        assert len(client["redirectUris"]) == (1 if client_id == "swagger" else 2)
        assert (
            client["protocolMappers"][0]["config"]["included.custom.audience"]
            == "advance-screening"
        )
    before = len(identity.calls)
    oidc.provision()
    assert not any(
        method == "POST" and url.endswith(("/clients", "/roles"))
        for method, url, _ in identity.calls[before:]
    )
    assert identity.calls[-1][1].endswith("/users/operator/role-mappings/realm")


@pytest.mark.parametrize("token", [{}, {"access_token": ""}, {"access_token": 1}, []])
def test_invalid_token_not_used(identity: Identity, token: object) -> None:
    identity.token = token
    with pytest.raises(RuntimeError, match="ADMIN_TOKEN_INVALID"):
        oidc.provision()
    assert len(identity.calls) == 1


@pytest.mark.parametrize(
    "url",
    [
        "http://identity.invalid/token",
        "https://user:password@identity.invalid/token",
        "https://identity.invalid/token#fragment",
        "https:///token",
    ],
)
def test_transport_rejects_unsafe_destination_before_request(url: str) -> None:
    opener = MagicMock(spec=urllib.request.OpenerDirector)
    with pytest.raises(RuntimeError, match="HTTPS_REQUIRED"):
        oidc._call(opener, url, token="fixture-token")
    opener.open.assert_not_called()


@pytest.mark.parametrize("raw", [b"{", b"\xff", b"x" * (oidc.RESPONSE_LIMIT + 1)])
def test_transport_bounds_and_validates_response(raw: bytes) -> None:
    opener = MagicMock(spec=urllib.request.OpenerDirector)
    response = opener.open.return_value.__enter__.return_value
    response.read.return_value = raw
    response.status = 200
    with pytest.raises(RuntimeError, match="RESPONSE_INVALID|RESPONSE_TOO_LARGE"):
        oidc._call(opener, "https://identity.invalid/token")
    response.read.assert_called_once_with(oidc.RESPONSE_LIMIT + 1)


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308, 401, 403, 500])
def test_http_errors_do_not_expose_response_body(code: int) -> None:
    opener = MagicMock(spec=urllib.request.OpenerDirector)
    body = io.BytesIO(b"private-provider-response")
    opener.open.side_effect = urllib.error.HTTPError(
        "https://identity.invalid/token", code, "private-message", Message(), body
    )
    with pytest.raises(RuntimeError, match=f"^ASC_OIDC_HTTP_{code}$"):
        oidc._call(opener, "https://identity.invalid/token")
    assert body.closed


def test_not_found_preserves_existing_contract() -> None:
    opener = MagicMock(spec=urllib.request.OpenerDirector)
    opener.open.side_effect = urllib.error.HTTPError(
        "https://identity.invalid/role", 404, "not found", Message(), io.BytesIO()
    )
    assert oidc._call(opener, "https://identity.invalid/role") == (404, None)


def test_transport_encodes_bearer_and_form_without_url_credentials() -> None:
    opener = MagicMock(spec=urllib.request.OpenerDirector)
    response = opener.open.return_value.__enter__.return_value
    response.read.return_value = json.dumps({"ok": True}).encode()
    response.status = 200
    assert oidc._call(
        opener,
        "https://identity.invalid/token",
        method="POST",
        form={"password": "fixture + value"},
    ) == (200, {"ok": True})
    request = opener.open.call_args.args[0]
    assert request.full_url == "https://identity.invalid/token"
    assert request.data == b"password=fixture+%2B+value"


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (RuntimeError("ASC_OIDC_HTTP_403"), "ASC_OIDC_HTTP_403"),
        (RuntimeError("ASC_OPERATOR_NOT_FOUND"), "ASC_OPERATOR_NOT_FOUND"),
        (RuntimeError("private-provider-response"), "ASC_OIDC_PROVISION_FAILED"),
        (ValueError("private-provider-response"), "ASC_OIDC_PROVISION_FAILED"),
    ],
)
def test_cli_reports_only_safe_code(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    code: str,
) -> None:
    monkeypatch.setattr(oidc, "provision", MagicMock(side_effect=error))
    with caplog.at_level(logging.ERROR):
        assert oidc.main() == 1
    assert [record.getMessage() for record in caplog.records] == [code]
    assert all(record.exc_info is None for record in caplog.records)


def test_cli_success_has_no_administrative_output(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(oidc, "provision", MagicMock())
    assert oidc.main() == 0
    assert caplog.records == []


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_real_https_never_follows_redirect_with_credentials(
    tmp_path: Path, code: int
) -> None:
    issuer, credentials = tmp_path / "issuer", tmp_path / "server"
    authority(issuer, "oidc-preflight-fixture")
    leaf(
        credentials,
        issuer,
        name="server",
        uri="spiffe://drp.local/fixture/oidc",
        server_name="127.0.0.1",
    )
    observed: list[tuple[str, str, str | None, bytes]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            observed.append(
                (
                    self.command,
                    self.path,
                    self.headers.get("Authorization"),
                    self.rfile.read(int(self.headers["Content-Length"])),
                )
            )
            self.send_response(code)
            self.send_header("Location", "/redirected")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            observed.append((self.command, self.path, None, b""))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(credentials / "server.crt", credentials / "server.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        opener = oidc.opener_for(str(issuer / "ca.crt"))
        with pytest.raises(RuntimeError, match="^ASC_OIDC_REDIRECT_FORBIDDEN$"):
            oidc._call(
                opener,
                f"https://127.0.0.1:{server.server_port}/token",
                method="POST",
                token="fixture-only-access-token",
                form={"password": "fixture-only-password"},
            )
        assert observed == [
            (
                "POST",
                "/token",
                "Bearer fixture-only-access-token",
                b"password=fixture-only-password",
            )
        ]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
