"""Real TLS transport checks; these do not admit SQL, OIDC login, or a release."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import ipaddress
import json
import socket
import ssl
import sys
import threading
import time
import urllib.error
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from policy_management import operator_network as transport
from policy_management import status_publisher
from policy_management.api import create_app
from policy_management.auth import OidcAuthenticator
from policy_management.repository import Repository


@pytest.fixture()
def identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "PMS transport test")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(True, False, True, False, False, True, True, False, False),
            critical=True,
        )
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False
        )
        .sign(key, hashes.SHA256())
    )
    (tmp_path / "server.crt").write_bytes(
        certificate.public_bytes(serialization.Encoding.PEM)
    )
    (tmp_path / "server.key").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (tmp_path / "server.key").chmod(0o600)
    monkeypatch.setenv("AELEV_PMS_ENVIRONMENT", "production")
    monkeypatch.setenv("AELEV_PMS_API_TLS_CERT_FILE", str(tmp_path / "server.crt"))
    monkeypatch.setenv("AELEV_PMS_API_TLS_KEY_FILE", str(tmp_path / "server.key"))
    return tmp_path


@pytest.mark.parametrize(
    "origin",
    [
        "http://pms.example:8080",
        "https://user:p@pms.example",
        "https://pms.example/api",
        "https://pms.example?x=1",
        "https://pms.example#x",
        "https://pms.example;evil",
        "https://pms.example:0",
        "https://pms.example:99999",
        "https://pms.example\n",
        "https://pms.example/$variable",
        "https://bad_host.example",
        "https://",
    ],
)
def test_routed_origin_rejects_http_credentials_paths_and_config_injection(
    origin: str,
) -> None:
    with pytest.raises(ValueError, match="PMS_OPERATOR_HTTPS_ORIGIN_REQUIRED"):
        transport.https_origin(origin)


def test_explicit_ipv6_origin_preserves_port_and_tls_name() -> None:
    assert transport.https_origin("https://[2001:db8::1]:18443/") == (
        "https://[2001:db8::1]:18443",
        "2001:db8::1",
    )


@pytest.mark.parametrize(
    "origin", ["https://127.0.0.1:18443", "https://[2001:db8::1]:18443"]
)
def test_ip_upstream_requires_dns_identity_without_changing_address(
    origin: str,
) -> None:
    root = Path(__file__).resolve().parents[1]
    with pytest.raises(ValueError, match="PMS_OPERATOR_API_DNS_IDENTITY_REQUIRED"):
        transport.render_configuration(origin, root / "observability")
    rendered = transport.render_configuration(
        origin, root / "observability", api_server_name="policy-api.example"
    )
    proxy = rendered["api-proxy.conf"].decode()
    assert f"proxy_pass {origin};" in proxy
    assert "proxy_ssl_name policy-api.example;" in proxy
    assert 'server_name: "policy-api.example"' in rendered["prometheus.yml"].decode()


def test_no_tls_downgrade_outside_explicit_local_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AELEV_PMS_API_TLS_CERT_FILE", raising=False)
    monkeypatch.delenv("AELEV_PMS_API_TLS_KEY_FILE", raising=False)
    monkeypatch.setenv("AELEV_PMS_ENVIRONMENT", "production")
    with pytest.raises(ValueError, match="PMS_API_TLS_REQUIRED"):
        transport.api_tls_files()
    monkeypatch.setenv("AELEV_PMS_ENVIRONMENT", "local")
    assert transport.api_tls_files() == (None, None)
    monkeypatch.setenv("AELEV_PMS_API_TLS_CERT_FILE", "/missing")
    with pytest.raises(ValueError, match="PMS_API_TLS_REQUIRED"):
        transport.api_tls_files()


def test_routed_sender_changes_only_four_destinations_and_preserves_rules() -> None:
    root = Path(__file__).resolve().parents[1]
    observability = root / "observability"
    rendered = transport.render_configuration(
        "https://policy-api.example:18443",
        observability,
        delivery_url="https://delivery.example:19443",
    )
    original = json.loads((observability / "sender.local.json").read_text())
    sender = json.loads(rendered["sender.network.json"])
    assert sender.pop("destinations") == {
        "logs": "https://delivery.example:19443/v1/logs",
        "traces": "https://delivery.example:19443/v1/traces",
        "metrics": "https://delivery.example:19443/api/v1/write",
        "otlp_metrics": "https://delivery.example:19443/v1/metrics",
    }
    original.pop("destinations")
    assert sender == original
    assert rendered["rules.yml"] == (observability / "rules.yml").read_bytes()
    assert (
        rendered["prometheus.yml"].split(b"remote_write:\n", 1)[1]
        == (observability / "prometheus.yml")
        .read_bytes()
        .split(b"remote_write:\n", 1)[1]
    )


@pytest.mark.parametrize(
    "delivery",
    [
        "http://delivery.example",
        "https://user:secret@delivery.example",
        "https://delivery.example/v1/logs",
    ],
)
def test_routed_sender_rejects_downgrade_credentials_and_non_origin(
    delivery: str,
) -> None:
    root = Path(__file__).resolve().parents[1]
    with pytest.raises(ValueError, match="PMS_OPERATOR_HTTPS_ORIGIN_REQUIRED"):
        transport.render_configuration(
            "https://policy-api.example", root / "observability", delivery_url=delivery
        )


def test_routed_sender_rejects_unknown_template_without_writing(
    tmp_path: Path,
) -> None:
    root = Path(__file__).resolve().parents[1]
    (tmp_path / "prometheus.yml").write_bytes(
        (root / "observability/prometheus.yml").read_bytes()
    )
    sender = json.loads((root / "observability/sender.local.json").read_text())
    sender["destinations"]["unexpected"] = "https://unselected.example"
    (tmp_path / "sender.local.json").write_text(json.dumps(sender))
    with pytest.raises(ValueError, match="PMS_OPERATOR_SENDER_TEMPLATE_CHANGED"):
        transport.render_configuration(
            "https://policy-api.example",
            tmp_path,
            delivery_url="https://delivery.example",
        )


def test_full_sender_configuration_replay_and_delivery_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(__file__).resolve().parents[1]
    output = tmp_path / "rendered"
    arguments = [
        "pms-network",
        "--api-url",
        "https://policy-api.example",
        "--delivery-url",
        "https://delivery.example:19443",
        "--observability",
        str(root / "observability"),
        "--output",
        str(output),
    ]
    monkeypatch.setattr(sys, "argv", arguments)
    transport.main()
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in output.iterdir()}
    transport.main()
    assert {
        p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in output.iterdir()
    } == before
    monkeypatch.setattr(
        sys,
        "argv",
        [v.replace("delivery.example", "other-delivery.example") for v in arguments],
    )
    with pytest.raises(ValueError, match="PMS_OPERATOR_CONFIGURATION_CHANGED"):
        transport.main()
    assert {
        p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in output.iterdir()
    } == before


def test_server_key_permissions_and_identity_are_enforced(identity: Path) -> None:
    assert transport.api_tls_files() == (
        str(identity / "server.crt"),
        str(identity / "server.key"),
    )
    key = identity / "server.key"
    key.chmod(0o640)
    transport.api_tls_files()
    key.chmod(0o644)
    with pytest.raises(ValueError, match="PMS_API_TLS_KEY_EXPOSED"):
        transport.api_tls_files()
    key.chmod(0o600)
    key.write_text("not a key", encoding="ascii")
    with pytest.raises(ssl.SSLError):
        transport.api_tls_files()


@pytest.fixture()
def https_api(identity: Path) -> Iterator[tuple[str, Path]]:
    # A real API with an unreachable database must keep readiness truthful.
    repository = Repository(
        "postgresql+psycopg://pms:pms@127.0.0.1:1/pms?connect_timeout=1"
    )
    app = create_app(
        repository,
        authenticator=OidcAuthenticator(
            issuer="https://identity.example",
            audience="policy-management",
            jwks_url="https://identity.example/jwks",
        ),
        oidc_issuer="https://identity.example",
        oidc_client_id="pms-swagger",
    )
    certificate, key = transport.api_tls_files()
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            ssl_certfile=certificate,
            ssl_keyfile=key,
            log_config=None,
            access_log=False,
            timeout_keep_alive=1,
            timeout_graceful_shutdown=1,
        )
    )
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [listener]}, daemon=True
    )
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        yield f"https://127.0.0.1:{port}", identity / "server.crt"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        listener.close()
        repository.engine.dispose()
        assert not thread.is_alive()


def test_actual_uvicorn_https_health_openapi_and_unready_database(
    https_api: tuple[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    origin, ca = https_api
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    assert (
        status_publisher._http_state(
            origin + "/healthz", b'{"status":"ok"}', 2, ca_file=str(ca)
        )
        == "ONLINE"
    )
    with pytest.raises(urllib.error.HTTPError) as error:
        status_publisher._http_state(
            origin + "/readyz", b'{"status":"ready"}', 2, ca_file=str(ca)
        )
    assert error.value.code == 503
    error.value.close()
    opener = status_publisher.urllib.request.build_opener(
        status_publisher.urllib.request.ProxyHandler({}),
        status_publisher.urllib.request.HTTPSHandler(
            context=ssl.create_default_context(cafile=str(ca))
        ),
    )
    with opener.open(origin + "/openapi.json", timeout=2) as response:
        document = json.load(response)
    assert "/policies" in document["paths"]
    with pytest.raises(urllib.error.HTTPError) as denied:
        opener.open(origin + "/policies", timeout=2)
    assert denied.value.code == 401
    denied.value.close()
    with pytest.raises(ValueError, match="PMS_PROBE_REDIRECT_REFUSED"):
        status_publisher._http_state(
            origin + "/healthz/", b'{"status":"ok"}', 2, ca_file=str(ca)
        )
    with pytest.raises(urllib.error.URLError) as untrusted:
        status_publisher._http_state(
            origin + "/healthz", b'{"status":"ok"}', 2, ca_file=""
        )
    assert isinstance(untrusted.value.reason, ssl.SSLCertVerificationError)
    context = ssl.create_default_context(cafile=str(ca))
    port = int(origin.rsplit(":", 1)[1])
    with (
        socket.create_connection(("127.0.0.1", port), timeout=2) as connection,
        pytest.raises(ssl.SSLCertVerificationError),
    ):
        context.wrap_socket(connection, server_hostname="different.example")


@pytest.mark.parametrize(
    ("url", "ca"),
    [
        ("file:///unavailable", None),
        ("https://localhost/healthz", None),
        ("http://localhost/healthz", "/ca"),
    ],
)
def test_probe_transport_refuses_unselected_scheme(url: str, ca: str | None) -> None:
    with pytest.raises(ValueError, match="PMS_PROBE_SCHEME_INVALID"):
        status_publisher._http_state(url, b"unused", 1, ca_file=ca)


def test_probes_refuse_missing_https_inputs_without_private_dns_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_PMS_ENVIRONMENT", "production")
    with pytest.raises(ValueError, match="PMS_PROBE_HTTPS_REQUIRED"):
        status_publisher._probe_state("API", "/readyz", b'{"status":"ready"}', 2)
    monkeypatch.setenv(
        status_publisher.PREFIX + "API_PROBE_URL", "http://pms.example/readyz"
    )
    monkeypatch.setenv(status_publisher.PREFIX + "API_PROBE_CA_FILE", "/missing")
    with pytest.raises(ValueError, match="PMS_OPERATOR_HTTPS_ORIGIN_REQUIRED"):
        status_publisher._probe_state("API", "/readyz", b'{"status":"ready"}', 2)


def test_render_preserves_remote_write_rules_and_replay_refuses_address_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = Path(__file__).resolve().parents[1]
    output = tmp_path / "rendered"
    arguments = [
        "pms-network",
        "--api-url",
        "https://pms-api.example:18443",
        "--observability",
        str(root / "observability"),
        "--output",
        str(output),
    ]
    monkeypatch.setattr(sys, "argv", arguments)
    transport.main()
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in output.iterdir()}
    transport.main()
    assert {
        p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in output.iterdir()
    } == before
    original = (root / "observability/prometheus.yml").read_text()
    rendered = (output / "prometheus.yml").read_text()
    assert (
        original.split("remote_write:\n", 1)[1]
        == rendered.split("remote_write:\n", 1)[1]
    )
    assert "rules.yml" in rendered and "https" in rendered
    assert "proxy_ssl_verify on;" in (output / "api-proxy.conf").read_text()
    monkeypatch.setattr(
        sys,
        "argv",
        [v.replace("pms-api.example", "different.example") for v in arguments],
    )
    with pytest.raises(ValueError, match="PMS_OPERATOR_CONFIGURATION_CHANGED"):
        transport.main()
    assert {
        p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in output.iterdir()
    } == before
