"""Only the fixed approved operator runs; no CA or key is sent to the helper."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_egress as delivery  # noqa: E402
from asc_host_recovery import RecoveryOperator  # noqa: E402

INSTALLATION = "75c2e784-dccd-47af-aeb7-cf5f8c627f65"


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    provider, source, status = (
        tmp_path / name for name in ("provider", "source", "status")
    )
    for path in (provider, source, status):
        path.mkdir(mode=0o700)
    modules = {}
    for name in ("renewal.py", "provision.py", "authorization.py"):
        raw = b"# fixture operator, never actually executed\n"
        (provider / name).write_bytes(raw)
        modules[name] = hashlib.sha256(raw).hexdigest()
    ca = b"fixture-public-ca"
    (source / "ca.crt").write_bytes(ca)
    (source / "client.crt").write_bytes(b"fixture-public-certificate")
    value = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": INSTALLATION,
        "project": "asc-fixture",
        "daemon_id": "fixture-engine",
        "image_id": "sha256:" + "a" * 64,
        "identity": "spiffe://fixture.test/advance",
        "ca_sha256": hashlib.sha256(ca).hexdigest(),
        "provider_python": sys.executable,
        "provider_directory": str(provider),
        "provider_modules": modules,
        "provider_state": str(tmp_path / "provider-state"),
        "client_directory": str(source),
        "status_directory": str(status),
    }
    owner = {
        "io.aelev.owner": "advance-screening",
        "io.aelev.installation": INSTALLATION,
        "io.aelev.project": "asc-fixture",
    }
    client = Mock(
        spec=RecoveryOperator,
        project="asc-fixture",
        daemon="fixture-engine",
        endpoint="unix:///fixture/docker.sock",
        docker="/usr/bin/docker",
    )
    commands = []

    def command(*args: str) -> bytes:
        commands.append(args)
        if args[0] == "info":
            return b"fixture-engine\n"
        if args[:2] == ("image", "inspect"):
            return json.dumps(
                {
                    "Id": value["image_id"],
                    "Config": {"Labels": {"io.aelev.asc.egress-delivery": "1"}},
                }
            ).encode()
        assert args[:2] == ("volume", "inspect")
        role = args[2].removeprefix("asc-fixture_")
        return json.dumps(
            {
                "Driver": "local",
                "Scope": "local",
                "Options": None,
                "Labels": {**owner, "io.aelev.role": role},
            }
        ).encode()

    client.command.side_effect = command
    packets = []

    def runner(args: list[str], raw: bytes, timeout: float | None) -> bytes:
        assert (
            timeout is None
            and "--network" in args
            and args[args.index("--network") + 1] == "none"
        )
        assert args.count("--mount") == 2 and not any(
            "docker.sock" in a for a in args if a.startswith("type=")
        )
        assert not any("type=bind" in a for a in args)
        packet = json.loads(raw)
        packets.append(packet)
        assert "client.key" not in raw.decode() and "approval" not in raw.decode()
        return json.dumps(
            {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": INSTALLATION,
                "code": "ASC_INSTALL_EGRESS_DELIVERY_VERIFIED",
                "healthy": packet["client_status"]["healthy"],
                "rights_changed": False,
                "queue_resumed": False,
            }
        ).encode()

    client.runner = Mock(side_effect=runner)
    failed = [False]

    def renew(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        assert args == [
            sys.executable,
            str(provider / "renewal.py"),
            "once",
            "--state-directory",
            value["provider_state"],
        ]
        assert "timeout" not in kwargs and kwargs["capture_output"]
        public = {
            "schema_version": 1,
            "checked_at": time.time(),
            "healthy": not failed[0],
            "code": "APPROVAL_REVOKED" if failed[0] else "READY",
        }
        (status / "status.json").write_text(json.dumps(public))
        return subprocess.CompletedProcess(
            args, 1 if failed[0] else 0, b"", b"fixture output must not be relayed"
        )

    renewal = Mock(side_effect=renew)
    monkeypatch.setattr(delivery.subprocess, "run", renewal)
    return dict(
        value=value,
        client=client,
        packets=packets,
        failed=failed,
        renewal=renewal,
        provider=provider,
        source=source,
        commands=commands,
    )


def test_same_operator_and_two_owner_volumes_only(fixture: dict[str, Any]) -> None:
    assert delivery.once(fixture["value"], fixture["client"])["healthy"]
    assert fixture["packets"][0]["certificate_base64"] is not None


def test_revoke_delivers_failure_not_a_certificate(fixture: dict[str, Any]) -> None:
    fixture["failed"][0] = True
    assert not delivery.once(fixture["value"], fixture["client"])["healthy"]
    assert fixture["packets"][0]["certificate_base64"] is None
    assert fixture["packets"][0]["client_status"]["code"] == "APPROVAL_REVOKED"


def test_changed_provider_is_not_executed(fixture: dict[str, Any]) -> None:
    (fixture["provider"] / "renewal.py").write_bytes(b"unexpected code")
    with pytest.raises(ValueError, match="PROVIDER_CHANGED"):
        delivery.once(fixture["value"], fixture["client"])
    assert not fixture["renewal"].called and not fixture["client"].runner.called


def test_changed_trust_does_not_run_the_provider(fixture: dict[str, Any]) -> None:
    (fixture["source"] / "ca.crt").write_bytes(b"different public trust")
    with pytest.raises(ValueError, match="TRUST_CHANGED"):
        delivery.once(fixture["value"], fixture["client"])
    assert not fixture["renewal"].called and not fixture["client"].runner.called


def test_missing_output_cannot_reuse_old_success(fixture: dict[str, Any]) -> None:
    fixture["renewal"].side_effect = None
    fixture["renewal"].return_value = subprocess.CompletedProcess(
        [], 1, b"", b"private error fixture"
    )
    assert not delivery.once(fixture["value"], fixture["client"])["healthy"]
    assert (
        fixture["packets"][0]["client_status"]["code"]
        == "RENEWAL_EXECUTION_UNCONFIRMED"
    )
