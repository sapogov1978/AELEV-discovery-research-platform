"""Real native filesystem/PKI checks for the owner-local Kafka handoff."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or os.getuid() != 0,
    reason="requires the native root deployment operator",
)
SCRIPT = Path(__file__).resolve().parents[1] / "deployment/prepare_kafka_identity.py"
spec = importlib.util.spec_from_file_location("pms_kafka_identity", SCRIPT)
assert spec is not None and spec.loader is not None
subject = importlib.util.module_from_spec(spec)
spec.loader.exec_module(subject)


def openssl(*arguments: str) -> None:
    subprocess.run(["openssl", *arguments], check=True, capture_output=True, timeout=30)


@pytest.fixture()
def source(tmp_path: Path) -> Path:
    root = tmp_path / "source"
    root.mkdir()
    openssl(
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-days",
        "2",
        "-subj",
        "/CN=owner-identity-test",
        "-keyout",
        str(root / "client.key"),
        "-out",
        str(root / "client.crt"),
    )
    shutil.copyfile(root / "client.crt", root / "ca.crt")
    return root


def snapshot(root: Path) -> dict[str, tuple[str, int, int, int, int]]:
    return {
        path.name: (
            hashlib.sha256(path.read_bytes()).hexdigest(),
            path.stat().st_mtime_ns,
            path.stat().st_uid,
            path.stat().st_gid,
            path.stat().st_mode,
        )
        for path in root.iterdir()
    }


@pytest.mark.parametrize("purpose", ["runtime", "admin"])
def test_private_identity_and_replay_preserve_bytes_and_metadata(
    source: Path, tmp_path: Path, purpose: str
) -> None:
    target = tmp_path / "target"
    assert subject.prepare(source, target, purpose)["state"] == "PREPARED"
    assert target.stat().st_uid == target.stat().st_gid == 10001
    assert target.stat().st_mode & 0o777 == 0o700
    before = snapshot(target)
    assert all(
        uid == gid == 10001 and mode & 0o777 == 0o600
        for _, _, uid, gid, mode in before.values()
    )
    assert subject.prepare(source, target, purpose)["state"] == "PRESERVED"
    assert snapshot(target) == before


def test_issued_leaf_renewal_is_preserved(source: Path, tmp_path: Path) -> None:
    target = tmp_path / "target"
    subject.prepare(source, target, "runtime")
    renewed = tmp_path / "renewed.crt"
    openssl(
        "req",
        "-new",
        "-x509",
        "-key",
        str(source / "client.key"),
        "-subj",
        "/CN=owner-identity-test",
        "-days",
        "3",
        "-out",
        str(renewed),
    )
    (target / "client.crt").write_bytes(renewed.read_bytes())
    before = snapshot(target)
    assert subject.prepare(source, target, "runtime")["state"] == "PRESERVED"
    assert snapshot(target) == before


@pytest.mark.parametrize("change", ["purpose", "key", "ca", "permissions", "partial"])
def test_changed_or_partial_identity_is_rejected_without_repair(
    source: Path, tmp_path: Path, change: str
) -> None:
    target = tmp_path / "target"
    subject.prepare(source, target, "admin")
    purpose = "admin"
    if change == "purpose":
        purpose = "runtime"
    elif change in {"key", "ca"}:
        (source / ("client.key" if change == "key" else "ca.crt")).write_bytes(
            b"different"
        )
    elif change == "permissions":
        (target / "client.key").chmod(0o640)
    else:
        (target / "foreign").write_bytes(b"unrelated state")
    before = snapshot(target)
    with pytest.raises(ValueError):
        subject.prepare(source, target, purpose)
    assert snapshot(target) == before


@pytest.mark.parametrize("link", ["symlink", "hardlink"])
def test_source_links_are_rejected_before_target_files(
    source: Path, tmp_path: Path, link: str
) -> None:
    key = source / "client.key"
    backup = tmp_path / "key"
    key.rename(backup)
    if link == "symlink":
        key.symlink_to(backup)
    else:
        os.link(backup, key)
    target = tmp_path / "target"
    with pytest.raises((OSError, ValueError)):
        subject.prepare(source, target, "admin")
    assert not target.exists()


def test_broken_pair_creates_no_credential_files(source: Path, tmp_path: Path) -> None:
    (source / "client.crt").write_bytes(b"invalid certificate")
    target = tmp_path / "target"
    with pytest.raises(ValueError, match="TLS_INVALID"):
        subject.prepare(source, target, "admin")
    assert not list(target.iterdir())


def test_foreign_target_is_preserved(source: Path, tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.mkdir()
    (target / "foreign").write_bytes(b"unrelated")
    before = snapshot(target)
    with pytest.raises(ValueError, match="FOREIGN_OR_PARTIAL"):
        subject.prepare(source, target, "admin")
    assert snapshot(target) == before


def test_ambiguous_purpose_is_rejected_before_target(
    source: Path, tmp_path: Path
) -> None:
    target = tmp_path / "target"
    with pytest.raises(ValueError, match="PURPOSE_INVALID"):
        subject.prepare(source, target, "combined")
    assert not target.exists()
