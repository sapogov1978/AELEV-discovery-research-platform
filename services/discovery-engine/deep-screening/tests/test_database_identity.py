"""Owner volume initialization preserves immutable bindings and renewed leaves."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from test_compute_identity import CLIENT, Authority, authority, leaf
from test_database import URL

from deep_screening import database_identity


@pytest.fixture
def source(tmp_path: Path) -> tuple[Path, Authority]:
    root = tmp_path / "source"
    root.mkdir()
    ca = authority()
    cert, key, _ = leaf(ca, [CLIENT])
    for name, content in {
        "url": URL.encode(),
        "ca.crt": ca.certificate.public_bytes(serialization.Encoding.PEM),
        "client.crt": cert,
        "client.key": key,
    }.items():
        (root / name).write_bytes(content)
    return root, ca


@pytest.fixture(autouse=True)
def host_ownership(monkeypatch: pytest.MonkeyPatch) -> None:
    def chown(_path: Path, uid: int, gid: int) -> None:
        assert uid == gid == 10001

    monkeypatch.setattr(database_identity.os, "chown", chown)


def test_first_delivery_and_repeat_preserve_material(
    source: tuple[Path, Authority], tmp_path: Path
) -> None:
    root, _ = source
    target = tmp_path / "target"
    assert database_identity.prepare(root, target)["state"] == "PREPARED"
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in target.iterdir()}
    assert target.stat().st_mode & 0o777 == 0o700
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in target.iterdir())
    assert database_identity.prepare(root, target)["state"] == "PRESERVED"
    assert {
        p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in target.iterdir()
    } == before


def test_renewed_leaf_is_preserved_with_same_key_and_bindings(
    source: tuple[Path, Authority], tmp_path: Path
) -> None:
    root, ca = source
    target = tmp_path / "target"
    database_identity.prepare(root, target)
    original = x509.load_pem_x509_certificate((root / "client.crt").read_bytes())
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(original.subject)
        .issuer_name(original.issuer)
        .public_key(original.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=2))
    )
    for extension in original.extensions:
        builder = builder.add_extension(extension.value, extension.critical)
    renewed = builder.sign(ca.key, hashes.SHA256()).public_bytes(
        serialization.Encoding.PEM
    )
    (target / "client.crt").write_bytes(renewed)
    assert database_identity.prepare(root, target)["state"] == "PRESERVED"
    assert (target / "client.crt").read_bytes() == renewed


def test_partial_or_foreign_volume_is_never_adopted(
    source: tuple[Path, Authority], tmp_path: Path
) -> None:
    root, _ = source
    target = tmp_path / "target"
    target.mkdir()
    (target / "url").write_bytes(b"retained foreign material")
    with pytest.raises(ValueError, match="FOREIGN_OR_PARTIAL"):
        database_identity.prepare(root, target)
    assert (target / "url").read_bytes() == b"retained foreign material"


def test_changed_binding_never_overwrites_current_delivery(
    source: tuple[Path, Authority], tmp_path: Path
) -> None:
    root, _ = source
    target = tmp_path / "target"
    database_identity.prepare(root, target)
    before = (target / "url").read_bytes()
    (root / "url").write_text(URL.replace("synthetic", "different-synthetic"))
    with pytest.raises(ValueError, match="BINDING_CHANGED"):
        database_identity.prepare(root, target)
    assert (target / "url").read_bytes() == before


def test_symlink_source_is_rejected(
    source: tuple[Path, Authority], tmp_path: Path
) -> None:
    root, _ = source
    key = root / "client.key"
    key.rename(root / "real-key")
    key.symlink_to(root / "real-key")
    with pytest.raises(ValueError, match="REGULAR_FILES_REQUIRED"):
        database_identity.prepare(root, tmp_path / "target")
