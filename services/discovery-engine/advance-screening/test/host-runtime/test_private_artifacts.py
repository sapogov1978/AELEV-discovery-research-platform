"""Windows ACL checks are explicit, read-only and fail closed, not chmod proofs."""

from __future__ import annotations

import base64
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_artifacts as artifacts  # noqa: E402


@pytest.mark.parametrize("directory", [False, True])
@pytest.mark.parametrize("create", [False, True])
def test_windows_acl_uses_sid_and_never_takes_ownership(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, directory: bool, create: bool
) -> None:
    run = Mock(return_value=subprocess.CompletedProcess([], 0, b"PRIVATE", b""))
    monkeypatch.setattr(artifacts.subprocess, "run", run)
    artifacts.windows_private(tmp_path / "O'Brien", directory, create=create)
    argv = run.call_args.args[0]
    assert argv[:4] == [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-EncodedCommand",
    ]
    script = base64.b64decode(argv[4]).decode("utf-16le")
    assert "O''Brien" in script and "GetCurrent().User" in script
    assert "DriveFormat -ne 'NTFS'" in script and "ReparsePoint" in script
    assert "GetOwner" in script and "$rules.Count -ne 1" in script
    assert ("Set-Acl" in script) == create
    assert "SetOwner" not in script and "takeown" not in script
    if create:
        assert script.index("GetOwner") < script.index("Set-Acl")
        assert "RemoveAccessRuleSpecific" in script
    assert run.call_args.kwargs["timeout"] == 20


@pytest.mark.parametrize("code,output", [(1, b"PRIVATE"), (0, b""), (0, b"unexpected")])
def test_acl_failure_never_leaks_native_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int, output: bytes
) -> None:
    monkeypatch.setattr(
        artifacts.subprocess,
        "run",
        Mock(
            return_value=subprocess.CompletedProcess(
                [], code, output, b"private environment details"
            )
        ),
    )
    with pytest.raises(ValueError, match="^PRIVATE_OWNED_ARTIFACT_REQUIRED$"):
        artifacts.windows_private(tmp_path, True)


def test_private_verifier_never_repairs_posix_drift(tmp_path: Path) -> None:
    path = tmp_path / "cached.py"
    path.write_bytes(b"immutable")
    path.chmod(0o644)
    with pytest.raises(ValueError, match="PRIVATE_OWNED_ARTIFACT_REQUIRED"):
        artifacts.check_private(path)
    assert path.stat().st_mode & 0o777 == 0o644


def test_private_verifier_rejects_links_before_platform_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "target"
    target.write_bytes(b"immutable")
    path = tmp_path / "alias"
    path.symlink_to(target)
    native = Mock(side_effect=AssertionError("must not inspect link destination"))
    monkeypatch.setattr(artifacts, "windows_private", native)
    with pytest.raises(ValueError, match="PRIVATE_OWNED_ARTIFACT_REQUIRED"):
        artifacts.check_private(path)
    assert not native.called


def test_native_user_bus_is_preserved_without_docker_or_service_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1000/bus")
    monkeypatch.setenv("DOCKER_HOST", "tcp://untrusted.invalid")
    monkeypatch.setenv("AELEV_ASC_DATABASE_PASSWORD", "fixture-not-a-real-secret")
    environment = artifacts.child_environment()
    assert environment["XDG_RUNTIME_DIR"] == "/run/user/1000"
    assert environment["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/run/user/1000/bus"
    assert "DOCKER_HOST" not in environment
    assert "AELEV_ASC_DATABASE_PASSWORD" not in environment


def test_windows_parent_alias_is_rejected_before_acl_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "directory"
    directory.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(directory, target_is_directory=True)
    run = Mock(side_effect=AssertionError("do not follow alias to modify ACL"))
    monkeypatch.setattr(artifacts.subprocess, "run", run)
    with pytest.raises(ValueError, match="PRIVATE_OWNED_ARTIFACT_REQUIRED"):
        artifacts.windows_private(alias / "cache.py", False, create=True)
    assert not run.called


def test_windows_verifier_checks_acl_without_unix_uid_or_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "cache.py"
    path.write_bytes(b"immutable")
    path.chmod(0o644)
    native = Mock()
    monkeypatch.setattr(artifacts, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(artifacts, "windows_private", native)
    artifacts.check_private(path)
    native.assert_called_once_with(path, False)
    assert path.stat().st_mode & 0o777 == 0o644
