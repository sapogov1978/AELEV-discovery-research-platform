"""Public artifact acquisition and owner scope; never use the working timer."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import sys
import tarfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_recovery as client  # noqa: E402

from advance_screening.installation_recovery import command  # noqa: E402
from advance_screening.installation_scope import ROLES  # noqa: E402

IMAGE = "sha256:" + "a" * 64
REFERENCE = "aelev/recovery-operator:test@sha256:" + "b" * 64
PROJECT = "asc-control"


def request() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "daemon_id": "fixture-engine",
        "action": "status",
        "targets": [
            {
                "name": PROJECT + "-advance-screening-" + role + "-1",
                "expected": {
                    "id": f"{index:064x}",
                    "image": "sha256:" + "d" * 64,
                    "project": PROJECT,
                    "service": "advance-screening-" + role,
                    "config_hash": "e" * 64,
                },
            }
            for index, role in enumerate(sorted(ROLES), 1)
        ],
    }


def bundle(defect: str = "") -> bytes:
    code = b"# pinned producer code\n"
    files = {
        "recovery.py": code,
        "recovery_cli.py": b"# pinned public CLI\n",
        "recovery_host.py": b"# pinned native maintenance\n",
        "recovery.sha256": (
            hashlib.sha256(code).hexdigest() + "  recovery.py\n"
        ).encode(),
    }
    if defect == "digest":
        files["recovery.sha256"] = b"0" * 64 + b"  recovery.py\n"
    if defect == "extra":
        files["unexpected.py"] = code
    if defect == "missing":
        del files["recovery_cli.py"]
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as archive:
        for name, data in files.items():
            member = tarfile.TarInfo(
                "../" + name if defect == "traversal" else "./" + name
            )
            member.mode = 0o666 if defect == "writable" else 0o644
            member.size = len(data)
            if defect == "symlink":
                member.type, member.linkname, member.size = (
                    tarfile.SYMTYPE,
                    "/etc/passwd",
                    0,
                )
            archive.addfile(member, io.BytesIO(data))
    return raw.getvalue()


class Engine:
    def __init__(self) -> None:
        self.commands: list[tuple[list[str], bytes | None, float | None]] = []
        self.container: dict[str, Any] | None = None
        self.missing = False
        self.unavailable = False
        self.receipt_defect = False
        self.artifact = bundle()

    def __call__(
        self, arguments: Sequence[str], payload: bytes | None, timeout: float | None
    ) -> bytes:
        argv = list(arguments)
        self.commands.append((argv, payload, timeout))
        if argv[0] == sys.executable:
            assert timeout is None and "-B" in argv and "-S" in argv
            assert payload is not None
            return self.result(json.loads(payload))
        args = argv[3:]
        if args[0] == "info":
            return b"fixture-engine\n"
        if args[:2] == ["image", "inspect"]:
            if self.unavailable:
                raise ValueError("ASC_INSTALL_RECOVERY_OPERATION_UNCONFIRMED")
            if self.missing:
                raise ValueError("ASC_INSTALL_RECOVERY_IMAGE_NOT_FOUND")
            return json.dumps(
                {
                    "Id": IMAGE,
                    "Config": {
                        "Labels": {
                            "io.aelev.recovery.operator": "1",
                            "io.aelev.recovery.host-interface": "2",
                        }
                    },
                }
            ).encode()
        if args[0] == "pull":
            assert args[1] == REFERENCE
            self.missing = False
            return b"pulled immutable artifact\n"
        if args[0] == "ps":
            return b"f" * 64 + b"\n" if self.container is not None else b""
        if args[0] == "create":
            assert self.container is None and "--network" in args and "none" in args
            self.container = {
                "Id": "f" * 64,
                "Name": "/" + args[args.index("--name") + 1],
                "Image": IMAGE,
                "Mounts": [],
                "State": {"Status": "created"},
                "Config": {
                    "Labels": {
                        "io.aelev.owner": "advance-screening",
                        "io.aelev.role": "recovery-package",
                    }
                },
            }
            return b"f" * 64 + b"\n"
        if args[:2] == ["container", "inspect"]:
            return json.dumps(self.container).encode()
        if args[0] == "cp":
            return self.artifact
        if args[0] == "run":
            if "-c" in args:
                assert "/var/lib/aelev-recovery" not in str(args)
                return b"0\n"
            assert payload is not None and b'"action": "status"' in payload
            assert any(v.endswith("dst=/var/lib/aelev-recovery,readonly") for v in args)
            return self.result(json.loads(payload))
        raise AssertionError(args)

    def result(self, request: dict[str, Any]) -> bytes:
        targets = {}
        for index, row in enumerate(request["targets"], 100):
            expected = copy.deepcopy(row["expected"])
            if request["action"] == "replace":
                expected.update(id=f"{index:064x}", image=row["replacement_image"])
            targets[row["name"]] = {
                "expected": expected,
                "attempts": 3,
                "native_count": 0,
                "policy_limit": 0,
                "blocked": True,
                "code": "CIRCUIT_OPEN",
            }
        return json.dumps(
            {
                "schema_version": 1,
                "daemon_id": "foreign" if self.receipt_defect else "fixture-engine",
                "targets": targets,
            }
        ).encode()


def operator(tmp_path: Path, engine: Engine) -> client.RecoveryOperator:
    return client.RecoveryOperator(
        endpoint="unix:///fixture/docker.sock",
        daemon_id="fixture-engine",
        project=PROJECT,
        cache=tmp_path / "cache",
        runner=engine,
        docker="/usr/local/bin/docker",
    )


def test_public_bundle_cached_by_actual_config_id_without_start(tmp_path: Path) -> None:
    engine = Engine()
    selected = operator(tmp_path, engine)
    image, root = selected.acquire(REFERENCE)
    assert image == IMAGE and image != REFERENCE.rsplit("@", 1)[1]
    assert selected.acquire(REFERENCE) == (image, root)
    assert (root / "recovery.py").read_bytes() == b"# pinned producer code\n"
    assert sum(args[3] == "create" for args, _, _ in engine.commands) == 1
    assert not any(
        args[3] in {"pull", "start", "restart", "update", "exec"}
        for args, _, _ in engine.commands
    )


@pytest.mark.parametrize(
    "defect", ["digest", "extra", "missing", "traversal", "symlink", "writable"]
)
def test_foreign_or_changed_archive_never_becomes_executable(
    tmp_path: Path, defect: str
) -> None:
    engine = Engine()
    engine.artifact = bundle(defect)
    with pytest.raises(ValueError, match="BUNDLE"):
        operator(tmp_path, engine).acquire(REFERENCE)
    assert not list((tmp_path / "cache").rglob("release.json"))


def test_only_confirmed_missing_image_is_pulled(tmp_path: Path) -> None:
    engine = Engine()
    engine.missing = True
    operator(tmp_path, engine).acquire(REFERENCE)
    assert sum(args[3] == "pull" for args, _, _ in engine.commands) == 1
    other = Engine()
    other.unavailable = True
    with pytest.raises(ValueError, match="UNCONFIRMED"):
        operator(tmp_path, other).acquire(REFERENCE)
    assert not any(args[3] == "pull" for args, _, _ in other.commands)


@pytest.mark.parametrize("defect", ["content", "symlink", "hardlink", "permissions"])
def test_cached_artifact_drift_is_not_repaired(tmp_path: Path, defect: str) -> None:
    selected = operator(tmp_path, Engine())
    _, root = selected.acquire(REFERENCE)
    path = root / "recovery_host.py"
    if defect == "content":
        path.write_text("# changed\n")
    elif defect == "symlink":
        path.unlink()
        path.symlink_to(root / "recovery.py")
    elif defect == "hardlink":
        os.link(path, tmp_path / "external.py")
    else:
        path.chmod(0o666)
    with pytest.raises(ValueError, match="CACHE"):
        selected.acquire(REFERENCE)


@pytest.mark.parametrize(
    "defect",
    [
        "missing-role",
        "duplicate",
        "foreign-project",
        "foreign-service",
        "reset",
        "bad-generation",
    ],
)
def test_invalid_owner_scope_never_acquires_or_executes(
    tmp_path: Path, defect: str
) -> None:
    value = request()
    if defect == "missing-role":
        value["targets"].pop()
    elif defect == "duplicate":
        value["targets"][-1] = copy.deepcopy(value["targets"][0])
    elif defect == "foreign-project":
        value["targets"][0]["expected"]["project"] = "infrastructure"
    elif defect == "foreign-service":
        value["targets"][0]["expected"]["service"] = "postgresql-fencer"
    elif defect == "reset":
        value["action"] = "reset"
    else:
        value["targets"][0]["expected"]["id"] = "wildcard*"
    engine = Engine()
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="SCOPE"):
        operator(tmp_path, engine).run(value, image=REFERENCE, state=state)
    assert not engine.commands


def test_status_mounts_journal_read_only_and_does_not_touch_timer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(client.platform, "system", lambda: "Darwin")
    engine = Engine()
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    answer = operator(tmp_path, engine).run(request(), image=REFERENCE, state=state)
    assert all(row["attempts"] == 3 for row in answer["targets"].values())
    assert not any(args[0] == sys.executable for args, _, _ in engine.commands)


@pytest.mark.parametrize("system", ["Linux", "Windows"])
@pytest.mark.parametrize("action", ["status", "suspend", "replace"])
def test_native_profiles_delegate_all_actions_without_journal_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, system: str, action: str
) -> None:
    monkeypatch.setattr(client.platform, "system", lambda: system)
    engine = Engine()
    selected = client.RecoveryOperator(
        endpoint=(
            "npipe:////./pipe/dockerDesktopLinuxEngine"
            if system == "Windows"
            else "unix:///fixture/docker.sock"
        ),
        daemon_id="fixture-engine",
        project=PROJECT,
        cache=tmp_path / "cache",
        runner=engine,
        docker="/usr/local/bin/docker",
    )
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    value = request()
    value = command(
        value,
        action,
        replacements=(
            {row["name"]: (3, IMAGE) for row in value["targets"]}
            if action == "replace"
            else None
        ),
    )
    answer = selected.run(value, image=REFERENCE, state=state)
    assert all(row["attempts"] == 3 for row in answer["targets"].values())
    calls = [(a, p, t) for a, p, t in engine.commands if a[0] == sys.executable]
    assert len(calls) == 1 and calls[0][2] is None
    assert json.loads(calls[0][1]) == value
    assert calls[0][0][-4:] == ["--state", str(state), "--image", IMAGE]
    assert not any(
        a[3] == "run" for a, _, _ in engine.commands if a[0] != sys.executable
    )


@pytest.mark.parametrize(
    "endpoint",
    [
        "tcp://127.0.0.1:2375",
        "npipe:////remote/pipe/docker_engine",
        "npipe:////./pipe/arbitrary",
        "unix:///var/run/docker.sock",
    ],
)
def test_windows_accepts_only_explicit_local_docker_pipes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, endpoint: str
) -> None:
    monkeypatch.setattr(client.platform, "system", lambda: "Windows")
    with pytest.raises(ValueError, match="LOCAL_DOCKER_REQUIRED"):
        client.RecoveryOperator(
            endpoint=endpoint,
            daemon_id="fixture-engine",
            project=PROJECT,
            cache=tmp_path / "cache",
            docker="/usr/local/bin/docker",
        )


def test_native_profile_rejects_old_provider_before_cache_or_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(client.platform, "system", lambda: "Linux")
    engine = Engine()

    def old_provider(
        argv: Sequence[str], payload: bytes | None, timeout: float | None
    ) -> bytes:
        data = engine(argv, payload, timeout)
        if list(argv[3:5]) == ["image", "inspect"]:
            value = json.loads(data)
            del value["Config"]["Labels"]["io.aelev.recovery.host-interface"]
            return json.dumps(value).encode()
        return data

    selected = client.RecoveryOperator(
        endpoint="unix:///fixture/docker.sock",
        daemon_id="fixture-engine",
        project=PROJECT,
        cache=tmp_path / "cache",
        runner=old_provider,
        docker="/usr/local/bin/docker",
    )
    with pytest.raises(ValueError, match="HOST_PROTOCOL_MISMATCH"):
        selected.acquire(REFERENCE)
    assert not selected.cache.exists()
    assert not any(a[3] in {"create", "run"} for a, _, _ in engine.commands)


@pytest.mark.parametrize("action", ["suspend", "replace"])
def test_writes_delegate_same_public_host_window_without_outer_timeout(
    tmp_path: Path, action: str
) -> None:
    value = request()
    replacements = None
    if action == "replace":
        replacements = {row["name"]: (3, IMAGE) for row in value["targets"]}
    value = command(value, action, replacements=replacements)
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    engine = Engine()
    answer = operator(tmp_path, engine).run(value, image=REFERENCE, state=state)
    assert all(row["policy_limit"] == 0 for row in answer["targets"].values())
    calls = [
        (args, payload, timeout)
        for args, payload, timeout in engine.commands
        if args[0] == sys.executable
    ]
    assert len(calls) == 1 and json.loads(calls[0][1]) == value and calls[0][2] is None
    assert calls[0][0][-4:] == ["--state", str(state), "--image", IMAGE]


def test_foreign_receipt_is_never_success(tmp_path: Path) -> None:
    engine = Engine()
    engine.receipt_defect = True
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="RECEIPT"):
        operator(tmp_path, engine).run(request(), image=REFERENCE, state=state)


@pytest.mark.parametrize("complete", [False, True])
def test_interrupted_package_publication_reconciles_same_bytes(
    tmp_path: Path, complete: bool
) -> None:
    path = tmp_path / "recovery.py"
    raw = b"# exact pinned producer bytes\n"
    pending = path.with_name(path.name + ".pending")
    pending.write_bytes(raw if complete else raw[:7])
    pending.chmod(0o600)
    client.publish(path, raw)
    assert path.read_bytes() == raw and not pending.exists()
    assert len(list(tmp_path.glob("*.partial-*"))) == int(not complete)


def test_changed_partial_is_preserved_not_overwritten(tmp_path: Path) -> None:
    pending = tmp_path / "recovery.py.pending"
    pending.write_bytes(b"unknown")
    pending.chmod(0o600)
    with pytest.raises(ValueError, match="PARTIAL_CHANGED"):
        client.publish(tmp_path / "recovery.py", b"# approved\n")
    assert pending.read_bytes() == b"unknown"


@pytest.mark.parametrize(
    "defect",
    ["same-id", "foreign-project", "wrong-image", "negative-budget", "boolean-version"],
)
def test_malformed_success_does_not_prove_handoff(defect: str) -> None:
    value = request()
    value = command(
        value, "replace", replacements={r["name"]: (3, IMAGE) for r in value["targets"]}
    )
    answer = json.loads(Engine().result(value))
    row = answer["targets"][value["targets"][0]["name"]]
    if defect == "same-id":
        row["expected"]["id"] = value["targets"][0]["expected"]["id"]
    elif defect == "foreign-project":
        row["expected"]["project"] = "foreign"
    elif defect == "wrong-image":
        row["expected"]["image"] = "sha256:" + "0" * 64
    elif defect == "negative-budget":
        row["attempts"] = -1
    else:
        answer["schema_version"] = True
    with pytest.raises(ValueError, match="RECEIPT"):
        client.receipt(json.dumps(answer).encode(), value, "fixture-engine")


@pytest.mark.parametrize(
    "reason,expected",
    [
        ("RECOVERY_HOST_TIMER_UNSUPPORTED", "RECOVERY_HOST_TIMER_UNSUPPORTED"),
        ("ASC_INSTALL_RECOVERY_CACHE_CHANGED", "ASC_INSTALL_RECOVERY_CACHE_CHANGED"),
        ("secret credential in arbitrary failure", "ASC_INSTALL_RECOVERY_UNCONFIRMED"),
    ],
)
def test_cli_keeps_only_safe_error_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    reason: str,
    expected: str,
) -> None:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise ValueError(reason)

    monkeypatch.setattr(client.RecoveryOperator, "run", fail)
    monkeypatch.setattr(client.shutil, "which", lambda _: "/usr/local/bin/docker")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "recovery",
            "--image",
            REFERENCE,
            "--endpoint",
            "unix:///fixture/docker.sock",
            "--daemon-id",
            "fixture-engine",
            "--project",
            PROJECT,
            "--cache",
            str(tmp_path / "cache"),
            "--state",
            str(tmp_path / "state"),
        ],
    )
    monkeypatch.setattr(
        sys,
        "stdin",
        io.TextIOWrapper(io.BytesIO(json.dumps(request()).encode() + b"\n")),
    )
    with pytest.raises(SystemExit):
        client.main()
    output = capsys.readouterr()
    assert not output.out and json.loads(output.err) == {"code": expected}
