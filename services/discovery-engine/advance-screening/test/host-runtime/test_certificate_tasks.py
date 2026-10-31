"""Installer binds public operator capabilities, never opens provider state."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_certificate_tasks as tasks  # noqa: E402


@pytest.mark.parametrize(
    "code", ["PG_RENEWAL_BUSY", "TELEMETRY_RENEWAL_BUSY", "PG_RENEWAL_APPROVAL_REVOKED"]
)
def test_retry_only_proved_busy_and_keep_safe_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    script = tmp_path / "public-operator.py"
    script.write_bytes(b"public fixture")
    calls = []

    def run(arguments: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(arguments)
        if len(calls) == 1:
            return subprocess.CompletedProcess(
                arguments, 1, stdout=b"", stderr=json.dumps({"message": code}).encode()
            )
        return subprocess.CompletedProcess(
            arguments, 0, stdout=b'{"code":"PG_RENEWAL_APPROVED"}', stderr=b""
        )

    monkeypatch.setattr(tasks.subprocess, "run", run)
    monkeypatch.setattr(tasks.time, "sleep", lambda _: None)
    if code.endswith("BUSY"):
        assert (
            tasks.invoke(script, tmp_path, "bind-delivery")["code"]
            == "PG_RENEWAL_APPROVED"
        )
        assert len(calls) == 2
    else:
        with pytest.raises(ValueError):
            tasks.invoke(script, tmp_path, "bind-delivery")
        assert len(calls) == 1
    reports = [json.loads(p.read_bytes()) for p in tmp_path.glob("invocation-*.json")]
    assert any(report["code"] == code for report in reports)
    assert all(set(report) == {"action", "returncode", "code"} for report in reports)


@pytest.mark.parametrize(
    "defect",
    [
        "none",
        "helper-image",
        "helper-update",
        "second-bind",
        "foreign-volume",
        "schema",
        "system",
    ],
)
def test_two_existing_tasks_are_verified_before_any_runtime_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, defect: str
) -> None:
    installation = "75c2e784-dccd-47af-aeb7-cf5f8c627f65"
    image = "sha256:" + "a" * 64
    executable = tmp_path / "docker"
    executable.write_bytes(b"isolated fixture")
    executable.chmod(0o700)
    client = Mock(
        system="Darwin",
        daemon="isolated-daemon",
        project="fixture",
        cache=tmp_path / "cache",
        docker=str(executable),
        endpoint="unix:///isolated.sock",
    )
    values: dict[str, Any] = {"schema_version": True if defect == "schema" else 1}
    if defect in {"helper-image", "helper-update"}:
        values["helper_image"] = image
        if defect == "helper-update":
            values["previous_helper_image"] = "sha256:" + "c" * 64
    script = tmp_path / "operator.py"
    script.write_bytes(b"isolated public operator")
    script.chmod(0o600)
    for kind in tasks.PROVIDERS:
        state = tmp_path / kind
        state.mkdir(mode=0o700)
        values[kind] = {"image": image, "state": str(state)}
    request = tmp_path / "request.json"
    artifacts.save(request, values)
    monkeypatch.setattr(tasks, "extract", lambda *args: script)
    calls: list[tuple[str, str]] = []

    def invoke(
        selected: Path,
        state: Path,
        action: str,
        spec: Path | None = None,
        expected_helper: str | None = None,
    ) -> dict[str, Any]:
        calls.append((state.name, action))
        assert selected == script
        if spec is not None:
            document = json.loads(spec.read_bytes())
            assert document["consumer_owner"] == "advance-screening"
            assert "private" not in document
            assert document["image"] == image
            assert expected_helper == (
                "sha256:" + "c" * 64 if defect == "helper-update" else None
            )
        if (
            defect == "second-bind"
            and state.name == "telemetry"
            and action == "bind-delivery"
        ):
            raise ValueError("ASC_INSTALL_CERTIFICATE_OPERATOR_UNCONFIRMED")
        return {"healthy": True}

    monkeypatch.setattr(tasks, "invoke", invoke)
    commands: list[tuple[str, ...]] = []

    def command(*args: str) -> bytes:
        commands.append(args)
        if args[0] == "info":
            return b"isolated-daemon"
        if args[:2] == ("image", "inspect"):
            return json.dumps(
                {
                    "Id": image,
                    "Config": {"Labels": {"io.aelev.certificate-delivery": "1"}},
                }
            ).encode()
        if args[:2] == ("volume", "ls"):
            return b""
        if args[:2] == ("volume", "inspect"):
            role = args[2].removeprefix("fixture_")
            return json.dumps(
                {
                    "Driver": "local",
                    "Scope": "local",
                    "Options": {},
                    "Labels": {
                        "io.aelev.owner": (
                            "foreign"
                            if defect == "foreign-volume"
                            else "advance-screening"
                        ),
                        "io.aelev.installation": installation,
                        "io.aelev.project": "fixture",
                        "io.aelev.role": role,
                    },
                }
            ).encode()
        assert args[:2] == ("volume", "create") or args[0] == "run"
        return b""

    client.command.side_effect = command
    if defect == "system":
        client.system = "Linux"
    if defect not in {"none", "helper-image", "helper-update"}:
        with pytest.raises(ValueError):
            tasks.configure(client, installation, image, request)
        assert not any(action == "upgrade-delivery" for _, action in calls)
    else:
        assert tasks.configure(
            client,
            installation,
            "sha256:" + "b" * 64 if defect == "helper-image" else image,
            request,
        ) == {
            "sql_certificate_delivery_verified": True,
            "telemetry_certificate_delivery_verified": True,
        }
        assert calls[:2] == [("sql", "bind-delivery"), ("telemetry", "bind-delivery")]
        assert calls[2:] == [
            ("sql", "upgrade-delivery"),
            ("sql", "once"),
            ("telemetry", "upgrade-delivery"),
            ("telemetry", "once"),
        ]
    assert not any(
        args[0] in {"stop", "start", "restart", "update", "exec"} for args in commands
    )
