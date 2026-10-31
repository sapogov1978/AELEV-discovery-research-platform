"""File-delivery validation and real hot TLS, using isolated synthetic SVIDs."""

from __future__ import annotations

import hashlib
import json
import ssl
import threading
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from advance_screening import compute_transport, workload_identity
from advance_screening.compute_runtime import ComputeServer
from advance_screening.installation_pki import atomic
from advance_screening.installation_spire import configure, prepare
from advance_screening.model_runtime import ModelUnavailable

TRUST = "test.identity.example"
INSTALLATION = "fixture-installation"


def test_registration_requests_are_owned_exact_and_stable(tmp_path: Path) -> None:
    plan = {
        "owner": "advance-screening",
        "schema_version": 1,
        "identity_source": "spire-file-v1",
        "environment": "test",
        "installation_id": INSTALLATION,
        "trust_domain": TRUST,
        "compute_url": "https://compute.example:18190",
        "operator_actor": "fixture-operator",
        "server_address": "identity.example",
        "server_port": 8081,
    }
    root = tmp_path / "operator"
    prepare(plan, root)
    first = (root / "compute/request.json").read_bytes()
    prepare(plan, root)
    assert (root / "compute/request.json").read_bytes() == first
    compute = json.loads(first)
    control = json.loads((root / "control/request.json").read_bytes())
    assert compute["resource_owner"] == "advance-screening"
    assert compute["spiffe_id"] == workload_identity.identity(
        TRUST, "compute", INSTALLATION
    )
    assert control["spiffe_id"] == workload_identity.identity(
        TRUST, "control", INSTALLATION
    )
    assert compute["operation_id"] != control["operation_id"]
    assert compute["node_id"] != control["node_id"]
    assert compute["dns_names"] == ["compute.example"]
    assert control["dns_names"] == []
    assert not list(root.rglob("*.key"))
    with pytest.raises(ValueError, match="EXISTING_IDENTITY_PRESERVED"):
        prepare({**plan, "compute_url": "https://other.example:18190"}, root)


@pytest.mark.parametrize("trust", ["a..b", "-a.b", "a-.b", "a" * 64])
def test_invalid_trust_domain_is_not_an_identity(trust: str) -> None:
    with pytest.raises(ValueError, match="IDENTITY_INVALID"):
        workload_identity.identity(trust, "control", INSTALLATION)


@pytest.fixture
def authority() -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "Isolated TLS fixture")]
    )
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    return cert, key


def material(
    root: Path,
    role: str,
    authority: tuple[x509.Certificate, ec.EllipticCurvePrivateKey],
    *,
    dns_name: str = "localhost",
    ttl_seconds: int = 300,
) -> dict[str, Any]:
    if type(ttl_seconds) is not int or not 20 <= ttl_seconds <= 3600:
        raise ValueError("FIXTURE_SVID_TTL_INVALID")
    parent, issuer = authority
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Isolated workload")])
    uri = workload_identity.identity(TRUST, role, INSTALLATION)
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(parent.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(seconds=5))
        .not_valid_after(now + timedelta(seconds=ttl_seconds))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.UniformResourceIdentifier(uri), x509.DNSName(dns_name)]
            ),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer.public_key()),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(True, False, False, False, False, False, False, False, False),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage(
                [ExtendedKeyUsageOID.CLIENT_AUTH, ExtendedKeyUsageOID.SERVER_AUTH]
            ),
            critical=False,
        )
        .sign(issuer, hashes.SHA256())
    )
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ) + cert.public_bytes(serialization.Encoding.PEM)
    bundle = parent.public_bytes(serialization.Encoding.PEM)
    generation = hashlib.sha256(pem + bundle).hexdigest()
    value = {
        "owner": "spire-svid-delivery",
        "schema_version": 1,
        "state": "READY",
        "environment": "test",
        "spiffe_id": uri,
        "generation": generation,
        "updated_at": now.isoformat(),
        "expires_at": cert.not_valid_after_utc.isoformat(),
        "tls_sha256": hashlib.sha256(pem).hexdigest(),
        "bundle_sha256": hashlib.sha256(bundle).hexdigest(),
        "serial": str(cert.serial_number),
    }
    atomic(root / "generations" / generation / "tls.pem", pem)
    atomic(root / "generations" / generation / "bundle.pem", bundle)
    atomic(root / "current.json", json.dumps(value).encode())
    return value


def test_fixture_supports_exact_docker_dns_without_disabling_hostname(
    tmp_path: Path,
    authority: tuple[x509.Certificate, ec.EllipticCurvePrivateKey],
) -> None:
    value = material(tmp_path, "compute", authority, dns_name="compute.asc.test")
    path = tmp_path / "generations" / value["generation"] / "tls.pem"
    certificate = x509.load_pem_x509_certificates(path.read_bytes())[0]
    names = certificate.extensions.get_extension_for_class(
        x509.SubjectAlternativeName
    ).value
    assert names.get_values_for_type(x509.DNSName) == ["compute.asc.test"]
    assert names.get_values_for_type(x509.UniformResourceIdentifier) == [
        workload_identity.identity(TRUST, "compute", INSTALLATION)
    ]


def test_long_container_fixture_uses_an_explicit_supported_ttl(
    tmp_path: Path,
    authority: tuple[x509.Certificate, ec.EllipticCurvePrivateKey],
) -> None:
    value = material(tmp_path, "compute", authority, ttl_seconds=1800)
    lifetime = (
        datetime.fromisoformat(value["expires_at"]) - datetime.now(UTC)
    ).total_seconds()
    assert 1790 < lifetime <= 1800


@pytest.mark.parametrize("ttl", [0, 3601, True])
def test_fixture_refuses_unsupported_certificate_lifetimes(
    tmp_path: Path,
    authority: tuple[x509.Certificate, ec.EllipticCurvePrivateKey],
    ttl: Any,
) -> None:
    with pytest.raises(ValueError, match="FIXTURE_SVID_TTL_INVALID"):
        material(tmp_path, "compute", authority, ttl_seconds=ttl)


def test_material_is_exact_fresh_and_scoped(
    tmp_path: Path, authority: tuple[x509.Certificate, ec.EllipticCurvePrivateKey]
) -> None:
    value = material(tmp_path, "control", authority)
    assert (
        workload_identity.read(tmp_path, value["spiffe_id"], "test").generation
        == value["generation"]
    )
    for changed in (
        {"state": "UNAVAILABLE"},
        {"environment": "production"},
        {"updated_at": (datetime.now(UTC) - timedelta(seconds=21)).isoformat()},
        {"generation": "../escape"},
        {"tls_sha256": "0" * 64},
    ):
        atomic(tmp_path / "current.json", json.dumps({**value, **changed}).encode())
        with pytest.raises(ValueError, match="IDENTITY_NOT_READY"):
            workload_identity.read(tmp_path, value["spiffe_id"], "test")


def test_production_descriptor_cannot_fall_back_to_static_credentials(
    tmp_path: Path,
) -> None:
    descriptor = {
        "owner": "advance-screening",
        "installation_id": INSTALLATION,
        "url": "https://localhost:18190",
        "environment": "production",
    }
    with pytest.raises(ModelUnavailable, match="PRODUCTION_SPIRE_REQUIRED"):
        compute_transport.connection(tmp_path, descriptor, 1)


def test_spire_configuration_is_repeatable_but_never_downgrades_existing_installation(
    tmp_path: Path,
) -> None:
    plan = {
        "owner": "advance-screening",
        "schema_version": 1,
        "identity_source": "spire-file-v1",
        "environment": "production",
        "installation_id": INSTALLATION,
        "trust_domain": "production.identity.example",
        "compute_url": "https://gpu.example:18190",
    }
    configure(plan, tmp_path / "control", "control")
    configure(plan, tmp_path / "compute", "compute")
    configure(plan, tmp_path / "control", "control")
    assert not list(tmp_path.rglob("*.key"))
    with pytest.raises(ValueError, match="EXISTING_IDENTITY_PRESERVED"):
        configure(
            {**plan, "trust_domain": "other.identity.example"},
            tmp_path / "control",
            "control",
        )


@pytest.fixture
def facade(
    tmp_path: Path, authority: tuple[x509.Certificate, ec.EllipticCurvePrivateKey]
) -> Generator[tuple[ComputeServer, Path, Path, dict[str, Any]]]:
    server_root = tmp_path / "server-svid"
    material(server_root, "compute", authority)
    client = tmp_path / "client"
    material(client / "svid", "control", authority)
    runtime = tmp_path / "runtime"
    atomic(runtime / "status.json", b'{"owner":"advance-screening","state":"READY"}')
    server = ComputeServer(
        ("127.0.0.1", 0),
        root=runtime,
        installation_id=INSTALLATION,
        backend_port=18189,
        credentials=server_root,
        spire_environment="test",
        trust_domain=TRUST,
    )
    descriptor = {
        "owner": "advance-screening",
        "transport": "https-mtls",
        "installation_id": INSTALLATION,
        "identity_source": "spire-file-v1",
        "environment": "test",
        "trust_domain": TRUST,
        "url": f"https://localhost:{server.server_port}",
    }
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, server_root, client, descriptor
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def request(client: Path, descriptor: dict[str, Any]) -> str:
    connection = compute_transport.connection(client, descriptor, 3)
    try:
        connection.connect()
        socket = connection.sock
        assert isinstance(socket, ssl.SSLSocket)
        raw = socket.getpeercert(binary_form=True)
        assert raw is not None
        peer = x509.load_der_x509_certificate(raw)
        connection.request(
            "GET", "/v1/runtime/status", headers={"X-Aelev-Installation": INSTALLATION}
        )
        response = connection.getresponse()
        assert response.status == 200
        response.read()
        return str(peer.serial_number)
    finally:
        connection.close()


def test_tls_rotates_without_recreating_the_listener(
    facade: tuple[ComputeServer, Path, Path, dict[str, Any]],
    authority: tuple[x509.Certificate, ec.EllipticCurvePrivateKey],
) -> None:
    server, server_root, client, descriptor = facade
    original = request(client, descriptor)
    port = server.server_port
    value = material(server_root, "compute", authority)
    assert request(client, descriptor) == value["serial"] != original
    assert server.server_port == port
    atomic(server_root / "current.json", b'{"state":"UNAVAILABLE"}')
    with pytest.raises(OSError):
        request(client, descriptor)


def test_listener_waits_for_initial_identity_without_a_process_restart(
    tmp_path: Path,
    authority: tuple[x509.Certificate, ec.EllipticCurvePrivateKey],
) -> None:
    server_root = tmp_path / "server-svid"
    client = tmp_path / "client"
    material(client / "svid", "control", authority)
    runtime = tmp_path / "runtime"
    atomic(runtime / "status.json", b'{"owner":"advance-screening","state":"READY"}')
    with ComputeServer(
        ("127.0.0.1", 0),
        root=runtime,
        installation_id=INSTALLATION,
        backend_port=18189,
        credentials=server_root,
        spire_environment="test",
        trust_domain=TRUST,
    ) as server:
        descriptor = {
            "owner": "advance-screening",
            "installation_id": INSTALLATION,
            "identity_source": "spire-file-v1",
            "environment": "test",
            "trust_domain": TRUST,
            "url": f"https://localhost:{server.server_port}",
        }
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with pytest.raises(OSError):
                request(client, descriptor)
            value = material(server_root, "compute", authority)
            assert request(client, descriptor) == value["serial"]
        finally:
            server.shutdown()
            thread.join(timeout=5)
