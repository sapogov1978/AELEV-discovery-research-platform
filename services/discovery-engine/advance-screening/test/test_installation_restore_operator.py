"""The operator grants the restore helper only its fixed two-volume scope."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest
from test_installation_docker import IMAGE, INSTALLATION, Engine, docker

from advance_screening.installation_restore_operator import restore


class RestoreEngine(Engine):
    def __call__(self, arguments: Sequence[str], payload: bytes | None) -> bytes:
        if list(arguments[:2]) == ["image", "inspect"]:
            return json.dumps(
                {
                    "Id": IMAGE,
                    "Config": {"Labels": {"io.aelev.asc.restore-helper": "1"}},
                }
            ).encode()
        value = super().__call__(arguments, payload)
        if arguments[0] == "run":
            return json.dumps(
                {
                    "owner": "advance-screening",
                    "installation_id": INSTALLATION,
                    "restore_verified": True,
                    "runtime_switched": False,
                }
            ).encode()
        return value


def test_missing_or_foreign_backup_is_not_created_or_adopted() -> None:
    engine = RestoreEngine()
    owner = docker(engine)
    with pytest.raises(ValueError, match="FOREIGN_DOCKER_RESOURCE"):
        restore(owner, IMAGE, "test-engine")
    assert not engine.volumes
    assert not any(args[0] == "run" for args in engine.commands)


def test_operator_has_only_exact_own_restore_material_and_no_network() -> None:
    engine = RestoreEngine()
    owner = docker(engine)
    owner.volume("database-backup")
    result = restore(owner, IMAGE, "test-engine")
    assert result["restore_verified"] is True
    commands = [args for args in engine.commands if args[0] == "run"]
    assert len(commands) == 2
    assert all("/var/lib/postgresql/data:size=1m,mode=700" in args for args in commands)
    run = commands[-1]
    assert run[run.index("--network") + 1] == "none"
    assert run[run.index("--memory") + 1] == "512m"
    assert run[run.index("--cpus") + 1] == "1"
    assert run[run.index("--user") + 1] == "10001:10001"
    assert not any("docker.sock" in word or word == "--add-host" for word in run)
    mounts = [run[index + 1] for index, word in enumerate(run) if word == "--mount"]
    assert len(mounts) == 2
    assert mounts[0].endswith("/var/lib/aelev-database-backup,readonly")
    assert mounts[1].endswith("/var/lib/aelev-database-restore")


@pytest.mark.parametrize("modern", [True, False])
def test_generation_requires_supported_helper_and_exact_nested_archive(
    modern: bool,
) -> None:
    generation = "b" * 64

    class GenerationEngine(RestoreEngine):
        archive: Any = {"generation_sha256": generation}

        def __call__(self, arguments: Sequence[str], payload: bytes | None) -> bytes:
            raw = super().__call__(arguments, payload)
            if list(arguments[:2]) != ["image", "inspect"] and arguments[0] != "run":
                return raw
            value = json.loads(raw)
            if list(arguments[:2]) == ["image", "inspect"] and modern:
                value["Config"]["Labels"]["io.aelev.asc.database-generation"] = "1"
            elif arguments[0] == "run":
                value["archive"] = self.archive
            return json.dumps(value).encode()

    engine = GenerationEngine()
    owner = docker(engine)
    owner.volume("database-backup")
    if not modern:
        with pytest.raises(ValueError, match="GENERATION_HELPER_REQUIRED"):
            restore(owner, IMAGE, "test-engine", generation=generation)
        assert not any(args[0] == "run" for args in engine.commands)
        return
    assert (
        restore(owner, IMAGE, "test-engine", generation=generation)["archive"]
        == engine.archive
    )
    assert any(
        "--generation" in args and generation in args for args in engine.commands
    )
    engine.archive = "not an archive object"
    with pytest.raises(ValueError, match="RESTORE_RESULT_INVALID"):
        restore(owner, IMAGE, "test-engine", generation=generation)


@pytest.mark.parametrize("modern", [True, False])
def test_preparation_requires_capability_and_exact_backup_source(modern: bool) -> None:
    digest = "b" * 64

    class PreparationEngine(RestoreEngine):
        archive: Any = {"source_sha256": digest}

        def __call__(self, arguments: Sequence[str], payload: bytes | None) -> bytes:
            raw = super().__call__(arguments, payload)
            if list(arguments[:2]) != ["image", "inspect"] and arguments[0] != "run":
                return raw
            value = json.loads(raw)
            if list(arguments[:2]) == ["image", "inspect"] and modern:
                value["Config"]["Labels"]["io.aelev.asc.credential-archives"] = "1"
            elif arguments[0] == "run":
                value["archive"] = self.archive
            return json.dumps(value).encode()

    engine = PreparationEngine()
    owner = docker(engine)
    owner.volume("database-backup")
    if not modern:
        with pytest.raises(ValueError, match="CREDENTIAL_HELPER_REQUIRED"):
            restore(owner, IMAGE, "test-engine", preparation_source=digest)
        assert not any(args[0] == "run" for args in engine.commands)
        return
    assert (
        restore(owner, IMAGE, "test-engine", preparation_source=digest)["archive"]
        == engine.archive
    )
    assert any(
        "--preparation-source" in args and digest in args for args in engine.commands
    )
    engine.archive = {"source_sha256": "c" * 64}
    with pytest.raises(ValueError, match="RESTORE_RESULT_INVALID"):
        restore(owner, IMAGE, "test-engine", preparation_source=digest)
    with pytest.raises(ValueError, match="RESTORE_PROFILE_INVALID"):
        restore(
            owner, IMAGE, "test-engine", generation="a" * 64, preparation_source=digest
        )


@pytest.mark.parametrize("running", [True, False])
def test_observation_timeout_never_removes_the_owned_restore_helper(
    running: bool,
) -> None:
    class DelayedEngine(RestoreEngine):
        def __call__(self, arguments: Sequence[str], payload: bytes | None) -> bytes:
            value = super().__call__(arguments, payload)
            if list(arguments[:2]) == ["container", "inspect"]:
                record = json.loads(value)
                record["State"]["Running"] = running
                return json.dumps(record).encode()
            return value

    engine = DelayedEngine()
    owner = docker(engine)
    backup, target = owner.volume("database-backup"), owner.volume("database-restore")
    engine.timeout = True
    code = "TASK_STILL_RUNNING" if running else "TASK_STATE_UNCONFIRMED"
    with pytest.raises(ValueError, match=code):
        owner.task(
            image_id=IMAGE,
            module="advance_screening.installation_restore",
            volumes=[
                (backup, "database-backup", "/var/lib/aelev-database-backup", True),
                (target, "database-restore", "/var/lib/aelev-database-restore", False),
            ],
        )
    assert len(engine.containers) == 1
    assert not any(args[:2] == ["rm", "--force"] for args in engine.commands)


@pytest.mark.parametrize(
    "change", ["network", "source_write", "extra_volume", "payload"]
)
def test_direct_restore_task_cannot_expand_scope(change: str) -> None:
    engine = RestoreEngine()
    owner = docker(engine)
    backup, target = owner.volume("database-backup"), owner.volume("database-restore")
    volumes = [
        (backup, "database-backup", "/var/lib/aelev-database-backup", True),
        (target, "database-restore", "/var/lib/aelev-database-restore", False),
    ]
    kwargs: dict[str, Any] = {}
    if change == "network":
        kwargs["network_role"] = "access"
    elif change == "source_write":
        volumes[0] = (*volumes[0][:3], False)
    elif change == "extra_volume":
        volumes.append(volumes[-1])
    else:
        kwargs["payload"] = b"not an allowed input"
    with pytest.raises(ValueError, match="RESTORE_SCOPE_INVALID"):
        owner.task(
            image_id=IMAGE,
            module="advance_screening.installation_restore",
            volumes=volumes,
            **kwargs,
        )
    assert not any(args[0] == "run" for args in engine.commands)
