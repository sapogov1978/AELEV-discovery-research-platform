"""Persistent migration intent, lost acknowledgement and completed-state drift."""

import base64
import copy
import json
from pathlib import Path
from typing import Any

import pytest
from test_installation_inventory import INSTALLATION, fixture

from advance_screening.installation_docker import Docker
from advance_screening.installation_inventory import collect
from advance_screening.installation_journal import Journal
from advance_screening.installation_migration import Migration, stage
from advance_screening.installation_migration_material import REQUIRED
from advance_screening.json_codec import encode

IMAGE = "sha256:" + "f" * 64


class Destination(Docker):
    def __init__(self) -> None:
        original, request, self.records, _ = fixture()
        for record in self.records.values():
            record["Config"]["Env"].append(
                "AELEV_ASC_KAFKA_SECURITY_PROTOCOL=PLAINTEXT"
            )
        del original

        def execute(arguments: Any, payload: bytes | None) -> bytes:
            if arguments[0] == "info":
                return b'{"ID":"engine","OSType":"linux"}'
            if arguments[0] == "container":
                return encode(self.records[arguments[-1]])
            if arguments[0] == "image":
                return encode(
                    {
                        "Config": {
                            "Labels": {
                                "io.aelev.asc.installation-helper": "1",
                                "io.aelev.asc.egress-staging-refresh": "1",
                            }
                        }
                    }
                )
            if arguments[0] == "volume":
                role = arguments[-1].removeprefix("existing-discovery_")
                return encode({"Labels": self.labels(role)})
            raise AssertionError("unexpected operation")

        super().__init__("existing-discovery", INSTALLATION, "engine", executor=execute)
        self.inventory = collect(self, request)
        self.bundles: dict[str, bytes] = {}
        self.tasks: list[str] = []
        self.interrupt = False

    def read_material(
        self, snapshot: dict[str, Any], *, image_id: str, role: str
    ) -> bytes:
        assert snapshot in self.inventory["containers"] and image_id in {
            IMAGE,
            "sha256:" + "e" * 64,
        }
        return encode(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": INSTALLATION,
                "role": role,
                "files": {
                    name: base64.b64encode(("fixture-" + name).encode()).decode()
                    for name in sorted(REQUIRED[role])
                },
            }
        )

    def volume(self, role: str) -> str:
        return self.resource_name(role)

    def task(self, **kwargs: Any) -> bytes:
        if kwargs["module"] == "advance_screening.installation_egress_staging":
            assert json.loads(kwargs["payload"])["role"] == "egress"
            return encode(
                {"ready": True, "code": "ASC_INSTALL_EGRESS_STAGING_VERIFIED"}
            )
        action = kwargs["arguments"][0]
        self.tasks.append(action)
        if action == "initialize":
            return b""
        raw = kwargs["payload"]
        role = json.loads(raw)["role"]
        if action == "seed":
            assert "--replace" not in kwargs["arguments"]
            previous = self.bundles.get(role)
            if previous is not None and previous != raw:
                raise ValueError("ASC_INSTALL_EXISTING_MATERIAL_PRESERVED")
            self.bundles[role] = raw
            if self.interrupt:
                self.interrupt = False
                raise ValueError("ASC_INSTALL_DOCKER_DEADLINE")
            return b""
        assert action == "verify" and kwargs["volumes"][0][-1] is True
        return encode(
            {
                "ready": self.bundles.get(role) == raw,
                "code": (
                    "ASC_INSTALL_MATERIAL_READY"
                    if self.bundles.get(role) == raw
                    else "NOT_READY"
                ),
            }
        )


def run(docker: Destination, root: Path) -> Migration:
    journal = Journal(
        root,
        installation_id=INSTALLATION,
        role="control",
        project=docker.project,
        daemon_id="engine",
        public_plan={
            "owner": "advance-screening",
            "schema_version": 1,
            "inventory": docker.inventory,
            "image": IMAGE,
        },
    )
    migration = Migration(docker, journal, docker.inventory, IMAGE)
    with journal.exclusive():
        migration.run()
    return migration


def test_complete_repeat_only_verifies_and_report_has_no_secret(tmp_path: Path) -> None:
    docker = Destination()
    migration = run(docker, tmp_path)
    report = migration.report.read_bytes()
    history = migration.journal.path.read_bytes()
    assert len(docker.bundles) == 6  # PLAINTEXT does not invent Kafka credentials.
    assert b"fixture-" not in report and b"fixture-" not in history
    assert json.loads(report)["installation_ready"] is False
    count = docker.tasks.count("seed")
    run(docker, tmp_path)
    assert docker.tasks.count("seed") == count
    assert migration.report.read_bytes() == report
    assert migration.journal.path.read_bytes() == history


def test_interrupted_copy_resumes_without_replacing_bytes(tmp_path: Path) -> None:
    docker = Destination()
    docker.interrupt = True
    with pytest.raises(ValueError, match="DEADLINE"):
        run(docker, tmp_path)
    old = copy.deepcopy(docker.bundles)
    run(docker, tmp_path)
    assert all(docker.bundles[key] == value for key, value in old.items())
    history = (tmp_path / "installation-history.jsonl").read_text()
    assert '"UNCONFIRMED"' in history and '"COMPLETE"' in history


def test_missing_completed_destination_is_not_silently_restored(tmp_path: Path) -> None:
    docker = Destination()
    run(docker, tmp_path)
    docker.bundles.pop("database")
    count = docker.tasks.count("seed")
    with pytest.raises(ValueError, match="RESOURCE_CHANGED"):
        run(docker, tmp_path)
    assert docker.tasks.count("seed") == count and "database" not in docker.bundles


def test_changed_predecessor_never_starts_copy(tmp_path: Path) -> None:
    docker = Destination()
    record = next(iter(docker.records.values()))
    record["State"]["StartedAt"] = "changed"
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        run(docker, tmp_path)
    assert docker.tasks == []


def test_changed_report_is_preserved_for_investigation(tmp_path: Path) -> None:
    docker = Destination()
    migration = run(docker, tmp_path)
    migration.report.write_text("{}")
    count = docker.tasks.count("seed")
    with pytest.raises(ValueError, match="RESOURCE_CHANGED"):
        run(docker, tmp_path)
    assert migration.report.read_text() == "{}"
    assert docker.tasks.count("seed") == count


def test_stage_repeat_and_new_helper_preserve_each_revision(tmp_path: Path) -> None:
    docker = Destination()
    root = tmp_path / "operator"
    document = {"inventory": docker.inventory, "helper_image": IMAGE}
    first = stage(document, "engine", root, docker=docker)
    original = {
        p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()
    }
    seeds = docker.tasks.count("seed")
    assert stage(document, "engine", root, docker=docker) == first
    assert docker.tasks.count("seed") == seeds
    second = stage(
        {**document, "helper_image": "sha256:" + "e" * 64},
        "engine",
        root,
        docker=docker,
    )
    assert first["helper_image"] != second["helper_image"]
    assert all((root / p).read_bytes() == raw for p, raw in original.items())
    assert len(list((root / "migration-material").iterdir())) == 2
    assert len(docker.bundles) == 6


def test_old_helper_is_rejected_before_any_credential_copy(
    tmp_path: Path,
) -> None:
    class OldDestination(Destination):
        def __init__(self) -> None:
            super().__init__()
            original = self._execute

            def execute(arguments: Any, payload: bytes | None) -> bytes:
                result = original(arguments, payload)
                if list(arguments[:2]) == ["image", "inspect"]:
                    value = json.loads(result)
                    value["Config"]["Labels"].pop("io.aelev.asc.egress-staging-refresh")
                    return encode(value)
                return result

            self._execute = execute

    docker = OldDestination()
    root = tmp_path / "operator"
    with pytest.raises(ValueError, match="HELPER_PROTOCOL_MISMATCH"):
        stage(
            {"inventory": docker.inventory, "helper_image": IMAGE},
            "engine",
            root,
            docker=docker,
        )
    assert docker.tasks == [] and not root.exists()


def test_stale_stage_does_not_reserve_root_or_copy_material(tmp_path: Path) -> None:
    docker = Destination()
    root = tmp_path / "operator"
    next(iter(docker.records.values()))["State"]["StartedAt"] = "changed"
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        stage(
            {"inventory": docker.inventory, "helper_image": IMAGE},
            "engine",
            root,
            docker=docker,
        )
    assert not root.exists() and docker.tasks == []
