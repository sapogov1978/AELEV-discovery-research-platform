"""Canonical child journals compose without replacing their attempts or proofs."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import time
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, BinaryIO

import pytest
from test_installation_backup import source, success
from test_installation_bindings import fixture, state_fixture
from test_installation_networks import network_fixture
from test_installation_preparation import MaterialEngine
from test_installation_restore import fixture_copy

from advance_screening import installation_backup as db_backup
from advance_screening import installation_docker as transport
from advance_screening import installation_migration as migration
from advance_screening import installation_prepare_cli as configuration
from advance_screening import installation_restore as db_restore
from advance_screening import installation_workflow as workflow
from advance_screening.installation_bindings import ExistingBindings, derive
from advance_screening.installation_docker import Docker
from advance_screening.installation_journal import Journal
from advance_screening.installation_migration_material import REQUIRED
from advance_screening.json_codec import encode


class WorkflowEngine(MaterialEngine):
    """Real journals with fixture Docker transport and PostgreSQL execution."""

    def __init__(self, root: Path, installation: str, project: str) -> None:
        super().__init__(root)
        self.installation, self.project = installation, project
        self.images = {
            "aelev/" + role + ":test": "sha256:" + char * 64
            for role, char in zip(
                ("runtime", "ui", "sender", "installer", "restore"),
                "abcde",
                strict=True,
            )
        }
        self.images["aelev/installer@sha256:" + "a" * 64] = "sha256:" + "d" * 64
        self.dumps = 0
        self.restorations = 0
        self.interrupt_backup = False
        self.pending = False
        self.credential_archives = False
        self.old_restore = False

    def journal(self, root: Path, plan: dict[str, Any]) -> Journal:
        return Journal(
            root,
            installation_id=self.installation,
            project=self.project,
            role="control",
            daemon_id="test-engine",
            public_plan=plan,
        )

    def __call__(self, arguments: Sequence[str], payload: bytes | None) -> bytes:
        args = list(arguments)
        if args[0] == "ps":
            self.commands.append(args)
            return ("f" * 64 + "\n").encode() if self.pending else b""
        if args[:2] == ["container", "inspect"] and args[-1] == "f" * 64:
            return encode(
                {
                    "Id": "f" * 64,
                    "Config": {
                        "Labels": {
                            "io.aelev.owner": "advance-screening",
                            "io.aelev.project": self.project,
                            "io.aelev.installation": self.installation,
                            "io.aelev.role": "operator-task",
                        }
                    },
                    "State": {"Running": True},
                }
            )
        if args[:2] == ["image", "inspect"]:
            self.commands.append(args)
            identifier = self.images.get(args[-1], args[-1])
            return encode(
                {
                    "Id": identifier,
                    "Config": {
                        "Labels": {
                            "io.aelev.asc.installation-helper": "1",
                            "io.aelev.asc.restore-helper": "1",
                            "io.aelev.asc.configuration-snapshot": "1",
                            "io.aelev.asc.egress-staging-refresh": "1",
                            **(
                                {"io.aelev.asc.credential-archives": "1"}
                                if self.credential_archives
                                and not (
                                    self.old_restore
                                    and identifier == self.images["aelev/restore:test"]
                                )
                                else {}
                            ),
                        }
                    },
                }
            )
        if args[0] != "run":
            return super().__call__(arguments, payload)
        module = args[args.index("-m") + 1]
        if module == "advance_screening.installation_egress_staging":
            return super().__call__(arguments, payload)
        if module == "advance_screening.installation_material":
            result = super().__call__(arguments, payload)
            if (
                args[args.index("-m") + 2] == "verify"
                and json.loads(result).get("ready") is True
            ):
                return encode({"ready": True, "code": "ASC_INSTALL_MATERIAL_READY"})
            return result
        self.commands.append(args)
        if module == "advance_screening.installation_backup":
            own = self.root / (self.project + "_database")
            digest = db_backup.fingerprint(own)
            directory = self.root / (self.project + "_database-backup")
            if "--preparation" in args:
                directory = db_backup.credential_root(directory, digest)
            journal = self.journal(
                directory,
                {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "client": db_backup.CLIENT,
                    "source_sha256": digest,
                },
            )

            def dump(
                command: Sequence[str], environment: dict[str, str], output: BinaryIO
            ) -> None:
                self.dumps += 1
                success(command, environment, output)

            result = db_backup.Backup(
                own, journal, digest, runner=dump, command=["fixture-pg_dump"]
            ).run()
            if self.interrupt_backup:
                self.interrupt_backup = False
                self.pending = True
                raise ValueError("ASC_INSTALL_TASK_STILL_RUNNING")
            return encode(result)
        assert module == "advance_screening.installation_restore"
        backup = self.root / (self.project + "_database-backup")
        destination = self.root / (self.project + "_database-restore")
        if "--preparation-source" in args:
            digest = args[args.index("--preparation-source") + 1]
            backup = db_backup.credential_root(backup, digest)
            destination = db_backup.credential_root(destination, digest)
        proof = db_restore.archive(
            backup,
            installation_id=self.installation,
            project=self.project,
            daemon_id="test-engine",
        )
        journal = self.journal(
            destination,
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "kind": "isolated-database-restore",
                "archive": proof,
            },
        )

        def restore(dump: Path, target: Path) -> dict[str, Any]:
            self.restorations += 1
            return fixture_copy(dump, target)

        return encode(
            db_restore.Restoration(backup, journal, proof, runner=restore).run()
        )


class SourceDocker(Docker):
    def __init__(self, engine: WorkflowEngine, own: Path) -> None:
        self.own = own
        super().__init__(
            engine.project, engine.installation, "test-engine", executor=engine
        )

    def read_material(
        self, snapshot: dict[str, Any], *, image_id: str, role: str
    ) -> bytes:
        del snapshot, image_id
        files = {
            name: (
                (self.own / name).read_bytes()
                if role == "database"
                else b"software-only material"
            )
            for name in REQUIRED[role]
        }
        return encode(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": self.installation_id,
                "role": role,
                "files": {
                    key: base64.b64encode(raw).decode() for key, raw in files.items()
                },
            }
        )


def setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[dict[str, Any], SourceDocker, WorkflowEngine, Path]:
    plan, inventory, ui, raw = fixture()
    for row in inventory["containers"]:
        if row["role"] == "consumer":
            row["environment"]["AELEV_ASC_KAFKA_SECURITY_PROTOCOL"] = "PLAINTEXT"
    networks = network_fixture()
    projection = derive(inventory, ui, raw, {}, state_fixture(inventory), networks)
    own, _ = source(tmp_path)
    engine = WorkflowEngine(tmp_path, plan.installation_id, plan.control.project)
    engine.networks.update(networks["networks"])
    docker = SourceDocker(engine, own)
    root = tmp_path / docker.volume("operator")

    def capture(_docker: Docker, _inventory: dict[str, Any]) -> ExistingBindings:
        return projection

    def collect(_docker: Docker, _request: dict[str, Any]) -> dict[str, Any]:
        return inventory

    monkeypatch.setattr(workflow, "capture", capture)
    monkeypatch.setattr(configuration, "capture", capture)
    monkeypatch.setattr(migration, "collect", collect)
    document = {
        "owner": "advance-screening",
        "schema_version": 1,
        "plan": plan.public(),
        "inventory": inventory,
        "restore_image": "aelev/restore:test",
    }
    return document, docker, engine, root


def test_real_child_journals_resume_without_new_dump_restore_or_seed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document, docker, engine, root = setup(tmp_path, monkeypatch)
    first = workflow.run(document, "test-engine", root, docker=docker)
    files = {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }
    before = len(engine.commands)
    assert workflow.run(document, "test-engine", root, docker=docker) == first
    assert {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    } == files
    assert engine.dumps == engine.restorations == 1
    assert not any("seed" in args for args in engine.commands[before:])
    assert len(list(root.glob("migration-material/*/installation-history.jsonl"))) == 1
    assert (
        len(list(root.glob("existing-configuration/*/installation-history.jsonl"))) == 1
    )
    assert set(first["stages"]) == {"credentials", "backup", "restore", "configuration"}
    assert all(
        first[key] is False
        for key in ("installation_ready", "runtime_started", "queue_resumed")
    )
    assert not any(
        args[0] in {"start", "restart", "rm", "exec"} or "compose" in args
        for args in engine.commands
    )


def test_modern_workflow_uses_one_credential_archive_and_exact_restore_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document, docker, engine, root = setup(tmp_path, monkeypatch)
    engine.credential_archives = True
    first = workflow.run(document, "test-engine", root, docker=docker)
    before = engine.dumps, engine.restorations
    assert workflow.run(document, "test-engine", root, docker=docker) == first
    assert before == (1, 1) == (engine.dumps, engine.restorations)
    source = db_backup.fingerprint(engine.root / (engine.project + "_database"))
    assert any("--preparation" in args for args in engine.commands)
    assert any(
        "--preparation-source" in args
        and args[args.index("--preparation-source") + 1] == source
        for args in engine.commands
    )
    backup = db_backup.credential_root(
        engine.root / (engine.project + "_database-backup"), source
    )
    assert (backup / "snapshot-1.dump").is_file()
    assert not (backup.parent.parent / "snapshot-1.dump").exists()


def test_modern_archive_requires_matching_restore_before_any_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document, docker, engine, root = setup(tmp_path, monkeypatch)
    engine.credential_archives = True
    engine.old_restore = True
    with pytest.raises(ValueError, match="CREDENTIAL_HELPER_REQUIRED"):
        workflow.run(document, "test-engine", root, docker=docker)
    assert engine.dumps == engine.restorations == 0
    assert not any(args[0] == "run" for args in engine.commands)


def test_lost_observer_repolls_same_live_helper_and_retains_completed_children(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document, docker, engine, root = setup(tmp_path, monkeypatch)
    engine.interrupt_backup = True
    polls = 0

    def finish_after_observation(seconds: float) -> None:
        nonlocal polls
        assert seconds <= 2 and engine.pending
        assert engine.dumps == 1 and engine.restorations == 0
        assert not list(root.glob("existing-preparation/*/preparation-result.json"))
        polls += 1
        engine.pending = False  # The same authoritative helper has now disappeared.

    monkeypatch.setattr(
        transport,
        "time",
        SimpleNamespace(
            monotonic=time.monotonic,
            sleep=finish_after_observation,
        ),
    )
    # subprocess also uses the global time module while rendering Compose.
    # Its polling must not consume this Docker-helper observation callback.
    time.sleep(0)
    assert polls == 0
    assert (
        workflow.run(document, "test-engine", root, docker=docker)["runtime_started"]
        is False
    )
    assert engine.dumps == engine.restorations == 1
    assert polls == 1


def test_mutable_tag_change_does_not_allocate_another_context_or_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document, docker, engine, root = setup(tmp_path, monkeypatch)
    workflow.run(document, "test-engine", root, docker=docker)
    selection = next(root.glob("existing-preparation/*/selection.json"))
    before = selection.read_bytes()
    engine.images["aelev/ui:test"] = "sha256:" + "f" * 64
    with pytest.raises(ValueError, match="SELECTION_CHANGED"):
        workflow.run(document, "test-engine", root, docker=docker)
    assert selection.read_bytes() == before
    assert len(list(root.glob("existing-preparation/*/selection.json"))) == 1
    assert engine.dumps == engine.restorations == 1


def test_completed_configuration_drift_is_not_repaired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document, docker, engine, root = setup(tmp_path, monkeypatch)
    result = workflow.run(document, "test-engine", root, docker=docker)
    receipt = next(root.glob("existing-preparation/*/preparation-result.json"))
    before = receipt.read_bytes()
    path = root / result["configuration_path"] / "control.compose.json"
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="RESOURCE_CHANGED"):
        workflow.run(document, "test-engine", root, docker=docker)
    assert path.read_bytes() == b"changed" and receipt.read_bytes() == before
    assert engine.dumps == engine.restorations == 1


@pytest.mark.parametrize("defect", ["extra", "boolean", "scope", "database", "plan"])
def test_request_rejects_unsafe_inputs_before_actions(defect: str) -> None:
    plan, inventory, _, _ = fixture()
    raw: dict[str, Any] = {
        "owner": "advance-screening",
        "schema_version": 1,
        "plan": plan.public(),
        "inventory": inventory,
        "restore_image": "aelev/restore:test",
    }
    value = copy.deepcopy(raw)
    if defect == "extra":
        value["shell"] = "never execute"
    elif defect == "boolean":
        value["schema_version"] = True
    elif defect == "scope":
        value["inventory"]["source_project"] = "another"
    elif defect == "database":
        value["plan"]["postgresql"]["database"] = "advance_screening_other"
    else:
        value["plan"]["unexpected"] = "not accepted"
    with pytest.raises(ValueError, match="ASC_INSTALL_"):
        workflow.request(value)


def test_configuration_manifest_matches_the_derived_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document, docker, _, root = setup(tmp_path, monkeypatch)
    result = workflow.run(document, "test-engine", root, docker=docker)
    manifest = root / result["configuration_path"] / "configuration-manifest.json"
    assert (
        hashlib.sha256(manifest.read_bytes()).hexdigest()
        == result["configuration_manifest_sha256"]
    )


def test_restore_must_prove_the_same_backup_before_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document, docker, engine, root = setup(tmp_path, monkeypatch)
    original = workflow.restore

    def wrong_archive(owner: Docker, image: str, daemon: str) -> dict[str, Any]:
        result = original(owner, image, daemon)
        result["archive"]["sha256"] = "f" * 64
        return result

    monkeypatch.setattr(workflow, "restore", wrong_archive)
    with pytest.raises(ValueError, match="BACKUP_MISMATCH"):
        workflow.run(document, "test-engine", root, docker=docker)
    assert not (root / "existing-configuration").exists()
    assert not list(root.glob("existing-preparation/*/preparation-result.json"))
    assert engine.dumps == engine.restorations == 1


def test_source_change_after_staging_never_reaches_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document, docker, engine, root = setup(tmp_path, monkeypatch)
    original = workflow.capture
    reads = 0

    def changed(owner: Docker, inventory: dict[str, Any]) -> ExistingBindings:
        nonlocal reads
        reads += 1
        if reads == 3:
            raise ValueError("ASC_INSTALL_MIGRATION_SOURCE_CHANGED")
        return original(owner, inventory)

    monkeypatch.setattr(workflow, "capture", changed)
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        workflow.run(document, "test-engine", root, docker=docker)
    assert engine.dumps == engine.restorations == 0
    assert not list(root.glob("existing-preparation/*/preparation-result.json"))
