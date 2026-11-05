"""Real PKI and idempotent enrollment; no deployment or GPU claims."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from advance_screening.installation_enrollment import Enrollment
from advance_screening.installation_pki import authority, request


@pytest.fixture
def enrollment(tmp_path: Path) -> Enrollment:
    value = Enrollment(tmp_path)
    value.initialize(
        "own-installation", "https://control.test:18191", "https://gpu.test"
    )
    return value


@pytest.fixture
def csrs() -> tuple[bytes, bytes]:
    first = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    second = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return request(first, "server"), request(second, "agent")


def token(value: Enrollment) -> str:
    return json.loads((value.root / "invitation.json").read_bytes())["token"]


def test_enrollment_is_scoped_and_idempotent(
    enrollment: Enrollment, csrs: tuple[bytes, bytes]
) -> None:
    first = enrollment.enroll(token(enrollment), *csrs)
    assert enrollment.enroll(token(enrollment), *csrs) == first
    server = x509.load_pem_x509_certificate(first["server_certificate"].encode())
    names = server.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert names.get_values_for_type(x509.DNSName) == ["gpu.test"]
    assert names.get_values_for_type(x509.UniformResourceIdentifier) == [
        "spiffe://drp.local/advance-screening/compute/own-installation"
    ]
    assert list(
        server.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    ) == [ExtendedKeyUsageOID.SERVER_AUTH]
    agent = x509.load_pem_x509_certificate(first["agent_certificate"].encode())
    assert list(
        agent.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    ) == [ExtendedKeyUsageOID.CLIENT_AUTH]
    assert not server.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    assert not any("key" in name for name in first)


def test_restart_preserves_token_and_does_not_extend_approval(
    enrollment: Enrollment,
) -> None:
    before = (enrollment.root / "enrollment.json").read_bytes()
    enrollment.initialize(
        "own-installation", "https://control.test:18191", "https://gpu.test"
    )
    assert (enrollment.root / "enrollment.json").read_bytes() == before
    with pytest.raises(ValueError, match="EXISTING_ENROLLMENT_DIFFERS"):
        enrollment.initialize("different", "https://control.test", "https://gpu.test")


def test_enrollment_rejects_other_token_and_reuse_for_another_key(
    enrollment: Enrollment, csrs: tuple[bytes, bytes]
) -> None:
    with pytest.raises(ValueError, match="ENROLLMENT_REJECTED"):
        enrollment.enroll("not-the-invitation", *csrs)
    enrollment.enroll(token(enrollment), *csrs)
    with pytest.raises(ValueError, match="ENROLLMENT_ALREADY_USED"):
        enrollment.enroll(token(enrollment), csrs[1], csrs[0])


def test_expired_enrollment_cannot_be_revived_by_installation_retry(
    enrollment: Enrollment, csrs: tuple[bytes, bytes]
) -> None:
    path = enrollment.root / "enrollment.json"
    state = json.loads(path.read_bytes())
    state["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    path.write_text(json.dumps(state))
    enrollment.initialize(
        "own-installation", "https://control.test:18191", "https://gpu.test"
    )
    with pytest.raises(ValueError, match="ENROLLMENT_EXPIRED"):
        enrollment.enroll(token(enrollment), *csrs)


def test_csr_cannot_request_an_extra_identity_or_ca(
    enrollment: Enrollment, csrs: tuple[bytes, bytes]
) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    raw = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "foreign")]))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("foreign.test")]), critical=False
        )
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )
    receipt = enrollment.enroll(token(enrollment), raw, csrs[1])
    certificate = x509.load_pem_x509_certificate(receipt["server_certificate"].encode())
    assert not certificate.extensions.get_extension_for_class(
        x509.BasicConstraints
    ).value.ca
    assert certificate.extensions.get_extension_for_class(
        x509.SubjectAlternativeName
    ).value.get_values_for_type(x509.DNSName) == ["gpu.test"]


def test_partial_ca_write_finishes_same_key_without_replacing_it(
    tmp_path: Path,
) -> None:
    authority(tmp_path, "own-installation")
    before = (tmp_path / "ca.key").read_bytes()
    (tmp_path / "ca.crt").unlink()
    authority(tmp_path, "own-installation")
    assert (tmp_path / "ca.key").read_bytes() == before
