"""Real certificates and durable owner files; no grant or CA mutation."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from advance_screening import installation_egress_delivery as delivery
from advance_screening import installation_material as material

INSTALLATION = "75c2e784-dccd-47af-aeb7-cf5f8c627f65"
IDENTITY = "spiffe://aelev.local/advance-screening"


def leaf(
    key: Any,
    issuer_key: Any,
    *,
    identity: str = IDENTITY,
    days: int = 7,
    client: bool = True,
) -> bytes:
    now = datetime.now(UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(
            x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fixture-client")])
        )
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fixture-ca")]))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=10))
        .not_valid_after(now + timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([x509.UniformResourceIdentifier(identity)]),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage(
                [
                    (
                        ExtendedKeyUsageOID.CLIENT_AUTH
                        if client
                        else ExtendedKeyUsageOID.SERVER_AUTH
                    )
                ]
            ),
            critical=False,
        )
        .sign(issuer_key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )


@pytest.fixture
def fixture(tmp_path: Path) -> dict[str, Any]:
    issuer_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(
        ec.SECP256R1()
    )
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fixture-ca")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(issuer_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(issuer_key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    old, new = leaf(key, issuer_key, days=2), leaf(key, issuer_key)
    egress, status = tmp_path / "egress", tmp_path / "status"
    egress.mkdir(mode=0o700)
    status.mkdir(mode=0o755)
    material.seed(
        egress,
        delivery.bundle(
            INSTALLATION,
            "egress",
            {"ca.crt": ca, "client.crt": old, "client.key": private},
        ),
    )
    checked = time.time() - 1
    report = {
        "schema_version": 1,
        "checked_at": checked,
        "healthy": True,
        "code": "READY",
        "stage": "READY",
        "certificate_expires_at": x509.load_pem_x509_certificate(
            new
        ).not_valid_after_utc.timestamp(),
        "ca_expires_at": now.timestamp() + 86400 * 30,
        "grant_expires_at": now.timestamp() + 86400 * 7,
    }
    value = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": INSTALLATION,
        "identity": IDENTITY,
        "ca_sha256": hashlib.sha256(ca).hexdigest(),
        "certificate_base64": base64.b64encode(new).decode(),
        "client_status": report,
        "server_status": None,
    }
    return dict(
        value=value,
        egress=egress,
        status=status,
        old=old,
        new=new,
        key=key,
        issuer_key=issuer_key,
        private=private,
        ca=ca,
    )


def run(data: dict[str, Any]) -> dict[str, Any]:
    return delivery.run(data["value"], data["egress"], data["status"])


def test_binding_description_is_public_read_only_and_rotation_stable(
    fixture: dict[str, Any],
) -> None:
    root = fixture["egress"]
    before = {p.name: (p.read_bytes(), p.stat()) for p in root.iterdir()}
    description = delivery.describe(INSTALLATION, root)
    assert description == {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": INSTALLATION,
        "code": "ASC_INSTALL_EGRESS_BINDING_VERIFIED",
        "identity": IDENTITY,
        "ca_sha256": hashlib.sha256(fixture["ca"]).hexdigest(),
    }
    for path in root.iterdir():
        raw, info = before[path.name]
        assert path.read_bytes() == raw
        assert path.stat().st_mtime_ns == info.st_mtime_ns
        assert path.stat().st_ino == info.st_ino
    run(fixture)
    assert delivery.describe(INSTALLATION, root) == description


@pytest.mark.parametrize("case", ["owner", "manifest", "missing", "symlink"])
def test_binding_description_cannot_adopt_unverified_material(
    fixture: dict[str, Any], case: str
) -> None:
    root = fixture["egress"]
    if case == "owner":
        with pytest.raises(ValueError):
            delivery.describe("173d90f7-0918-4255-a645-3762be298287", root)
        return
    path = root / "client.crt"
    if case == "manifest":
        path.write_bytes(fixture["new"])
    else:
        path.unlink()
        if case == "symlink":
            path.symlink_to(root / "ca.crt")
    with pytest.raises((ValueError, OSError)):
        delivery.describe(INSTALLATION, root)


def test_real_leaf_replaces_only_certificate_and_repeats(
    fixture: dict[str, Any],
) -> None:
    value = run(fixture)
    assert (
        value["healthy"] and not value["rights_changed"] and not value["queue_resumed"]
    )
    assert (fixture["egress"] / "client.crt").read_bytes() == fixture["new"]
    assert (fixture["egress"] / "client.key").read_bytes() == fixture["private"]
    assert (fixture["egress"] / "ca.crt").read_bytes() == fixture["ca"]
    assert run(fixture) == value


@pytest.mark.parametrize(
    "case",
    [
        "identity",
        "issuer",
        "key",
        "expired",
        "older",
        "server-usage",
        "expiry-report",
        "trust",
    ],
)
def test_rejected_certificate_never_changes_runtime(
    fixture: dict[str, Any], case: str
) -> None:
    data = fixture
    if case == "trust":
        data["value"]["ca_sha256"] = "0" * 64
    elif case == "expiry-report":
        data["value"]["client_status"]["certificate_expires_at"] += 100
    else:
        key = ec.generate_private_key(ec.SECP256R1()) if case == "key" else data["key"]
        issuer = (
            ec.generate_private_key(ec.SECP256R1())
            if case == "issuer"
            else data["issuer_key"]
        )
        raw = leaf(
            key,
            issuer,
            identity=IDENTITY + "/other" if case == "identity" else IDENTITY,
            days=-1 if case == "expired" else 1 if case == "older" else 7,
            client=case != "server-usage",
        )
        data["value"]["certificate_base64"] = base64.b64encode(raw).decode()
    with pytest.raises(ValueError):
        run(data)
    assert (data["egress"] / "client.crt").read_bytes() == data["old"]
    assert not (data["status"] / "status.json").exists()


def test_failed_provider_delivers_negative_status_without_rotating(
    fixture: dict[str, Any],
) -> None:
    fixture["value"]["certificate_base64"] = None
    fixture["value"]["client_status"].update(healthy=False, code="APPROVAL_REVOKED")
    assert not run(fixture)["healthy"]
    assert (fixture["egress"] / "client.crt").read_bytes() == fixture["old"]
    assert (
        json.loads((fixture["status"] / "status.json").read_bytes())["code"]
        == "APPROVAL_REVOKED"
    )


def test_failure_with_a_certificate_cannot_rotate(fixture: dict[str, Any]) -> None:
    fixture["value"]["client_status"]["healthy"] = False
    with pytest.raises(ValueError, match="FAILURE_CANNOT_ROTATE"):
        run(fixture)


def test_report_replay_cannot_restore_a_previous_success(
    fixture: dict[str, Any],
) -> None:
    run(fixture)
    fixture["value"]["client_status"]["checked_at"] -= 1
    with pytest.raises(ValueError, match="REPORT_REPLAYED"):
        run(fixture)


def test_same_input_resumes_after_certificate_atomic_replace(
    fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    original = material.atomic
    lost = [False]

    def atomic(path: Path, raw: bytes, mode: int = 0o600) -> None:
        original(path, raw, mode)
        if path.name == "client.crt" and not lost[0]:
            lost[0] = True
            raise OSError("fixture lost reply")

    monkeypatch.setattr(material, "atomic", atomic)
    with pytest.raises(OSError):
        run(fixture)
    assert not (fixture["status"] / "status.json").exists()
    assert run(fixture)["healthy"]


def test_unknown_status_data_is_preserved_before_certificate_rotation(
    fixture: dict[str, Any],
) -> None:
    (fixture["status"] / "unknown").write_bytes(b"preserve-fixture")
    with pytest.raises(ValueError, match="STATUS_SCOPE_INVALID"):
        run(fixture)
    assert (fixture["egress"] / "client.crt").read_bytes() == fixture["old"]


def test_private_material_cannot_be_adopted_after_external_edit(
    fixture: dict[str, Any],
) -> None:
    (fixture["egress"] / "client.key").write_bytes(b"externally edited fixture")
    with pytest.raises(ValueError):
        run(fixture)
