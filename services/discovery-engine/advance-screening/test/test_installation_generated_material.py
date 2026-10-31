"""Archive generated staging before replacement; never repair completed drift."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from test_installation_existing_preparation import setup

from advance_screening import installation_material as material
from advance_screening.installation_generated_material import ROLE, stage
from advance_screening.json_codec import encode


def payload(installation: str, files: dict[str, bytes]) -> dict[str, Any]:
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": installation,
        "role": ROLE,
        "files": {name: base64.b64encode(raw).decode() for name, raw in files.items()},
    }


def test_unused_generated_files_are_archived_and_updated_once(tmp_path: Path) -> None:
    preparation, engine, _ = setup(tmp_path)
    name = preparation.docker.volume(ROLE)
    previous = payload(
        preparation.plan.installation_id,
        {name: b"previous generated contents" for name in material.FILES[ROLE]},
    )
    material.seed(engine.root / name, previous)
    with preparation.journal.exclusive():
        preparation.run()
    archive = preparation.journal.root / "generated-originals" / ROLE
    raw = (archive / "previous.json").read_bytes()
    assert json.loads(raw) == previous
    binding = json.loads((archive / "binding.json").read_bytes())
    assert binding["previous_sha256"] == hashlib.sha256(raw).hexdigest()
    assert (
        material.verified_files(
            engine.root / name, ROLE, preparation.plan.installation_id
        )
        == preparation.bundles[ROLE]
    )
    count = len(engine.commands)
    with preparation.journal.exclusive():
        preparation.run()
    assert (archive / "previous.json").read_bytes() == raw
    assert not any(
        "seed" in args or "snapshot-observation" in args
        for args in engine.commands[count:]
    )


@pytest.mark.parametrize("defect", ["consumer", "changed", "foreign", "unknown"])
def test_unsafe_staging_is_never_replaced(tmp_path: Path, defect: str) -> None:
    preparation, engine, _ = setup(tmp_path)
    name = preparation.docker.volume(ROLE)
    root = engine.root / name
    previous = payload(
        preparation.plan.installation_id,
        {name: b"previous generated contents" for name in material.FILES[ROLE]},
    )
    material.seed(root, previous)
    if defect == "consumer":
        engine.consumers[name] = ["d" * 64]
    elif defect == "changed":
        (root / "rules.yml").write_bytes(b"external unsealed change")
    elif defect == "foreign":
        marker = json.loads((root / ".asc-material.json").read_bytes())
        marker["installation_id"] = "173d90f7-0918-4255-a645-3762be298287"
        (root / ".asc-material.json").write_bytes(encode(marker))
    else:
        (root / "unexpected").write_bytes(b"not generated")
    before = {path.name: path.read_bytes() for path in root.iterdir()}
    with preparation.journal.exclusive(), pytest.raises(ValueError):
        preparation.run()
    assert before == {path.name: path.read_bytes() for path in root.iterdir()}
    assert not any("--replace" in args for args in engine.commands)


def test_lost_replacement_ack_reuses_the_saved_original(tmp_path: Path) -> None:
    preparation, engine, _ = setup(tmp_path)
    name = preparation.docker.volume(ROLE)
    previous = payload(
        preparation.plan.installation_id,
        {name: b"previous generated contents" for name in material.FILES[ROLE]},
    )
    material.seed(engine.root / name, previous)
    wanted = encode(
        payload(preparation.plan.installation_id, preparation.bundles[ROLE])
    )
    engine.lost_ack = True
    with pytest.raises(ValueError, match="DOCKER_OPERATION_FAILED"):
        stage(
            preparation.docker,
            preparation.journal.root,
            preparation.helper_image,
            wanted,
        )
    archive = preparation.journal.root / "generated-originals" / ROLE
    before = {path.name: path.read_bytes() for path in archive.iterdir()}
    stage(
        preparation.docker, preparation.journal.root, preparation.helper_image, wanted
    )
    assert before == {path.name: path.read_bytes() for path in archive.iterdir()}
    assert sum("snapshot-observation" in args for args in engine.commands) == 1


def test_completed_configuration_drift_is_not_repaired(tmp_path: Path) -> None:
    preparation, engine, _ = setup(tmp_path)
    with preparation.journal.exclusive():
        preparation.run()
    root = engine.root / preparation.docker.resource_name(ROLE)
    (root / "rules.yml").write_bytes(b"unsealed change after completion")
    count = len(engine.commands)
    with preparation.journal.exclusive(), pytest.raises(
        ValueError, match="RESOURCE_CHANGED"
    ):
        preparation.run()
    assert not any("--replace" in args for args in engine.commands[count:])
    assert (root / "rules.yml").read_bytes() == b"unsealed change after completion"


def test_identical_generated_files_in_use_are_only_verified(tmp_path: Path) -> None:
    preparation, engine, _ = setup(tmp_path)
    name = preparation.docker.volume(ROLE)
    material.seed(
        engine.root / name,
        payload(preparation.plan.installation_id, preparation.bundles[ROLE]),
    )
    engine.consumers[name] = ["d" * 64]
    with preparation.journal.exclusive():
        preparation.run()
    assert not any(
        "--replace" in args or "snapshot-observation" in args
        for args in engine.commands
    )


@pytest.mark.parametrize("defect", ["archive", "target", "symlink", "driver"])
def test_saved_original_and_target_binding_are_not_repaired(
    tmp_path: Path, defect: str
) -> None:
    preparation, engine, _ = setup(tmp_path)
    name = preparation.docker.volume(ROLE)
    material.seed(
        engine.root / name,
        payload(
            preparation.plan.installation_id,
            {name: b"previous generated contents" for name in material.FILES[ROLE]},
        ),
    )
    wanted = encode(
        payload(preparation.plan.installation_id, preparation.bundles[ROLE])
    )
    stage(
        preparation.docker, preparation.journal.root, preparation.helper_image, wanted
    )
    archive = preparation.journal.root / "generated-originals" / ROLE
    if defect == "archive":
        (archive / "previous.json").write_bytes(b"changed original")
    elif defect == "target":
        changed = dict(preparation.bundles[ROLE])
        changed["rules.yml"] += b"\n"
        wanted = encode(payload(preparation.plan.installation_id, changed))
    elif defect == "symlink":
        previous = archive / "previous.json"
        previous.rename(archive / "retained.json")
        previous.symlink_to(archive / "retained.json")
    else:
        engine.volumes[name]["Options"] = {"device": "foreign"}
    count = len(engine.commands)
    with pytest.raises((ValueError, OSError)):
        stage(
            preparation.docker,
            preparation.journal.root,
            preparation.helper_image,
            wanted,
        )
    assert not any("--replace" in args for args in engine.commands[count:])


def test_interrupted_public_seed_reuses_original_and_pending_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    preparation, engine, _ = setup(tmp_path)
    name = preparation.docker.volume(ROLE)
    root = engine.root / name
    previous = payload(
        preparation.plan.installation_id,
        {name: b"previous generated contents" for name in material.FILES[ROLE]},
    )
    material.seed(root, previous)
    wanted = encode(
        payload(preparation.plan.installation_id, preparation.bundles[ROLE])
    )
    original = material.atomic

    def interrupt(path: Path, raw: bytes, mode: int = 0o600) -> None:
        if path == root / "rules.yml":
            raise OSError("synthetic interrupted write")
        original(path, raw, mode)

    monkeypatch.setattr(material, "atomic", interrupt)
    with pytest.raises(OSError):
        stage(
            preparation.docker,
            preparation.journal.root,
            preparation.helper_image,
            wanted,
        )
    monkeypatch.setattr(material, "atomic", original)
    stage(
        preparation.docker, preparation.journal.root, preparation.helper_image, wanted
    )
    archive = preparation.journal.root / "generated-originals" / ROLE
    assert json.loads((archive / "previous.json").read_bytes()) == previous
    assert sum("snapshot-observation" in args for args in engine.commands) == 1
    assert (
        material.verified_files(root, ROLE, preparation.plan.installation_id)
        == preparation.bundles[ROLE]
    )


def test_consumer_arriving_after_snapshot_prevents_replacement(tmp_path: Path) -> None:
    preparation, engine, _ = setup(tmp_path)
    name = preparation.docker.volume(ROLE)
    previous = payload(
        preparation.plan.installation_id,
        {name: b"previous generated contents" for name in material.FILES[ROLE]},
    )
    material.seed(engine.root / name, previous)
    original = preparation.docker.volume_consumers
    calls = 0

    def consumers(name: str) -> list[str]:
        nonlocal calls
        calls += 1
        return original(name) if calls == 1 else ["d" * 64]

    preparation.docker.volume_consumers = consumers
    wanted = encode(
        payload(preparation.plan.installation_id, preparation.bundles[ROLE])
    )
    with pytest.raises(ValueError, match="STAGING_IN_USE"):
        stage(
            preparation.docker,
            preparation.journal.root,
            preparation.helper_image,
            wanted,
        )
    assert material.verified_files(
        engine.root / name, ROLE, preparation.plan.installation_id
    ) == {name: b"previous generated contents" for name in material.FILES[ROLE]}
    assert not any("--replace" in args for args in engine.commands)


@pytest.mark.parametrize("role", ["database", "model-release", "ui-public"])
def test_staging_cannot_replace_other_roles(tmp_path: Path, role: str) -> None:
    preparation, engine, _ = setup(tmp_path)
    wrong = payload(preparation.plan.installation_id, preparation.bundles[ROLE])
    wrong["role"] = role
    count = len(engine.commands)
    with pytest.raises(ValueError, match="STAGING_INVALID"):
        stage(
            preparation.docker,
            preparation.journal.root,
            preparation.helper_image,
            encode(wrong),
        )
    assert len(engine.commands) == count
