"""Owner bootstrap delivery must preserve private keys, renewal and partial targets."""

from __future__ import annotations

import importlib.util
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from unittest import mock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


@pytest.fixture
def subject(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    filename = (
        Path(__file__).resolve().parents[1] / "deployment/prepare_operator_identity.py"
    )
    spec = importlib.util.spec_from_file_location("owner_operator_identity", filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for purpose in module.USERS:
        monkeypatch.setitem(module.USERS, purpose, (os.getuid(), os.getgid()))
    return module


def pair(
    root: Path, *, key=None, name="operator.test", expired=False, ca=False, client=False
):
    root.mkdir(exist_ok=True, mode=0o700)
    key = key or ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=2))
        .not_valid_after(
            now - timedelta(days=1) if expired else now + timedelta(days=2)
        )
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False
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
        .sign(key, hashes.SHA256())
    )
    (root / "server.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (root / "server.key").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    for path in root.iterdir():
        path.chmod(0o600)
    return key


def snapshot(root: Path):
    return {
        p.name: (
            p.read_bytes(),
            p.stat().st_mode,
            p.stat().st_ino,
            p.stat().st_mtime_ns,
        )
        for p in root.iterdir()
    }


def test_initialize_and_read_only_repeat(subject, tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    pair(source)
    target.mkdir()
    assert subject.prepare(source, target, "api") == {
        "owner": subject.OWNER,
        "purpose": "api",
        "state": "PREPARED",
    }
    assert target.stat().st_mode & 0o777 == 0o700
    for p in target.iterdir():
        assert p.stat().st_mode & 0o777 == 0o600
    old = snapshot(target)
    assert subject.prepare(source, target, "api")["state"] == "PRESERVED"
    assert snapshot(target) == old


def test_repeat_preserves_renewed_leaf_even_when_initial_leaf_expired(
    subject, tmp_path
):
    source, target = tmp_path / "source", tmp_path / "target"
    key = pair(source)
    target.mkdir()
    subject.prepare(source, target, "api")
    pair(target, key=key)
    pair(source, key=key, expired=True)
    old = snapshot(target)
    assert subject.prepare(source, target, "api")["state"] == "PRESERVED"
    assert snapshot(target) == old


@pytest.mark.parametrize("options", [{"expired": True}, {"ca": True}, {"client": True}])
def test_bad_initial_leaf_has_no_target_effect(subject, tmp_path, options):
    source, target = tmp_path / "source", tmp_path / "target"
    pair(source, **options)
    target.mkdir()
    with pytest.raises(ValueError):
        subject.prepare(source, target, "api")
    assert list(target.iterdir()) == []


def test_key_mismatch_has_no_target_effect(subject, tmp_path):
    source, other, target = tmp_path / "source", tmp_path / "other", tmp_path / "target"
    pair(source)
    pair(other)
    (source / "server.key").write_bytes((other / "server.key").read_bytes())
    target.mkdir()
    with pytest.raises(ValueError, match="KEY_PAIR"):
        subject.prepare(source, target, "api")
    assert list(target.iterdir()) == []


@pytest.mark.parametrize("entry", ["foreign", ".initializing", "server.crt"])
def test_foreign_or_partial_target_is_not_repaired(subject, tmp_path, entry):
    source, target = tmp_path / "source", tmp_path / "target"
    pair(source)
    target.mkdir()
    (target / entry).write_bytes(b"preserve")
    old = snapshot(target)
    with pytest.raises(ValueError, match="PARTIAL"):
        subject.prepare(source, target, "api")
    assert snapshot(target) == old


def test_changed_key_or_scope_never_replaces_installed_pair(subject, tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    pair(source)
    target.mkdir()
    subject.prepare(source, target, "api")
    old = snapshot(target)
    with pytest.raises(ValueError, match="BINDING_CHANGED"):
        subject.prepare(source, target, "ui")
    pair(source)
    with pytest.raises(ValueError, match="BINDING_CHANGED"):
        subject.prepare(source, target, "api")
    assert snapshot(target) == old


@pytest.mark.parametrize("changed", ["mode", "names"])
def test_installed_drift_is_refused_without_repair(subject, tmp_path, changed):
    source, target = tmp_path / "source", tmp_path / "target"
    key = pair(source)
    target.mkdir()
    subject.prepare(source, target, "api")
    if changed == "mode":
        (target / "server.key").chmod(0o640)
    else:
        pair(target, key=key, name="other.test")
    old = snapshot(target)
    with pytest.raises(ValueError):
        subject.prepare(source, target, "api")
    assert snapshot(target) == old


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "extra-key"])
def test_source_scope_and_link_guards_before_target_effects(subject, tmp_path, kind):
    source, target = tmp_path / "source", tmp_path / "target"
    pair(source)
    target.mkdir()
    if kind == "extra-key":
        (source / "issuer.key").write_bytes(b"not accepted")
    else:
        key = source / "server.key"
        other = tmp_path / "private.key"
        key.rename(other)
        if kind == "symlink":
            key.symlink_to(other)
        else:
            os.link(other, key)
    with pytest.raises((ValueError, OSError)):
        subject.prepare(source, target, "api")
    assert list(target.iterdir()) == []


def test_foreign_empty_target_is_not_adopted(subject, tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    pair(source)
    target.mkdir()
    with (
        mock.patch.object(subject.os, "geteuid", return_value=os.geteuid() + 1),
        pytest.raises(ValueError, match="EMPTY_TARGET_OWNER"),
    ):
        subject.prepare(source, target, "api")
    assert list(target.iterdir()) == []


def test_fifo_is_rejected_without_waiting_for_a_writer(subject, tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    pair(source)
    target.mkdir()
    (source / "server.key").unlink()
    os.mkfifo(source / "server.key", 0o600)
    with pytest.raises(ValueError, match="FILE_INVALID"):
        subject.prepare(source, target, "api")
    assert list(target.iterdir()) == []


def test_interrupted_initialization_keeps_reconciliation_barrier(subject, tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    pair(source)
    target.mkdir()
    actual = subject.write

    def interrupted(path, raw, uid, gid):
        if path.name == "server.crt":
            raise OSError("injected fixture interruption")
        actual(path, raw, uid, gid)

    with (
        mock.patch.object(subject, "write", side_effect=interrupted),
        pytest.raises(OSError),
    ):
        subject.prepare(source, target, "api")
    assert (target / ".initializing").is_file()
    old = snapshot(target)
    with pytest.raises(ValueError, match="PARTIAL"):
        subject.prepare(source, target, "api")
    assert snapshot(target) == old
