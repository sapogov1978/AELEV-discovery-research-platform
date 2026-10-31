"""Interrupted owner-secret delivery, permissions and immutable scope."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from advance_screening import installation_material as material

INSTALLATION = "75c2e784-dccd-47af-aeb7-cf5f8c627f65"


def bundle(files: dict[str, bytes], role: str = "database") -> dict[str, Any]:
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": INSTALLATION,
        "role": role,
        "files": {name: base64.b64encode(raw).decode() for name, raw in files.items()},
    }


def volume(tmp_path: Path) -> Path:
    root = tmp_path / "volume"
    root.mkdir(mode=0o700)
    return root


def test_initial_and_repeat_preserve_exact_private_bytes(tmp_path: Path) -> None:
    root = volume(tmp_path)
    payload = bundle({"url": b"fixture-only", "client.key": b"generated-key-fixture"})
    material.seed(root, payload)
    before = {path.name: path.read_bytes() for path in root.iterdir()}
    material.seed(root, payload)
    assert {path.name: path.read_bytes() for path in root.iterdir()} == before
    assert (root / "client.key").stat().st_mode & 0o777 == 0o600


def test_unknown_nonempty_volume_is_preserved(tmp_path: Path) -> None:
    root = volume(tmp_path)
    (root / "existing").write_bytes(b"existing-owner-material")
    with pytest.raises(ValueError, match="UNKNOWN_MATERIAL"):
        material.seed(root, bundle({"url": b"fixture-only"}))
    assert sorted(path.name for path in root.iterdir()) == ["existing"]


def test_foreign_role_cannot_reuse_a_private_volume(tmp_path: Path) -> None:
    root = volume(tmp_path)
    material.seed(root, bundle({"url": b"fixture-only"}))
    before = (root / ".asc-material.json").read_bytes()
    with pytest.raises(ValueError, match="OWNER_MISMATCH"):
        material.seed(root, bundle({"token": b"fixture-only"}, "grafana"))
    assert (root / ".asc-material.json").read_bytes() == before
    assert not (root / "token").exists()


def test_initial_partial_write_resumes_same_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = volume(tmp_path)
    payload = bundle({"url": b"fixture-only", "client.key": b"generated-key-fixture"})
    atomic = material.atomic

    def interrupted(path: Path, raw: bytes, mode: int = 0o600) -> None:
        if path.name == "client.key":
            raise OSError("simulated power loss")
        atomic(path, raw, mode)

    monkeypatch.setattr(material, "atomic", interrupted)
    with pytest.raises(OSError):
        material.seed(root, payload)
    assert (root / "url").read_bytes() == b"fixture-only"
    assert json.loads((root / ".asc-material.json").read_bytes())["files"] == {}
    monkeypatch.setattr(material, "atomic", atomic)
    material.seed(root, payload)
    assert len(json.loads((root / ".asc-material.json").read_bytes())["files"]) == 2


def test_changed_bytes_need_explicit_replacement(tmp_path: Path) -> None:
    root = volume(tmp_path)
    material.seed(root, bundle({"url": b"previous-fixture"}))
    with pytest.raises(ValueError, match="EXISTING_MATERIAL"):
        material.seed(root, bundle({"url": b"next-fixture"}))
    material.seed(root, bundle({"url": b"next-fixture"}), replace=True)
    assert (root / "url").read_bytes() == b"next-fixture"


def test_unexpected_external_change_is_not_adopted_by_replace(tmp_path: Path) -> None:
    root = volume(tmp_path)
    material.seed(root, bundle({"url": b"previous-fixture"}))
    (root / "url").write_bytes(b"unexpected-external-change")
    with pytest.raises(ValueError, match="MANAGED_MATERIAL_CHANGED"):
        material.seed(root, bundle({"url": b"next-fixture"}), replace=True)
    assert (root / "url").read_bytes() == b"unexpected-external-change"


@pytest.mark.parametrize(
    "name", ["../escape", "nested/private", "/absolute", "client-secret"]
)
def test_filename_scope_is_fixed_before_first_write(tmp_path: Path, name: str) -> None:
    root = volume(tmp_path)
    with pytest.raises(ValueError, match="FILES_INVALID"):
        material.seed(root, bundle({name: b"fixture-only"}))
    assert not list(root.iterdir())


def test_symbolic_link_is_not_followed(tmp_path: Path) -> None:
    root = volume(tmp_path)
    material.seed(root, bundle({"url": b"fixture-only"}))
    external = tmp_path / "external"
    external.write_bytes(b"preserved")
    (root / "url").unlink()
    (root / "url").symlink_to(external)
    with pytest.raises(ValueError, match="MANAGED_MATERIAL_CHANGED"):
        material.seed(root, bundle({"url": b"next"}), replace=True)
    assert external.read_bytes() == b"preserved"


def test_frontend_key_is_group_readable_only_in_its_own_volume(tmp_path: Path) -> None:
    root = volume(tmp_path)
    material.seed(root, bundle({"ui.key": b"generated-key-fixture"}, "frontend-tls"))
    assert (root / "ui.key").stat().st_mode & 0o777 == 0o640
    assert (root / ".asc-material.json").stat().st_mode & 0o777 == 0o600


def test_initializer_never_recursively_changes_nonempty_data(tmp_path: Path) -> None:
    root = volume(tmp_path)
    root.chmod(0o755)
    (root / "retained").write_bytes(b"private")
    with pytest.raises(ValueError, match="NONEMPTY_VOLUME"):
        material.initialize(root, "database", uid=os.getuid(), gid=os.getgid())
    assert root.stat().st_mode & 0o777 == 0o755
    assert (root / "retained").read_bytes() == b"private"


def test_changed_secret_permissions_are_not_silently_accepted(tmp_path: Path) -> None:
    root = volume(tmp_path)
    payload = bundle({"client.key": b"generated-key-fixture"})
    material.seed(root, payload)
    (root / "client.key").chmod(0o644)
    with pytest.raises(ValueError, match="PERMISSIONS_CHANGED"):
        material.seed(root, payload)


@pytest.mark.parametrize(
    "files", [[], {"url": "not-a-digest"}, {"../escape": "a" * 64}]
)
def test_changed_manifest_is_not_repaired(tmp_path: Path, files: Any) -> None:
    root = volume(tmp_path)
    payload = bundle({"url": b"fixture-only"})
    material.seed(root, payload)
    marker = root / ".asc-material.json"
    manifest = json.loads(marker.read_bytes())
    manifest["files"] = files
    marker.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="MANIFEST_INVALID"):
        material.seed(root, payload)


def test_unknown_file_in_managed_volume_is_preserved(tmp_path: Path) -> None:
    root = volume(tmp_path)
    payload = bundle({"url": b"fixture-only"})
    material.seed(root, payload)
    (root / "unknown").write_bytes(b"preserved")
    with pytest.raises(ValueError, match="UNKNOWN_MATERIAL"):
        material.seed(root, payload)
    assert (root / "unknown").read_bytes() == b"preserved"


def test_interrupted_bundle_cannot_be_replaced_by_different_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = volume(tmp_path)
    original = bundle({"url": b"same-fixture", "client.key": b"first-key-fixture"})
    atomic = material.atomic

    def interrupted(path: Path, raw: bytes, mode: int = 0o600) -> None:
        if path.name == "client.key":
            raise OSError("simulated interruption")
        atomic(path, raw, mode)

    monkeypatch.setattr(material, "atomic", interrupted)
    with pytest.raises(OSError):
        material.seed(root, original)
    monkeypatch.setattr(material, "atomic", atomic)
    with pytest.raises(ValueError, match="OPERATION_CHANGED"):
        material.seed(
            root,
            bundle({"url": b"same-fixture", "client.key": b"second-key-fixture"}),
            replace=True,
        )
    assert not (root / "client.key").exists()
    material.seed(root, original)
    assert (root / "client.key").read_bytes() == b"first-key-fixture"


def test_verify_only_never_writes_missing_material(tmp_path: Path) -> None:
    root = volume(tmp_path)
    with pytest.raises(ValueError, match="MATERIAL_NOT_READY"):
        material.seed(root, bundle({"url": b"fixture-only"}), verify_only=True)
    assert not list(root.iterdir())


def test_file_helper_imports_only_the_standard_library() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import advance_screening.installation_material; "
            "assert not {'jsonschema','aelev_contracts','cryptography','sqlalchemy',"
            "'confluent_kafka'} & set(sys.modules)",
        ],
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        },
        check=False,
        capture_output=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr.decode()
