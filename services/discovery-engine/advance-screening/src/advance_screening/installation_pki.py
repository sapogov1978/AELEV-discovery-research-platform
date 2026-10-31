"""Installation-only credential issuance; never mount issuers into worker roles."""

from __future__ import annotations

import ipaddress
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .installation_files import atomic as atomic


def key_bytes(key: rsa.RSAPrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def certificate_bytes(certificate: x509.Certificate) -> bytes:
    return certificate.public_bytes(serialization.Encoding.PEM)


def authority(root: Path, installation_id: str) -> None:
    """Create only a new private compute-channel CA, not a provider CA."""
    key_path, cert_path = root / "ca.key", root / "ca.crt"
    if key_path.is_file() and not cert_path.exists():
        # The key was durable before interruption; finish that same identity.
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ValueError("ASC_INSTALL_ISSUER_KEY_INVALID")
    elif key_path.exists() and cert_path.exists():
        existing, _ = issuer(root)
        names = existing.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        if len(names) != 1 or names[0].value != "advance-screening/" + installation_id:
            raise ValueError("ASC_INSTALL_ISSUER_OWNER_MISMATCH")
        return
    elif cert_path.exists():
        raise ValueError("ASC_INSTALL_PARTIAL_ISSUER_INVALID")
    else:
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        atomic(key_path, key_bytes(key))
    name = x509.Name(
        [
            x509.NameAttribute(
                NameOID.COMMON_NAME, "advance-screening/" + installation_id
            )
        ]
    )
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    atomic(cert_path, certificate_bytes(certificate), 0o644)


def issuer(root: Path) -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
    paths = [root / name for name in ("ca.crt", "ca.key")]
    if any(path.is_symlink() or not path.is_file() for path in paths):
        raise ValueError("ASC_INSTALL_ISSUER_INVALID")
    certificate = x509.load_pem_x509_certificate(paths[0].read_bytes())
    key = serialization.load_pem_private_key(paths[1].read_bytes(), password=None)
    public = certificate.public_key()
    now = datetime.now(UTC)
    if (
        not isinstance(key, rsa.RSAPrivateKey)
        or not isinstance(public, rsa.RSAPublicKey)
        or not certificate.extensions.get_extension_for_class(
            x509.BasicConstraints
        ).value.ca
        or not certificate.not_valid_before_utc <= now < certificate.not_valid_after_utc
        or key.public_key().public_numbers() != public.public_numbers()
    ):
        raise ValueError("ASC_INSTALL_ISSUER_INVALID")
    return certificate, key


def request(key: rsa.RSAPrivateKey, name: str) -> bytes:
    return (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )


def leaf(
    destination: Path,
    root: Path,
    *,
    name: str,
    uri: str,
    server_name: str | None = None,
) -> None:
    """Resume a partial leaf without replacing its private key."""
    key_path, cert_path = destination / (name + ".key"), destination / (name + ".crt")
    if key_path.is_symlink() or cert_path.is_symlink():
        raise ValueError("ASC_INSTALL_LEAF_SYMLINK")
    if key_path.exists():
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ValueError("ASC_INSTALL_LEAF_KEY_INVALID")
    else:
        if cert_path.exists():
            raise ValueError("ASC_INSTALL_PARTIAL_LEAF_INVALID")
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        atomic(key_path, key_bytes(key))
    if cert_path.exists():
        certificate = x509.load_pem_x509_certificate(cert_path.read_bytes())
        expected = key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        actual = certificate.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        parent, _ = issuer(root)
        names = certificate.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        ).value
        if (
            actual != expected
            or names.get_values_for_type(x509.UniformResourceIdentifier) != [uri]
            or certificate.issuer != parent.subject
            or certificate.not_valid_after_utc <= datetime.now(UTC)
        ):
            raise ValueError("ASC_INSTALL_EXISTING_LEAF_INVALID")
        certificate.verify_directly_issued_by(parent)
        return
    atomic(
        cert_path,
        sign_request(
            request(key, name), root, common_name=name, uri=uri, server_name=server_name
        ),
        0o644,
    )


def sign_request(
    raw: bytes,
    root: Path,
    *,
    common_name: str,
    uri: str,
    server_name: str | None = None,
) -> bytes:
    """Ignore CSR extensions: the operator-approved scope is the only authority."""
    if len(raw) > 16384:
        raise ValueError("ASC_INSTALL_CSR_TOO_LARGE")
    csr = x509.load_pem_x509_csr(raw)
    public_key = csr.public_key()
    if (
        not csr.is_signature_valid
        or not isinstance(public_key, rsa.RSAPublicKey)
        or public_key.key_size < 2048
    ):
        raise ValueError("ASC_INSTALL_CSR_INVALID")
    parent, key = issuer(root)
    now = datetime.now(UTC)
    names: list[x509.GeneralName] = [x509.UniformResourceIdentifier(uri)]
    if server_name:
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(server_name)))
        except ValueError:
            names.append(x509.DNSName(server_name.encode("idna").decode("ascii")))
    purpose = (
        ExtendedKeyUsageOID.SERVER_AUTH
        if server_name
        else ExtendedKeyUsageOID.CLIENT_AUTH
    )
    certificate = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)]))
        .issuer_name(parent.subject)
        .public_key(public_key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(min(now + timedelta(days=30), parent.not_valid_after_utc))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(True, False, True, False, False, False, False, False, False),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(public_key), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()),
            critical=False,
        )
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .add_extension(x509.ExtendedKeyUsage([purpose]), critical=False)
        .sign(key, hashes.SHA256())
    )
    return certificate_bytes(certificate)
