"""Real TLS proves authorization precedes HTTP and fresh delivery is mandatory."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import ssl
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socket import socket
from typing import Any, cast

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from deep_screening.model_connector import ModelConnector, ModelConnectorError

CLIENT = "spiffe://local.aelev/deep-screening/control/fixture"
SERVER = "spiffe://local.aelev/deep-screening/compute/fixture"


@dataclass(frozen=True)
class Authority:
    key: ec.EllipticCurvePrivateKey
    certificate: x509.Certificate


def authority() -> Authority:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "Isolated TLS authority")]
    )
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    return Authority(key, certificate)


def leaf(
    ca: Authority, uris: list[str], *, server: bool = False
) -> tuple[bytes, bytes, x509.Certificate]:
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC).replace(microsecond=0)
    names: list[x509.GeneralName] = [
        x509.UniformResourceIdentifier(uri) for uri in uris
    ]
    if server:
        names += [
            x509.DNSName("localhost"),
            x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        ]
    certificate = (
        x509.CertificateBuilder()
        .subject_name(
            x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Isolated workload")])
        )
        .issuer_name(ca.certificate.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(seconds=30))
        .not_valid_after(now + timedelta(minutes=5))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .add_extension(
            x509.ExtendedKeyUsage(
                [
                    ExtendedKeyUsageOID.SERVER_AUTH
                    if server
                    else ExtendedKeyUsageOID.CLIENT_AUTH
                ]
            ),
            critical=False,
        )
        .sign(ca.key, hashes.SHA256())
    )
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return certificate.public_bytes(serialization.Encoding.PEM), private, certificate


def delivery(root: Path, ca: Authority, *, server_only: bool = False) -> None:
    certificate, private, leaf_value = leaf(ca, [CLIENT], server=server_only)
    trust = ca.certificate.public_bytes(serialization.Encoding.PEM)
    tls = private + certificate
    generation = hashlib.sha256(tls + trust).hexdigest()
    directory = root / "generations" / generation
    directory.mkdir(parents=True, mode=0o700)
    (directory / "tls.pem").write_bytes(tls)
    (directory / "tls.pem").chmod(0o600)
    (directory / "bundle.pem").write_bytes(trust)
    current = {
        "owner": "spire-svid-delivery",
        "schema_version": 1,
        "state": "READY",
        "environment": "local",
        "spiffe_id": CLIENT,
        "generation": generation,
        "updated_at": datetime.now(UTC).isoformat(),
        "expires_at": leaf_value.not_valid_after_utc.isoformat(),
        "serial": str(leaf_value.serial_number),
        "tls_sha256": hashlib.sha256(tls).hexdigest(),
        "bundle_sha256": hashlib.sha256(trust).hexdigest(),
    }
    (root / "current.json").write_text(json.dumps(current))


def server_context(root: Path, ca: Authority, uris: list[str]) -> ssl.SSLContext:
    root.mkdir()
    certificate, key, _ = leaf(ca, uris, server=True)
    (root / "server.crt").write_bytes(certificate)
    (root / "server.key").write_bytes(key)
    (root / "server.key").chmod(0o600)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(root / "server.crt", root / "server.key")
    context.load_verify_locations(
        cadata=ca.certificate.public_bytes(serialization.Encoding.PEM).decode()
    )
    return context


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        owner = cast(TLSServer, self.server)
        owner.messages.append(
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "12")
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

    def log_message(self, format: str, *args: object) -> None:
        return


class TLSServer(ThreadingHTTPServer):
    context: ssl.SSLContext

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.messages: list[bytes] = []
        self.completed = threading.Event()

    def get_request(self) -> tuple[socket, Any]:
        raw, address = super().get_request()
        try:
            return self.context.wrap_socket(raw, server_side=True), address
        except OSError:
            raw.close()
            self.completed.set()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.completed.set()


class TransportClient(ModelConnector):
    def exchange(self, body: bytes = b"{}") -> dict[str, Any]:
        return self._request("/v1/infer", body)


@pytest.fixture
def tls_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TransportClient, TLSServer, Path, Authority]]:
    ca = authority()
    root = tmp_path / "client"
    delivery(root, ca)
    (root / "identity.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "environment": "local",
                "delivery": "spire-file-v1",
                "client_spiffe_id": CLIENT,
                "server_spiffe_id": SERVER,
            }
        )
    )
    server = TLSServer()
    server.context = server_context(tmp_path / "server", ca, [SERVER])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv(
        "AELEV_DSS_MODEL_ENDPOINT", f"https://localhost:{server.server_port}"
    )
    monkeypatch.setenv("AELEV_DSS_MODEL_CLIENT_SECRET_ROOT", str(root))
    monkeypatch.setenv("AELEV_DSS_ENVIRONMENT", "local")
    monkeypatch.setenv("AELEV_DSS_MODEL_RELEASE_DIGEST", "sha256:" + "a" * 64)
    client = TransportClient.environment()
    assert isinstance(client, TransportClient)
    try:
        yield client, server, root, ca
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_exact_peer_accepts_one_real_http_request(
    tls_runtime: tuple[TransportClient, TLSServer, Path, Authority],
) -> None:
    client, server, _, _ = tls_runtime
    assert client.exchange() == {"ok": True}
    assert server.messages == [b"{}"]


@pytest.mark.parametrize("uris", [[SERVER + "-other"], [SERVER, SERVER + "-other"]])
def test_ca_trusted_wrong_peer_receives_zero_http_bytes(
    tls_runtime: tuple[TransportClient, TLSServer, Path, Authority], uris: list[str]
) -> None:
    client, server, root, ca = tls_runtime
    server.context = server_context(root.parent / "other-server", ca, uris)
    with pytest.raises(ModelConnectorError, match="PEER_IDENTITY_REJECTED"):
        client.exchange(b'{"must_not_dispatch":true}')
    assert server.completed.wait(3)
    assert server.messages == []


@pytest.mark.parametrize(
    "changed",
    [
        {"state": "UNAVAILABLE"},
        {"schema_version": True},
        {"environment": "test"},
        {"spiffe_id": CLIENT + "-other"},
        {"generation": "../other"},
        {"serial": "0"},
        {"tls_sha256": "0" * 64},
        {"updated_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat()},
        {"updated_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat()},
    ],
)
def test_invalid_delivery_blocks_even_a_cached_context(
    tls_runtime: tuple[TransportClient, TLSServer, Path, Authority],
    changed: dict[str, object],
) -> None:
    client, server, root, _ = tls_runtime
    assert client.exchange() == {"ok": True}
    path = root / "current.json"
    current = json.loads(path.read_text())
    current.update(changed)
    path.write_text(json.dumps(current))
    with pytest.raises(ModelConnectorError, match="CREDENTIALS_UNAVAILABLE"):
        client.exchange()
    assert server.messages == [b"{}"]


@pytest.mark.parametrize("replace_ca", [False, True])
def test_leaf_and_ca_renewal_use_a_fresh_client_context(
    tls_runtime: tuple[TransportClient, TLSServer, Path, Authority], replace_ca: bool
) -> None:
    client, server, root, ca = tls_runtime
    assert client.exchange() == {"ok": True}
    assert client.identity is not None
    before = client.identity.current()[0]
    if replace_ca:
        ca = authority()
        server.context = server_context(root.parent / "renewed-server", ca, [SERVER])
    delivery(root, ca)
    assert client.identity.current()[0] is not before
    assert client.exchange() == {"ok": True}
    assert server.messages == [b"{}", b"{}"]


def test_policy_change_cannot_authorize_another_peer(
    tls_runtime: tuple[TransportClient, TLSServer, Path, Authority],
) -> None:
    client, server, root, _ = tls_runtime
    client.exchange()
    path = root / "identity.json"
    policy = json.loads(path.read_text())
    policy["server_spiffe_id"] = SERVER + "-other"
    path.write_text(json.dumps(policy))
    with pytest.raises(ModelConnectorError, match="CREDENTIALS_UNAVAILABLE"):
        client.exchange()
    assert server.messages == [b"{}"]


def test_removed_trust_root_does_not_reuse_a_cached_context(
    tls_runtime: tuple[TransportClient, TLSServer, Path, Authority],
) -> None:
    client, server, root, _ = tls_runtime
    client.exchange()
    unrelated = authority()
    delivery(root, unrelated)
    assert server.completed.wait(3)
    server.completed.clear()
    with pytest.raises(ModelConnectorError, match="UNREACHABLE"):
        client.exchange()
    assert server.completed.wait(3)
    assert server.messages == [b"{}"]


@pytest.mark.parametrize("damage", ["private-mode", "symlink", "wrong-key"])
def test_invalid_private_material_never_uses_the_cached_key(
    tls_runtime: tuple[TransportClient, TLSServer, Path, Authority], damage: str
) -> None:
    client, server, root, ca = tls_runtime
    client.exchange()
    pointer = root / "current.json"
    metadata = json.loads(pointer.read_text())
    path = root / "generations" / metadata["generation"] / "tls.pem"
    if damage == "private-mode":
        path.chmod(0o640)
    elif damage == "symlink":
        original = root / "original-tls.pem"
        path.rename(original)
        path.symlink_to(original)
    else:
        _, different_key, _ = leaf(ca, [CLIENT])
        chain = b"\n".join(
            re.findall(
                rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----",
                path.read_bytes(),
                re.S,
            )
        )
        path.write_bytes(different_key + chain)
        metadata["tls_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        pointer.write_text(json.dumps(metadata))
    with pytest.raises(ModelConnectorError, match="CREDENTIALS_UNAVAILABLE"):
        client.exchange()
    assert server.messages == [b"{}"]


def test_owned_leaf_requires_client_purpose(
    tls_runtime: tuple[TransportClient, TLSServer, Path, Authority],
) -> None:
    client, server, root, ca = tls_runtime
    client.exchange()
    delivery(root, ca, server_only=True)
    with pytest.raises(ModelConnectorError, match="CREDENTIALS_UNAVAILABLE"):
        client.exchange()
    assert server.messages == [b"{}"]


@pytest.mark.parametrize("environment", ["local", "production"])
def test_explicit_pem_is_a_local_fixture_not_a_production_fallback(
    tls_runtime: tuple[TransportClient, TLSServer, Path, Authority],
    monkeypatch: pytest.MonkeyPatch,
    environment: str,
) -> None:
    _, server, root, _ = tls_runtime
    metadata = json.loads((root / "current.json").read_text())
    directory = root / "generations" / metadata["generation"]
    raw = (directory / "tls.pem").read_bytes()
    key = serialization.load_pem_private_key(raw, password=None)
    certificate = re.search(
        rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", raw, re.S
    )
    assert certificate is not None
    (root / "client.key").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (root / "client.key").chmod(0o600)
    (root / "client.crt").write_bytes(certificate.group(0) + b"\n")
    (root / "ca.crt").write_bytes((directory / "bundle.pem").read_bytes())
    policy = json.loads((root / "identity.json").read_text())
    policy.update(delivery="pem-files-v1", environment=environment)
    (root / "identity.json").write_text(json.dumps(policy))
    monkeypatch.setenv("AELEV_DSS_ENVIRONMENT", environment)
    client = TransportClient.environment()
    assert isinstance(client, TransportClient)
    if environment == "production":
        with pytest.raises(ModelConnectorError, match="CREDENTIALS_UNAVAILABLE"):
            client.exchange()
        assert server.messages == []
    else:
        assert client.exchange() == {"ok": True}
        assert server.messages == [b"{}"]
