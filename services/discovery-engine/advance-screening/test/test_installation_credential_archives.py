"""Renewed credentials never rewrite old archives or relax quiesced snapshots."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from test_installation_backup import INSTALLATION, source, stage, success
from test_installation_bindings import fixture
from test_installation_restore import component, fixture_copy

from advance_screening import installation_backup as backup
from advance_screening import installation_docker as transport
from advance_screening import installation_restore as restore
from advance_screening.installation_backup_operator import backup as backup_operator
from advance_screening.installation_docker import Docker
from advance_screening.installation_journal import Journal

BASE = [
    "--installation-id",
    INSTALLATION,
    "--project",
    "existing-discovery",
    "--daemon-id",
    "isolated-docker",
]


@pytest.fixture(autouse=True)
def fixture_umask() -> Iterator[None]:
    previous = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(previous)


def files(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_real_journals_keep_legacy_and_each_credential_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    own, _ = source(tmp_path)
    legacy = stage(tmp_path, own, success).run()
    legacy_root = tmp_path / "backup"
    restored_root = tmp_path / "restore"
    component(tmp_path, legacy_root, legacy).run()
    old_backup, old_restored = files(legacy_root), files(restored_root)
    dumps = 0
    restores = 0

    def dump(arguments: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        nonlocal dumps
        dumps += 1
        assert "--format=custom" in arguments
        assert kwargs["env"]["PGSSLMODE"] == "verify-full"
        kwargs["stdout"].write(b"PGDMPsoftware-only current snapshot")
        return subprocess.CompletedProcess(arguments, 0)

    original = restore.Restoration

    def restoration(
        root: Path, journal: Journal, proof: dict[str, Any]
    ) -> restore.Restoration:
        def copy(dump: Path, target: Path) -> dict[str, Any]:
            nonlocal restores
            restores += 1
            return fixture_copy(dump, target)

        return original(root, journal, proof, runner=copy)

    monkeypatch.setattr(backup, "SOURCE", own)
    monkeypatch.setattr(backup, "ROOT", legacy_root)

    def client(_tool: str) -> list[str]:
        return ["fixture-pg_dump"]

    monkeypatch.setattr(backup, "client", client)
    monkeypatch.setattr(backup.subprocess, "run", dump)
    monkeypatch.setattr(restore, "SOURCE", legacy_root)
    monkeypatch.setattr(restore, "ROOT", restored_root)
    monkeypatch.setattr(restore, "Restoration", restoration)
    results: list[str] = []
    for certificate in (b"validated renewal one", b"validated renewal two"):
        (own / "client.crt").write_bytes(certificate)
        digest = backup.fingerprint(own)
        reports: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for _ in range(2):
            monkeypatch.setattr(sys, "argv", ["backup", *BASE, "--preparation"])
            backup.main()
            report = json.loads(capsys.readouterr().out)
            assert report["source_sha256"] == digest
            monkeypatch.setattr(
                sys, "argv", ["restore", *BASE, "--preparation-source", digest]
            )
            restore.main()
            recovered = json.loads(capsys.readouterr().out)
            assert recovered["archive"] == report
            assert recovered["restore_verified"] is True
            assert recovered["runtime_switched"] is False
            reports.append((report, recovered))
        assert reports[0] == reports[1]
        results.append(digest)
    assert dumps == restores == 2
    assert results[0] != results[1]
    assert all(
        (legacy_root / name).read_bytes() == raw for name, raw in old_backup.items()
    )
    assert all(
        (restored_root / name).read_bytes() == raw for name, raw in old_restored.items()
    )
    assert all(
        backup.credential_root(legacy_root, digest).is_dir() for digest in results
    )


@pytest.mark.parametrize("value", ["../other", "a" * 63, "A" * 64, "", None, 1])
def test_credential_generation_accepts_only_a_canonical_digest(
    tmp_path: Path, value: Any
) -> None:
    with pytest.raises(ValueError, match="GENERATION_INVALID"):
        backup.credential_root(tmp_path, value)
    assert not list(tmp_path.iterdir())


def test_credential_namespace_never_follows_a_link(tmp_path: Path) -> None:
    destination = tmp_path / "foreign"
    destination.mkdir()
    (tmp_path / "credential-generations").symlink_to(
        destination, target_is_directory=True
    )
    with pytest.raises(ValueError, match="GENERATION_INVALID"):
        backup.credential_root(tmp_path, "a" * 64)
    assert not list(destination.iterdir())


@pytest.mark.parametrize(
    "module,flag", [(backup, "--preparation"), (restore, "--preparation-source")]
)
def test_preparation_and_quiesced_generation_are_mutually_exclusive(
    monkeypatch: pytest.MonkeyPatch, module: Any, flag: str
) -> None:
    arguments = ["command", *BASE, "--generation", "b" * 64, flag]
    if module is restore:
        arguments.append("a" * 64)
    monkeypatch.setattr(sys, "argv", arguments)
    with pytest.raises(SystemExit) as error:
        module.main()
    assert error.value.code == 2


def test_unknown_preparation_source_never_falls_back_to_legacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    own, _ = source(tmp_path)
    stage(tmp_path, own, success).run()
    root = tmp_path / "backup"
    before = files(root)
    monkeypatch.setattr(restore, "SOURCE", root)
    monkeypatch.setattr(restore, "ROOT", tmp_path / "restore")
    monkeypatch.setattr(
        sys, "argv", ["restore", *BASE, "--preparation-source", "a" * 64]
    )
    with pytest.raises(SystemExit) as error:
        restore.main()
    assert error.value.code == 1
    assert files(root) == before
    assert not (tmp_path / "restore").exists()


def test_old_backup_helper_is_rejected_before_mutation() -> None:
    plan, _, _, _ = fixture()
    image = "sha256:" + "a" * 64
    docker = Mock(
        spec=Docker, project=plan.control.project, installation_id=plan.installation_id
    )
    docker.inspect.return_value = {
        "Id": image,
        "Config": {"Labels": {"io.aelev.asc.installation-helper": "1"}},
    }
    with pytest.raises(ValueError, match="CREDENTIAL_HELPER_REQUIRED"):
        backup_operator(docker, plan, image, "isolated-docker", preparation=True)
    assert not docker.volume.called and not docker.task.called
    with pytest.raises(ValueError, match="BACKUP_PROFILE_INVALID"):
        backup_operator(
            docker,
            plan,
            image,
            "isolated-docker",
            preparation=True,
            generation="a" * 64,
        )


@pytest.mark.parametrize(
    "diagnostic,expected",
    [
        (
            b'{"code":"ASC_INSTALL_EXISTING_DEPLOYMENT_PRESERVED"}',
            "ASC_INSTALL_EXISTING_DEPLOYMENT_PRESERVED",
        ),
        (
            b'{"code":"ASC_INSTALL_EXISTING_DEPLOYMENT_PRESERVED","private":"hidden"}',
            "ASC_INSTALL_DOCKER_OPERATION_FAILED",
        ),
        (b'{"code":"private hidden"}', "ASC_INSTALL_DOCKER_OPERATION_FAILED"),
        (b"hidden" * 1000, "ASC_INSTALL_DOCKER_OPERATION_FAILED"),
    ],
)
def test_backup_returns_only_bounded_structured_safe_errors(
    monkeypatch: pytest.MonkeyPatch, diagnostic: bytes, expected: str
) -> None:
    def failed(arguments: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        return subprocess.CompletedProcess(
            arguments, 1, stdout=b"hidden", stderr=diagnostic
        )

    monkeypatch.setattr(transport.subprocess, "run", failed)
    with pytest.raises(ValueError) as error:
        transport.execute(["run", "-m", "advance_screening.installation_backup"], None)
    assert str(error.value) == expected and "hidden" not in str(error.value)


@pytest.mark.parametrize("profile", ["legacy", "generation", "preparation-source"])
def test_restore_cli_selects_the_exact_profile(
    monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    from test_installation_docker import IMAGE, Engine
    from test_installation_docker import docker as build_docker

    from advance_screening import installation_restore_operator as operator

    target = build_docker(Engine())
    calls: list[tuple[str | None, str | None]] = []

    def build(project: str, installation: str, daemon: str) -> Docker:
        assert (project, installation, daemon) == (
            target.project,
            target.installation_id,
            "test-engine",
        )
        return target

    def recover(
        owner: Docker,
        image: str,
        daemon: str,
        *,
        generation: str | None = None,
        preparation_source: str | None = None,
    ) -> dict[str, Any]:
        assert owner is target and image == IMAGE and daemon == "test-engine"
        calls.append((generation, preparation_source))
        return {"restore_verified": True, "runtime_switched": False}

    arguments = [
        "restore",
        "--installation-id",
        target.installation_id,
        "--project",
        target.project,
        "--daemon-id",
        "test-engine",
        "--image",
        IMAGE,
    ]
    if profile != "legacy":
        arguments += ["--" + profile, "b" * 64]
    monkeypatch.setattr(operator, "Docker", build)
    monkeypatch.setattr(operator, "restore", recover)
    monkeypatch.setattr(sys, "argv", arguments)
    operator.main()
    assert calls == [
        (
            "b" * 64 if profile == "generation" else None,
            "b" * 64 if profile == "preparation-source" else None,
        )
    ]
