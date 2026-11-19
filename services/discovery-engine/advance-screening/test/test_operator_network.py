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

from advance_screening import operator_network as transport
from advance_screening import status_publisher
from advance_screening.api import create_app
from advance_screening.auth import OidcAuthenticator
from advance_screening.repository import Repository


@pytest.fixture()
def identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ASC transport test")])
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
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", "production")
    monkeypatch.setenv("AELEV_ASC_API_TLS_CERT_FILE", str(tmp_path / "server.crt"))
    monkeypatch.setenv("AELEV_ASC_API_TLS_KEY_FILE", str(tmp_path / "server.key"))
    return tmp_path


@pytest.mark.parametrize(
    "origin",
    [
        "http://advance.example:8080",
        "https://user:p@advance.example",
        "https://advance.example/api",
        "https://advance.example?x=1",
        "https://advance.example#x",
        "https://advance.example;evil",
        "https://advance.example:0",
        "https://advance.example:99999",
        "https://advance.example\n",
        "https://advance.example/$variable",
        "https://bad_host.example",
        "https://",
    ],
)
def test_routed_origin_rejects_http_credentials_paths_and_config_injection(
    origin: str,
) -> None:
    with pytest.raises(ValueError, match="ASC_OPERATOR_HTTPS_ORIGIN_REQUIRED"):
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
    with pytest.raises(ValueError, match="ASC_OPERATOR_API_DNS_IDENTITY_REQUIRED"):
        transport.render_configuration(
            origin, "https://delivery.example:4318", root / "observability"
        )
    rendered = transport.render_configuration(
        origin,
        "https://delivery.example:4318",
        root / "observability",
        api_server_name="advance-api.example",
    )
    proxy = rendered["api-proxy.conf"].decode()
    assert f"proxy_pass {origin};" in proxy
    assert "proxy_ssl_name advance-api.example;" in proxy
    assert 'server_name: "advance-api.example"' in rendered["prometheus.yml"].decode()


def test_no_tls_downgrade_outside_explicit_local_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AELEV_ASC_API_TLS_CERT_FILE", raising=False)
    monkeypatch.delenv("AELEV_ASC_API_TLS_KEY_FILE", raising=False)
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", "production")
    with pytest.raises(ValueError, match="ASC_API_TLS_REQUIRED"):
        transport.api_tls_files()
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", "local")
    assert transport.api_tls_files() == (None, None)
    monkeypatch.setenv("AELEV_ASC_API_TLS_CERT_FILE", "/missing")
    with pytest.raises(ValueError, match="ASC_API_TLS_REQUIRED"):
        transport.api_tls_files()


def test_server_key_permissions_and_identity_are_enforced(identity: Path) -> None:
    assert transport.api_tls_files() == (
        str(identity / "server.crt"),
        str(identity / "server.key"),
    )
    key = identity / "server.key"
    key.chmod(0o640)
    transport.api_tls_files()
    key.chmod(0o644)
    with pytest.raises(ValueError, match="ASC_API_TLS_KEY_EXPOSED"):
        transport.api_tls_files()
    key.chmod(0o600)
    key.write_text("not a key", encoding="ascii")
    with pytest.raises(ssl.SSLError):
        transport.api_tls_files()


@pytest.fixture()
def https_api(identity: Path) -> Iterator[tuple[str, Path]]:
    # A real API with an unreachable database must keep readiness truthful.
    repository = Repository(
        "postgresql+psycopg://advance@127.0.0.1:1/advance?connect_timeout=1",
        mode="SERVICE",
    )
    app = create_app(
        repository,
        OidcAuthenticator(
            issuer="https://identity.example",
            audience="advance-screening",
            jwks_url="https://identity.example/jwks",
            ca_file=str(identity / "server.crt"),
        ),
        issuer="https://identity.example",
        client_id="advance-screening-swagger",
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
            lifespan="off",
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
        repository.close()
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
    assert "/overview" in document["paths"]
    with pytest.raises(urllib.error.HTTPError) as denied:
        opener.open(origin + "/overview", timeout=2)
    assert denied.value.code == 401
    denied.value.close()
    with pytest.raises(ValueError, match="ASC_PROBE_REDIRECT_REFUSED"):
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
    with pytest.raises(ValueError, match="ASC_PROBE_SCHEME_INVALID"):
        status_publisher._http_state(url, b"unused", 1, ca_file=ca)


def test_probes_refuse_missing_https_inputs_without_private_dns_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", "production")
    with pytest.raises(ValueError, match="ASC_PROBE_HTTPS_REQUIRED"):
        status_publisher._probe_state("API", "/readyz", b'{"status":"ready"}', 2)
    monkeypatch.setenv(
        status_publisher.PREFIX + "API_PROBE_URL", "http://advance.example/readyz"
    )
    monkeypatch.setenv(status_publisher.PREFIX + "API_PROBE_CA_FILE", "/missing")
    with pytest.raises(ValueError, match="ASC_OPERATOR_HTTPS_ORIGIN_REQUIRED"):
        status_publisher._probe_state("API", "/readyz", b'{"status":"ready"}', 2)


def test_render_preserves_sender_durability_and_remote_write() -> None:
    root = Path(__file__).resolve().parents[1]
    files = transport.render_configuration(
        "https://advance-api.example:18443",
        "https://gateway.example:19443",
        root / "observability",
    )
    original = json.loads((root / "observability/sender.local.json").read_text())
    changed = json.loads(files["sender.local.json"])
    for kind, path in {
        "logs": "/v1/logs",
        "traces": "/v1/traces",
        "metrics": "/api/v1/write",
        "otlp_metrics": "/v1/metrics",
    }.items():
        assert changed["destinations"][kind] == "https://gateway.example:19443" + path
    del original["destinations"], changed["destinations"]
    assert changed == original
    before = (root / "observability/prometheus.yml").read_text()
    after = files["prometheus.yml"].decode()
    assert before.split("remote_write:\n")[1] == after.split("remote_write:\n")[1]
    assert "follow_redirects: false" in after and "rules.yml" in after
    assert "proxy_ssl_verify on;" in files["api-proxy.conf"].decode()


def test_renderer_replay_preserves_bytes_and_refuses_delivery_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(__file__).resolve().parents[1]
    output = tmp_path / "rendered"
    arguments = [
        "base-network",
        "--api-url",
        "https://advance-api.example:18443",
        "--delivery-url",
        "https://gateway.example:19443",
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
        sys, "argv", [v.replace("gateway.example", "other.example") for v in arguments]
    )
    with pytest.raises(ValueError, match="ASC_OPERATOR_CONFIGURATION_CHANGED"):
        transport.main()
    assert {
        p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in output.iterdir()
    } == before


def test_changed_sender_template_is_not_silently_rewritten(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    (tmp_path / "prometheus.yml").write_bytes(
        (root / "observability/prometheus.yml").read_bytes()
    )
    config = json.loads((root / "observability/sender.local.json").read_text())
    config["destinations"]["logs"] = "https://different.example/v1/logs"
    (tmp_path / "sender.local.json").write_text(json.dumps(config))
    with pytest.raises(ValueError, match="ASC_OPERATOR_TEMPLATE_CHANGED"):
        transport.render_configuration(
            "https://advance.example", "https://gateway.example", tmp_path
        )


def test_partial_network_observations_never_use_local_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", "local")
    monkeypatch.setenv(
        status_publisher.PREFIX + "API_PROBE_URL", "https://advance.example/readyz"
    )
    monkeypatch.delenv(status_publisher.PREFIX + "API_PROBE_CA_FILE", raising=False)
    monkeypatch.delenv(status_publisher.PREFIX + "UI_PROBE_URL", raising=False)
    monkeypatch.delenv(status_publisher.PREFIX + "UI_PROBE_CA_FILE", raising=False)
    for component, path in (
        ("API", "/readyz"),
        ("MODEL", "/internal/modelz"),
        ("UI", "/healthz"),
    ):
        with pytest.raises(ValueError, match="ASC_PROBE_HTTPS_REQUIRED"):
            status_publisher._probe_state(component, path, b"unused", 1)


def test_limited_nginx_rewrite_order_and_proxy_settings_are_preserved() -> None:
    root = Path(__file__).resolve().parents[1]
    nginx = (root / "ui/nginx.conf").read_text()
    include = "include /etc/aelev/advance-screening-api-proxy.conf;"
    assert nginx.index(include) < nginx.index("rewrite ^/api/")
    assert (
        "set $owner http://advance-screening-api:8080;"
        in (root / "ui/api-proxy.conf").read_text()
    )
    assert "proxy_buffering off;" in nginx and "proxy_read_timeout 10s;" in nginx


def test_model_only_partial_input_also_prohibits_local_api_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AELEV_ASC_ENVIRONMENT", "local")
    for kind in ("API", "MODEL", "UI"):
        for field in ("URL", "CA_FILE"):
            monkeypatch.delenv(
                status_publisher.PREFIX + kind + "_PROBE_" + field, raising=False
            )
    monkeypatch.setenv(
        status_publisher.PREFIX + "MODEL_PROBE_URL",
        "https://advance.example/internal/modelz",
    )
    with pytest.raises(ValueError, match="ASC_PROBE_HTTPS_REQUIRED"):
        status_publisher._probe_state("API", "/readyz", b'{"status":"ready"}', 1)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b'{"owner":"another-owner","state":"ONLINE"}', "UNKNOWN"),
        (b'{"owner":"advance-screening","state":"READY"}', "UNKNOWN"),
        (b'{"owner":"advance-screening","state":"UNKNOWN"}', "UNKNOWN"),
        (b'{"owner":"advance-screening","state":"OFFLINE"}', "OFFLINE"),
        (
            b'{"owner":"advance-screening","state":"ONLINE","padding":"'
            + b"x" * 1024
            + b'"}',
            "UNKNOWN",
        ),
    ],
)
def test_model_observation_retains_owner_state_and_response_limit(
    body: bytes, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def response(
        _url: str, _timeout: int, *, ca_file: str | None = None
    ) -> tuple[int, bytes]:
        assert ca_file == "/trusted-api-ca"
        return 200, body

    monkeypatch.setattr(status_publisher, "_response", response)
    assert (
        status_publisher._model_state(
            "https://advance.example/internal/modelz", 1, ca_file="/trusted-api-ca"
        )
        == expected
    )
