"""Deferred initial SPIRE permission, loss of response and strict HTTPS tests."""

from __future__ import annotations

import json
import ssl
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import pytest
from test_installation_identity_import import package
from test_installation_plan import public_plan

from advance_screening import installation_bootstrap_channel as channel
from advance_screening.installation_bootstrap_https import Server, fetch
from advance_screening.installation_pki import authority, leaf
from advance_screening.installation_plan import Plan
from advance_screening.installation_spire import parameters, prepare


@pytest.fixture
def fixture(tmp_path: Path) -> dict[str, Any]:
    raw = public_plan()
    raw["compute"]["node_id"] = str(uuid.uuid4())
    plan = Plan.model_validate(raw)
    value, request = package(plan, tmp_path / "registration")
    exchange = channel.Exchange(tmp_path / "exchange", plan.installation_id, request)
    authority(tmp_path / "issuer", plan.installation_id)
    leaf(
        tmp_path / "listener",
        tmp_path / "issuer",
        name="server",
        uri="spiffe://test/installer",
        server_name="localhost",
    )
    trust = (tmp_path / "issuer/ca.crt").read_text()
    exchange.initialize("https://localhost:18443", trust)
    calls: list[bool] = []

    def provider(initial: bool) -> dict[str, Any]:
        calls.append(initial)
        return value

    return {
        "plan": plan,
        "package": value,
        "request": request,
        "exchange": exchange,
        "provider": provider,
        "calls": calls,
        "root": tmp_path,
        "trust": trust,
    }


def receive(fixture: dict[str, Any]) -> dict[str, Any]:
    exchange = fixture["exchange"]
    invitation = exchange.invitation()
    return exchange.receive(
        invitation["code"], channel.claim(invitation), fixture["provider"]
    )


def test_deferred_issuance_and_lost_reply_across_restart(
    fixture: dict[str, Any],
) -> None:
    assert not fixture["calls"]
    first = receive(fixture)  # Pretend that the HTTP reply was lost.
    original = fixture["exchange"]
    fixture["exchange"] = channel.Exchange(
        original.root, fixture["plan"].installation_id, fixture["request"]
    )
    assert receive(fixture) == first
    assert fixture["calls"] == [True, False]
    state = fixture["exchange"].state(fixture["exchange"].invitation())
    assert state["phase"] == "COMPLETE"
    assert state["native_expires_at"] < time.time() + 601
    assert "join-token" not in json.dumps(state)
    assert "code" not in state


@pytest.mark.parametrize(
    "field", ["node_id", "operation_id", "request_sha256", "claim_id", "extra"]
)
def test_wrong_claim_never_calls_provider(fixture: dict[str, Any], field: str) -> None:
    invitation = fixture["exchange"].invitation()
    value = channel.claim(invitation)
    value[field] = "wrong"
    with pytest.raises(ValueError, match="CLAIM_REJECTED"):
        fixture["exchange"].receive(invitation["code"], value, fixture["provider"])
    assert not fixture["calls"]


def test_wrong_code_and_revocation_survive_reinitialize(
    fixture: dict[str, Any],
) -> None:
    exchange = fixture["exchange"]
    invitation = exchange.invitation()
    with pytest.raises(ValueError, match="CLAIM_REJECTED"):
        exchange.receive("x" * 64, channel.claim(invitation), fixture["provider"])
    exchange.revoke()
    exchange.initialize(invitation["url"], fixture["trust"])
    with pytest.raises(ValueError, match="CLAIM_REJECTED"):
        receive(fixture)
    assert not fixture["calls"]


def test_provider_revocation_blocks_even_previously_delivered_package(
    fixture: dict[str, Any],
) -> None:
    receive(fixture)

    def revoked(initial: bool) -> dict[str, Any]:
        assert not initial
        raise ValueError("ASC_INSTALL_SPIRE_OPERATOR_REVOKED")

    fixture["provider"] = revoked
    with pytest.raises(ValueError, match="REVOKED"):
        receive(fixture)


def test_ambiguous_issue_is_not_marked_complete(fixture: dict[str, Any]) -> None:
    def failed(initial: bool) -> dict[str, Any]:
        assert initial
        raise ValueError("ASC_INSTALL_SPIRE_OPERATOR_TOKEN_INTENT_UNCONFIRMED")

    fixture["provider"] = failed
    for _ in range(2):
        with pytest.raises(ValueError, match="TOKEN_INTENT_UNCONFIRMED"):
            receive(fixture)
    assert (
        fixture["exchange"].state(fixture["exchange"].invitation())["phase"] == "INTENT"
    )


def test_concurrent_duplicate_has_only_one_initial_authorize(
    fixture: dict[str, Any],
) -> None:
    with ThreadPoolExecutor(max_workers=2) as executor:

        def receive_once(_: int) -> dict[str, Any]:
            return receive(fixture)

        results = list(executor.map(receive_once, range(2)))
    assert results[0] == results[1]
    assert fixture["calls"] == [True, False]


def test_expired_transport_never_authorizes(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    expires = fixture["exchange"].invitation()["expires_at"]
    monkeypatch.setattr(channel.time, "time", lambda: expires + 1)
    with pytest.raises(ValueError, match="CLAIM_REJECTED"):
        receive(fixture)
    assert not fixture["calls"]


def test_missing_canonical_state_never_reissues_code(fixture: dict[str, Any]) -> None:
    exchange = fixture["exchange"]
    previous = exchange.invitation()
    (exchange.root / "state.json").unlink()
    with pytest.raises(ValueError, match="STATE_LOST"):
        exchange.initialize(previous["url"], fixture["trust"])
    assert exchange.invitation() == previous


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost",
        "https://u:p@localhost",
        "https://localhost/other",
        "https://localhost/?secret=bad",
    ],
)
def test_invalid_origin_is_closed_before_network(
    fixture: dict[str, Any], url: str
) -> None:
    invitation = {**fixture["exchange"].invitation(), "url": url}
    with pytest.raises(ValueError, match="INVITATION_INVALID"):
        fetch(invitation, fixture["plan"].installation_id, fixture["request"])
    assert not fixture["calls"]


def test_lost_invitation_does_not_generate_a_replacement(
    fixture: dict[str, Any],
) -> None:
    exchange = fixture["exchange"]
    (exchange.root / "invitation.json").unlink()
    with pytest.raises(ValueError, match="STATE_LOST"):
        exchange.initialize("https://localhost:18443", fixture["trust"])
    assert not (exchange.root / "invitation.json").exists()


def test_expired_native_package_never_extends_it(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import base64

    receive(fixture)
    receipt = json.loads(base64.b64decode(fixture["package"]["receipt.json"]))
    monkeypatch.setattr(channel.time, "time", lambda: receipt["expires_at"] + 1)
    with pytest.raises(ValueError, match="NATIVE_EXPIRED"):
        receive(fixture)
    assert fixture["calls"] == [True, False]


def test_new_physical_node_changes_only_compute_registration(tmp_path: Path) -> None:
    legacy = Plan.model_validate(public_plan())
    assert "node_id" not in legacy.public()["compute"]
    prepare(parameters(legacy), tmp_path / "old")
    current = Plan.model_validate(
        {
            **legacy.public(),
            "compute": {**legacy.public()["compute"], "node_id": str(uuid.uuid4())},
        }
    )
    prepare(parameters(current), tmp_path / "new")
    assert (tmp_path / "new/control/request.json").read_bytes() == (
        tmp_path / "old/control/request.json"
    ).read_bytes()
    old = json.loads((tmp_path / "old/compute/request.json").read_bytes())
    new = json.loads((tmp_path / "new/compute/request.json").read_bytes())
    assert old["node_id"] != new["node_id"] == current.compute.node_id
    assert old["operation_id"] != new["operation_id"]
    assert old["spiffe_id"] == new["spiffe_id"]


def serve(fixture: dict[str, Any]) -> tuple[Server, threading.Thread, dict[str, Any]]:
    root = fixture["root"]
    server = Server(
        ("127.0.0.1", 0),
        fixture["exchange"],
        fixture["provider"],
        root / "listener/server.crt",
        root / "listener/server.key",
    )
    # Recreate an isolated invitation for this selected ephemeral test port.
    exchange = channel.Exchange(
        root / "https-exchange", fixture["plan"].installation_id, fixture["request"]
    )
    exchange.initialize(
        "https://localhost:" + str(server.server_port), fixture["trust"]
    )
    server.exchange = exchange
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, exchange.invitation()


def test_actual_https_pinned_trust_and_repeat(
    fixture: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    server, thread, invitation = serve(fixture)
    try:
        first = fetch(invitation, fixture["plan"].installation_id, fixture["request"])
        second = fetch(invitation, fixture["plan"].installation_id, fixture["request"])
        assert first == second == fixture["package"]
        assert fixture["calls"] == [True, False]
        assert invitation["code"] not in caplog.text
        assert fixture["package"]["join-token"] not in caplog.text
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


@pytest.mark.parametrize("change", ["trust", "hostname", "code", "node", "redirect"])
def test_https_rejects_wrong_trust_host_scope_and_redirect(
    fixture: dict[str, Any], change: str
) -> None:
    server, thread, invitation = serve(fixture)
    try:
        if change == "trust":
            root = fixture["root"]
            authority(root / "foreign", fixture["plan"].installation_id)
            invitation["ca_certificate"] = (root / "foreign/ca.crt").read_text()
        elif change == "hostname":
            invitation["url"] = invitation["url"].replace("localhost", "127.0.0.1")
        elif change == "code":
            invitation["code"] = "x" * 64
        elif change == "node":
            invitation["node_id"] = str(uuid.uuid4())
        else:

            def redirect(handler: Any) -> None:
                handler.send_response(302)
                handler.send_header("Location", "https://invalid.example/")
                handler.send_header("Content-Length", "0")
                handler.end_headers()

            handler = cast(type[BaseHTTPRequestHandler], server.RequestHandlerClass)
            server.RequestHandlerClass = type(
                "Redirect", (handler,), {"do_POST": redirect}
            )
        with pytest.raises(ValueError):
            fetch(invitation, fixture["plan"].installation_id, fixture["request"])
        assert not fixture["calls"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_http_duplicate_auth_and_transfer_encoding_rejected(
    fixture: dict[str, Any],
) -> None:
    server, thread, invitation = serve(fixture)
    try:
        context = ssl.create_default_context(cadata=fixture["trust"])
        for extra in (
            "Authorization: Bearer wrong\r\n",
            "Transfer-Encoding: chunked\r\n",
        ):
            import socket

            with (
                socket.create_connection(("127.0.0.1", server.server_port)) as raw,
                context.wrap_socket(raw, server_hostname="localhost") as connection,
            ):
                body = json.dumps(channel.claim(invitation)).encode()
                connection.sendall(
                    (
                        "POST /v1/spire-bootstrap HTTP/1.1\r\nHost: localhost\r\n"
                        "Content-Type: application/json\r\nAuthorization: Bearer "
                        + invitation["code"]
                        + "\r\nContent-Length: "
                        + str(len(body))
                        + "\r\n"
                        + extra
                        + "\r\n"
                    ).encode()
                    + body
                )
                assert b" 403 " in connection.recv(4096)
        assert not fixture["calls"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_source_prepares_closed_station_request_without_issuing_identity(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from advance_screening import installation_bootstrap_https as https
    from advance_screening import installation_bootstrap_source as sources
    from advance_screening import installation_docker
    from advance_screening.installation_files import atomic

    root = fixture["root"]
    configuration = {
        "plan": fixture["plan"].public(),
        "daemon_id": "isolated",
        "url": "https://localhost:18443",
        "trust_file": str(root / "issuer/ca.crt"),
        "certificate_file": str(root / "listener/server.crt"),
        "key_file": str(root / "listener/server.key"),
        "listen": "127.0.0.1",
        "port": 18443,
        "lifetime": 3600,
    }
    path = root / "source.json"
    atomic(path, json.dumps(configuration).encode())
    source = Mock()
    source.request = fixture["request"]
    monkeypatch.setattr(sources, "Source", Mock(return_value=source))
    monkeypatch.setattr(installation_docker, "Docker", Mock())
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bootstrap",
            "prepare",
            "--configuration",
            str(path),
            "--root",
            str(root / "operator"),
        ],
    )
    https.main()
    output = root / "operator/channel/compute-request.json"
    station = json.loads(output.read_bytes())
    assert set(station) == {"owner", "schema_version", "plan", "bootstrap_channel"}
    assert station["plan"] == fixture["plan"].public()
    assert output.stat().st_mode & 0o777 == 0o600
    assert station["bootstrap_channel"]["node_id"] == fixture["request"]["node_id"]
    source.assert_not_called()
    assert station["bootstrap_channel"]["code"] not in capsys.readouterr().out
