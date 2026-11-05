"""Real isolated HTTPS REST fixture; not a working Keycloak deployment proof."""

from __future__ import annotations

import http.server
import json
import ssl
import threading
import urllib.parse
from pathlib import Path
from typing import Any

import pytest
from test_installation_plan import public_plan
from test_installation_sso import IdentityAPI, sealed

from advance_screening import installation_sso as sso
from advance_screening.installation_pki import authority, leaf
from advance_screening.installation_plan import Plan


@pytest.mark.parametrize("lost_reply", [False, True])
def test_sealed_inputs_https_journal_repeat_and_revocation(
    tmp_path: Path, lost_reply: bool
) -> None:
    issuer, credentials = tmp_path / "issuer", tmp_path / "server"
    authority(issuer, "sso-https-fixture")
    leaf(
        credentials,
        issuer,
        name="server",
        uri="spiffe://drp.local/fixture/sso",
        server_name="127.0.0.1",
    )
    api: IdentityAPI

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def serve(self) -> None:
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if self.path.endswith("/token"):
                assert urllib.parse.parse_qs(raw.decode()) == {
                    "grant_type": ["password"],
                    "client_id": ["admin-cli"],
                    "username": ["fixture-admin"],
                    "password": ["fixture-password"],
                }
                body = None
            else:
                assert self.headers["Authorization"] == "Bearer fixture-access-token"
                body = json.loads(raw) if raw else None
            try:
                status, value = api.call(
                    None, origin + self.path, method=self.command, body=body
                )
                content = json.dumps(value).encode() if value is not None else b""
            except TimeoutError:
                status, content = 500, b"fixture reply lost after committed effect"
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        do_GET = serve
        do_POST = serve

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(credentials / "server.crt", credentials / "server.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    origin = f"https://127.0.0.1:{server.server_port}"
    document = public_plan()
    document["identity"]["operator_url"] = origin
    plan = Plan.model_validate(document)
    trust = (issuer / "ca.crt").read_bytes()
    api = IdentityAPI(sso.specification(plan, trust))
    if lost_reply:
        api.lose_after = "/clients"
    identity, admin = tmp_path / "identity", tmp_path / "admin"
    sealed(identity, plan, "identity", {"ca.crt": trust})
    sealed(
        admin,
        plan,
        "identity-admin",
        {"admin-user": b"fixture-admin", "admin-password": b"fixture-password"},
    )
    root = tmp_path / "operator"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        if lost_reply:
            with pytest.raises(ValueError, match="ASC_INSTALL_SSO_HTTP_500"):
                sso.provision(plan, "test-engine", root, identity, admin)
        result = sso.provision(plan, "test-engine", root, identity, admin)
        assert result["sso_provisioned"] is True
        assert len(api.mutations) == 5
        history = (root / "installation-history.jsonl").read_bytes()
        assert sso.provision(plan, "test-engine", root, identity, admin) == result
        assert (root / "installation-history.jsonl").read_bytes() == history
        assert len(api.mutations) == 5
        api.grants["/users/operator-1/role-mappings/realm"] = []
        with pytest.raises(ValueError, match="RESOURCE_CHANGED"):
            sso.provision(plan, "test-engine", root, identity, admin)
        assert len(api.mutations) == 5
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
