"""Native plan discovery preserves the old mutating operator and task bytes."""

from __future__ import annotations

import hashlib
import json
import plistlib
import sys
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_egress_binding as binding  # noqa: E402
from asc_host_recovery import RecoveryOperator  # noqa: E402

INSTALLATION = "75c2e784-dccd-47af-aeb7-cf5f8c627f65"
IMAGE = "sha256:" + "a" * 64
PROVIDER = "sha256:" + "b" * 64


@pytest.fixture
def fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    cache, source, status, agents, state = (
        tmp_path / n for n in ("cache", "source", "status", "agents", "operator")
    )
    artifacts.owner_root(cache)
    for directory in (source, status, agents, state):
        directory.mkdir(mode=0o700)
    ca = b"fixture-public-ca"
    (source / "ca.crt").write_bytes(ca)
    content = {
        name: ("# original operator " + name + "\n").encode()
        for name in binding.packages.MODULES
    }
    release = hashlib.sha256(
        b"".join(name.encode() + content[name] for name in binding.packages.MODULES)
    ).hexdigest()
    original = state / ("runtime-" + release)
    original.mkdir(mode=0o700)
    for name, raw in content.items():
        (original / name).write_bytes(raw)
    label = (
        "com.aelev.egress-renewal."
        + hashlib.sha256(str(state).encode()).hexdigest()[:16]
    )
    definition = agents / (label + ".plist")
    task = {
        "Label": label,
        "ProgramArguments": [
            sys.executable,
            str(original / "renewal.py"),
            "once",
            "--state-directory",
            str(state),
        ],
        "RunAtLoad": True,
        "StartInterval": 60,
    }
    definition.write_bytes(plistlib.dumps(task))
    definition.chmod(0o600)
    value = {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": INSTALLATION,
        "code": "ASC_INSTALL_EGRESS_BINDING_PREPARED",
        "identity": "spiffe://fixture.test/advance",
        "ca_sha256": hashlib.sha256(ca).hexdigest(),
        "project": "fixture",
        "daemon_id": "fixture-engine",
        "image_id": IMAGE,
        "preparation_sha256": "c" * 64,
        "configuration_sha256": "d" * 64,
        "source_paths": {"egress": str(source), "egress-status": str(status)},
        "installation_ready": False,
        "queue_resumed": False,
    }
    public = {
        "owner": "public-egress-gateway",
        "schema_version": 1,
        "code": "EGRESS_RENEWAL_BINDING_VERIFIED",
        "identity": value["identity"],
        "ca_sha256": value["ca_sha256"],
        "scope_sha256": "e" * 64,
        "certificate_path": str(source / "client.crt"),
        "ca_path": str(source / "ca.crt"),
        "status_path": str(status / "status.json"),
    }
    client = Mock(
        spec=RecoveryOperator,
        cache=cache,
        project="fixture",
        daemon="fixture-engine",
        system="Darwin",
    )
    acquired, described = Mock(
        return_value=(PROVIDER, tmp_path / "new-public-provider", {})
    ), Mock(return_value=public)
    monkeypatch.setattr(binding.packages, "acquire", acquired)
    monkeypatch.setattr(binding, "describe", described)
    monkeypatch.setattr(binding, "agents_directory", lambda: agents)
    return dict(
        client=client,
        value=value,
        public=public,
        acquired=acquired,
        described=described,
        definition=definition,
        original=original,
        cache=cache,
        task=task,
        agents=agents,
    )


def prepare(data: dict[str, Any]) -> dict[str, Any]:
    return binding.prepare(data["value"], data["client"], INSTALLATION, PROVIDER)


def test_discovery_keeps_original_operator_and_exact_source_task(
    fixture: dict[str, Any],
) -> None:
    raw = fixture["definition"].read_bytes()
    result = prepare(fixture)
    assert Path(result["plan"]["provider_directory"]) == fixture["original"]
    assert result["plan"]["provider_directory"] != str(
        fixture["cache"] / "new-public-provider"
    )
    assert result["source_task"]["sha256"] == hashlib.sha256(raw).hexdigest()
    assert fixture["definition"].read_bytes() == raw
    assert all(
        result[k] is False
        for k in ("timer_changed", "installation_ready", "queue_resumed")
    )
    root = fixture["cache"] / ("egress-binding-" + INSTALLATION)
    pointer = (root / "current.json").read_bytes()
    assert prepare(fixture) == result
    assert (root / "current.json").read_bytes() == pointer
    assert binding.current(root)[1] == result
    fixture["client"].command.assert_not_called()


@pytest.mark.parametrize("case", ["identity", "trust", "source", "operator", "scope"])
def test_mismatched_evidence_never_changes_a_task(
    fixture: dict[str, Any], case: str
) -> None:
    raw = fixture["definition"].read_bytes()
    if case == "identity":
        fixture["public"]["identity"] += "/other"
    elif case == "trust":
        fixture["public"]["ca_sha256"] = "0" * 64
    elif case == "source":
        fixture["value"]["source_paths"]["egress"] += "/other"
    elif case == "operator":
        (fixture["original"] / "renewal.py").write_bytes(b"changed")
    else:
        fixture["described"].side_effect = ValueError(
            "ASC_INSTALL_EGRESS_APPROVED_SCOPE_CHANGED"
        )
    with pytest.raises(ValueError):
        prepare(fixture)
    assert fixture["definition"].read_bytes() == raw


def test_volume_source_requires_a_previous_native_binding(
    fixture: dict[str, Any],
) -> None:
    fixture["value"]["source_paths"] = {"egress": None, "egress-status": None}
    with pytest.raises(ValueError, match="PREVIOUS_BINDING_REQUIRED"):
        prepare(fixture)


def test_new_generation_keeps_old_plan_and_reuses_verified_native_paths(
    fixture: dict[str, Any],
) -> None:
    first = prepare(fixture)
    root = fixture["cache"] / ("egress-binding-" + INSTALLATION)
    old = next(root.glob("generation-*/plan.json"))
    before = old.read_bytes()
    fixture["value"]["source_paths"] = {"egress": None, "egress-status": None}
    fixture["value"]["preparation_sha256"] = "f" * 64
    second = prepare(fixture)
    assert first["plan"] == second["plan"]
    assert old.read_bytes() == before and len(list(root.glob("generation-*"))) == 2
    assert binding.current(root)[1] == second


@pytest.mark.parametrize("after_write", [False, True])
def test_selector_lost_reply_reconciles_the_same_generation(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    after_write: bool,
) -> None:
    original = artifacts.save
    attempts = [0]

    def interrupted(path: Path, value: dict[str, Any]) -> None:
        attempts[0] += 1
        if attempts[0] == 1:
            if after_write:
                original(path, value)
            raise ValueError("ASC_INSTALL_EGRESS_BINDING_UNCONFIRMED")
        original(path, value)

    monkeypatch.setattr(artifacts, "save", interrupted)
    with pytest.raises(ValueError, match="UNCONFIRMED"):
        prepare(fixture)
    selected = prepare(fixture)
    root = fixture["cache"] / ("egress-binding-" + INSTALLATION)
    assert len(list(root.glob("generation-*"))) == 1
    assert binding.current(root)[1] == selected
    assert attempts[0] == (1 if after_write else 2)


@pytest.mark.parametrize(
    "source,native,system,expected",
    [
        ("/owner/source", "/owner/source", "Darwin", True),
        ("/owner/other", "/owner/source", "Darwin", False),
        ("/run/desktop/mnt/host/c/owner/source", "C:/owner/source", "Windows", True),
        ("/unknown/c/owner/source", "C:/owner/source", "Windows", False),
    ],
)
def test_source_mapping_is_explicit(
    source: str, native: str, system: str, expected: bool
) -> None:
    assert binding.same_source(source, Path(native), system) is expected


def test_non_macos_legacy_migration_is_not_silently_guessed(
    fixture: dict[str, Any],
) -> None:
    fixture["client"].system = "Linux"
    with pytest.raises(ValueError, match="LEGACY_TASK_OS_UNSUPPORTED"):
        prepare(fixture)
    fixture["acquired"].assert_not_called()


def test_cli_drives_container_preparation_and_prints_no_private_plan(
    fixture: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import asc_host_control as control

    request = fixture["cache"] / "deployment-request.json"
    document = {
        "owner": "advance-screening",
        "schema_version": 1,
        "plan": {"installation_id": INSTALLATION},
        "restore_image": IMAGE,
    }
    artifacts.save(request, document)
    actor = Mock(spec=control.ControlRecovery)
    actor.stage.return_value = fixture["value"]
    constructor = Mock(return_value=actor)
    monkeypatch.setattr(control, "ControlRecovery", constructor)
    monkeypatch.setattr(
        binding, "RecoveryOperator", Mock(return_value=fixture["client"])
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "asc_host_egress_binding.py",
            "--request",
            str(request),
            "--cache",
            str(fixture["cache"]),
            "--endpoint",
            "unix:///fixture.sock",
            "--daemon-id",
            "fixture-engine",
            "--project",
            "fixture",
            "--installation-id",
            INSTALLATION,
            "--installer",
            IMAGE,
            "--provider-image",
            PROVIDER,
        ],
    )
    binding.main()
    value = json.loads(capsys.readouterr().out)
    assert set(value) == {
        "owner",
        "schema_version",
        "installation_id",
        "code",
        "timer_changed",
        "installation_ready",
        "queue_resumed",
    }
    assert not value["timer_changed"] and not value["installation_ready"]
    actor.ensure_operator.assert_called_once()
    actor.stage.assert_called_once_with(
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "action": "deployment-egress-prepare",
            "deployment": document,
        }
    )


@pytest.mark.parametrize("case", ["extra", "boolean", "path", "mismatched-ca-path"])
def test_public_description_is_closed(fixture: dict[str, Any], case: str) -> None:
    value = fixture["public"]
    if case == "extra":
        value["approval"] = "must-not-expose"
    elif case == "boolean":
        value["schema_version"] = True
    elif case == "path":
        value["status_path"] = "relative/status.json"
    else:
        value["ca_path"] = "/other/ca.crt"
    with pytest.raises(ValueError, match="DESCRIPTION_INVALID"):
        binding.projection(value)
