"""The installation probe validates real PEM locally, never claims peer TLS."""

from __future__ import annotations

import hashlib
import json
import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import test_spire_identity as source
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from test_spire_identity import authority as authority_fixture

from advance_screening.installation_identity_check import verify

REGISTERED_AUTHORITY = authority_fixture
INSTALLATION = "75c2e784-dccd-47af-aeb7-cf5f8c627f65"


@pytest.fixture
def svid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> tuple[Path, dict[str, Any]]:
    monkeypatch.setattr(source, "INSTALLATION", INSTALLATION)
    authority = request.getfixturevalue("authority_fixture")
    return tmp_path, source.material(tmp_path, "control", authority)


def test_real_certificate_and_key_are_checked_without_binding_a_listener(
    svid: tuple[Path, dict[str, Any]],
) -> None:
    result = verify(svid[0], INSTALLATION, source.TRUST, "test", "control")
    assert result["identity_ready"] is True
    assert result["peer_connection_verified"] is False
    assert "generation" not in result and "tls" not in result


@pytest.mark.parametrize(
    "change", ["stale", "identity", "environment", "hash", "boolean-version"]
)
def test_invalid_delivered_generation_is_not_ready(
    svid: tuple[Path, dict[str, Any]], change: str
) -> None:
    root, value = svid
    if change == "stale":
        value["updated_at"] = (datetime.now(UTC) - timedelta(seconds=21)).isoformat()
    elif change == "identity":
        value["spiffe_id"] = "spiffe://other.invalid/other"
    elif change == "environment":
        value["environment"] = "production"
    elif change == "hash":
        value["tls_sha256"] = "0" * 64
    else:
        value["schema_version"] = True
    (root / "current.json").write_text(json.dumps(value))
    with pytest.raises(ValueError):
        verify(root, INSTALLATION, source.TRUST, "test", "control")


def test_matching_metadata_cannot_hide_a_private_key_mismatch(
    svid: tuple[Path, dict[str, Any]],
) -> None:
    root, value = svid
    path = root / "generations" / value["generation"] / "tls.pem"
    certificates = x509.load_pem_x509_certificates(path.read_bytes())
    pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    pem += b"".join(c.public_bytes(serialization.Encoding.PEM) for c in certificates)
    path.write_bytes(pem)
    value["tls_sha256"] = hashlib.sha256(pem).hexdigest()
    (root / "current.json").write_text(json.dumps(value))
    with pytest.raises(ssl.SSLError):
        verify(root, INSTALLATION, source.TRUST, "test", "control")
