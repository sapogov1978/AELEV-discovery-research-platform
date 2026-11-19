"""Actual TLS key loading and closed startup; no issuer or network admission claim."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

import discovery_scope.api as api
from discovery_scope.operator_network import api_tls_files


@pytest.fixture
def identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "unit.scope.test")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("unit.scope.test")]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    crt, private = tmp_path / "server.crt", tmp_path / "server.key"
    crt.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    private.chmod(0o600)
    monkeypatch.setenv("AELEV_DSC_API_TLS_CERT_FILE", str(crt))
    monkeypatch.setenv("AELEV_DSC_API_TLS_KEY_FILE", str(private))
    monkeypatch.setenv("AELEV_DSC_ENVIRONMENT", "production")
    return crt, private


def test_valid_owner_key_loads_in_server_context(identity: tuple[Path, Path]) -> None:
    assert api_tls_files() == tuple(map(str, identity))


@pytest.mark.parametrize("mode", [0o640, 0o644, 0o660, 0o666])
def test_api_key_is_not_shared_through_groups_or_world(
    identity: tuple[Path, Path], mode: int
) -> None:
    identity[1].chmod(mode)
    with pytest.raises(ValueError, match="DSC_API_TLS_KEY_EXPOSED"):
        api_tls_files()


def test_tls_symlink_is_rejected(
    identity: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = tmp_path / "linked.key"
    link.symlink_to(identity[1])
    monkeypatch.setenv("AELEV_DSC_API_TLS_KEY_FILE", str(link))
    with pytest.raises(ValueError, match="DSC_API_TLS_REGULAR_FILE_REQUIRED"):
        api_tls_files()


def test_partial_tls_configuration_never_falls_back_to_http(
    identity: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AELEV_DSC_ENVIRONMENT", "local")
    monkeypatch.delenv("AELEV_DSC_API_TLS_CERT_FILE")
    with pytest.raises(ValueError, match="DSC_API_TLS_REQUIRED"):
        api_tls_files()


@pytest.mark.parametrize("environment", ["production", "staging", "", "test"])
def test_tls_missing_fails_before_storage_startup(
    monkeypatch: pytest.MonkeyPatch, environment: str
) -> None:
    monkeypatch.setenv("AELEV_DSC_ENVIRONMENT", environment)
    monkeypatch.delenv("AELEV_DSC_API_TLS_CERT_FILE", raising=False)
    monkeypatch.delenv("AELEV_DSC_API_TLS_KEY_FILE", raising=False)
    repository = Mock(side_effect=AssertionError("must not touch storage"))
    monkeypatch.setattr(api, "Repository", repository)
    with pytest.raises(ValueError, match="DSC_API_TLS_REQUIRED"):
        api.serve()
    repository.assert_not_called()


def test_explicit_local_compatibility(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AELEV_DSC_ENVIRONMENT", "local")
    monkeypatch.delenv("AELEV_DSC_API_TLS_CERT_FILE", raising=False)
    monkeypatch.delenv("AELEV_DSC_API_TLS_KEY_FILE", raising=False)
    assert api_tls_files() == (None, None)
