"""A renewed staged leaf cannot change trust, scope or the durable input."""

from __future__ import annotations

import base64
import copy
import json
import os
import subprocess
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import test_installation_egress_delivery as certificate_tests
from cryptography.hazmat.primitives.asymmetric import ec
from test_installation_docker import IMAGE, Engine
from test_installation_docker import docker as scoped_docker
from test_installation_egress_delivery import IDENTITY, INSTALLATION, leaf

from advance_screening import installation_docker as transport
from advance_screening import installation_egress_staging as staging
from advance_screening import installation_material as material
from advance_screening.installation_egress_delivery import bundle
from advance_screening.json_codec import encode

# Register the existing real-certificate fixture without duplicating its PKI.
delivery_fixture = certificate_tests.fixture


@pytest.fixture
def inputs(request: pytest.FixtureRequest) -> dict[str, Any]:
    data: dict[str, Any] = request.getfixturevalue("delivery_fixture")
    now = datetime.now(UTC)
    old_grant = {
        "scope": {"public_read": True, "bytes": 131072},
        "expires_at": (now + timedelta(days=2)).isoformat(),
    }
    new_grant = {**old_grant, "expires_at": (now + timedelta(days=7)).isoformat()}
    before = {
        "ca.crt": data["ca"],
        "client.key": data["private"],
        "client.crt": data["old"],
        "grant.json": json.dumps(old_grant).encode(),
    }
    material.seed(data["egress"], bundle(INSTALLATION, "egress", before))
    after = {
        **before,
        "client.crt": data["new"],
        "grant.json": json.dumps(new_grant).encode(),
    }
    return {**data, "before": before, "after": after, "grant": new_grant}


def run(data: dict[str, Any], *, target: Path | None = None) -> dict[str, Any]:
    return staging.refresh(
        target or data["egress"],
        bundle(INSTALLATION, "egress", data["after"]),
        INSTALLATION,
    )


def snapshot(root: Path) -> dict[str, tuple[bytes, int, int]]:
    return {
        p.name: (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns)
        for p in root.iterdir()
        if p.is_file() and not p.is_symlink()
    }


@pytest.mark.skipif(
    not os.environ.get("AELEV_ASC_TEST_DOCKER_STAGING_IMAGE"),
    reason="Requires an explicitly selected local staging helper image and daemon",
)
def test_actual_docker_cli_renewal_repeat_and_scope_rejection(
    inputs: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    image = os.environ["AELEV_ASC_TEST_DOCKER_STAGING_IMAGE"]
    endpoint = os.environ["AELEV_ASC_TEST_DOCKER_ENDPOINT"]
    daemon = os.environ["AELEV_ASC_TEST_DOCKER_DAEMON"]

    original_run = subprocess.run

    def routed(
        arguments: Sequence[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[bytes]:
        assert list(arguments[:3]) == [
            "docker",
            "--host",
            "unix:///var/run/docker.sock",
        ]
        # Exercise the production executor and its closed diagnostic parser;
        # only route its fixed container socket to the explicit host endpoint.
        if arguments[3] == "run":
            kwargs["timeout"] = None
        return cast(
            subprocess.CompletedProcess[bytes],
            original_run(["docker", "--host", endpoint, *arguments[3:]], **kwargs),
        )

    monkeypatch.setattr(transport.subprocess, "run", routed)

    project = "asc-egress-staging-proof-" + uuid.uuid4().hex[:12]
    docker = transport.Docker(project, INSTALLATION, daemon)
    selected = docker.inspect("image", image)
    assert selected is not None
    assert selected["Id"] == image
    assert selected["Config"]["Labels"]["io.aelev.asc.egress-staging-refresh"] == "1"
    volume = docker.volume("egress")
    mount = [(volume, "egress", "/var/lib/aelev-material", False)]

    def invoke(module: str, arguments: list[str], document: dict[str, Any]) -> bytes:
        return docker.task(
            image_id=image,
            module="advance_screening." + module,
            arguments=arguments,
            volumes=mount,
            payload=encode(document),
        )

    before = bundle(INSTALLATION, "egress", inputs["before"])
    after = bundle(INSTALLATION, "egress", inputs["after"])
    try:
        docker.task(
            image_id=image,
            module="advance_screening.installation_material",
            arguments=[
                "initialize",
                "--root",
                "/var/lib/aelev-material",
                "--role",
                "egress",
            ],
            volumes=mount,
            initialize_root=True,
        )
        invoke(
            "installation_material",
            ["seed", "--root", "/var/lib/aelev-material"],
            before,
        )
        for _ in range(2):
            result = invoke(
                "installation_egress_staging",
                ["--installation-id", INSTALLATION],
                after,
            )
            assert json.loads(result) == {"ready": True, "code": staging.CODE}
        verify = ["verify", "--root", "/var/lib/aelev-material"]
        assert json.loads(invoke("installation_material", verify, after))["ready"]
        rejected = copy.deepcopy(inputs["after"])
        rejected["grant.json"] = encode(
            {**inputs["grant"], "scope": {"public_read": False}}
        )
        with pytest.raises(
            ValueError, match="^ASC_INSTALL_EGRESS_STAGING_GRANT_CHANGED$"
        ):
            invoke(
                "installation_egress_staging",
                ["--installation-id", INSTALLATION],
                bundle(INSTALLATION, "egress", rejected),
            )
        assert json.loads(invoke("installation_material", verify, after))["ready"]
    finally:
        docker.require_owned("volume", volume, "egress")
        assert not docker.volume_consumers(volume)
        transport.execute(["volume", "rm", volume], None)


def test_real_renewal_updates_only_leaf_and_expiry_and_repeat_writes_nothing(
    inputs: dict[str, Any],
) -> None:
    before = snapshot(inputs["egress"])
    assert run(inputs) == {"ready": True, "code": staging.CODE}
    current = snapshot(inputs["egress"])
    for key in ("ca.crt", "client.key"):
        assert current[key] == before[key]
    for name, raw in inputs["after"].items():
        assert current[name][0] == raw
    assert run(inputs)["ready"]
    assert snapshot(inputs["egress"]) == current


def test_empty_destination_is_left_for_the_original_nonreplacing_seed(
    inputs: dict[str, Any], tmp_path: Path
) -> None:
    root = tmp_path / "empty"
    root.mkdir(mode=0o700)
    assert run(inputs, target=root)["ready"]
    assert list(root.iterdir()) == []


@pytest.mark.parametrize(
    "defect",
    [
        "ca",
        "key",
        "identity",
        "signature",
        "eku",
        "shorter",
        "expired",
        "scope",
        "scope-type",
        "grant-shorter",
        "grant-expired",
        "grant-naive",
        "grant-duplicate",
        "grant-nonfinite",
        "grant-missing",
        "unknown-file",
    ],
)
def test_unapproved_change_does_not_modify_staged_files(
    inputs: dict[str, Any], defect: str
) -> None:
    before = snapshot(inputs["egress"])
    if defect in {"ca", "key"}:
        inputs["after"]["ca.crt" if defect == "ca" else "client.key"] = b"different"
    elif defect in {"identity", "signature", "eku", "shorter", "expired"}:
        inputs["after"]["client.crt"] = leaf(
            inputs["key"],
            (
                ec.generate_private_key(ec.SECP256R1())
                if defect == "signature"
                else inputs["issuer_key"]
            ),
            identity=IDENTITY + "/other" if defect == "identity" else IDENTITY,
            client=defect != "eku",
            days=1 if defect == "shorter" else -1 if defect == "expired" else 7,
        )
    elif defect == "grant-missing":
        inputs["after"].pop("grant.json")
    elif defect == "unknown-file":
        inputs["after"]["unknown.key"] = b"not-admitted"
    else:
        value = copy.deepcopy(inputs["grant"])
        if defect in {"scope", "scope-type"}:
            value["scope"]["public_read"] = False if defect == "scope" else 1
        elif defect == "grant-shorter":
            value["expires_at"] = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        elif defect == "grant-expired":
            value["expires_at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
        elif defect == "grant-naive":
            value["expires_at"] = "2030-01-01T00:00:00"
        raw = json.dumps(value).encode()
        if defect == "grant-duplicate":
            raw = raw[:-1] + b',"scope":{}}'
        if defect == "grant-nonfinite":
            raw = raw.replace(b"131072", b"NaN")
        inputs["after"]["grant.json"] = raw
    with pytest.raises((ValueError, TypeError)):
        run(inputs)
    assert snapshot(inputs["egress"]) == before


@pytest.mark.parametrize("defect", ["owner", "uuid", "schema", "role", "source-uuid"])
def test_wrong_binding_never_adopts_the_staged_material(
    inputs: dict[str, Any], defect: str
) -> None:
    root = inputs["egress"]
    if defect == "source-uuid":
        value = bundle(
            "5fc1d294-168e-4bb0-9ca2-de3961a4a26e", "egress", inputs["after"]
        )
    else:
        value = bundle(INSTALLATION, "egress", inputs["after"])
        path = root / ".asc-material.json"
        marker = json.loads(path.read_bytes())
        key, change = {
            "owner": ("owner", "other"),
            "uuid": ("installation_id", "5fc1d294-168e-4bb0-9ca2-de3961a4a26e"),
            "schema": ("schema_version", True),
            "role": ("role", "database"),
        }[defect]
        marker[key] = change
        path.write_bytes(json.dumps(marker).encode())
    before = snapshot(root)
    with pytest.raises(ValueError):
        staging.refresh(root, value, INSTALLATION)
    assert snapshot(root) == before


def test_interrupted_leaf_then_grant_write_resumes_only_same_input(
    inputs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    original = material.atomic
    once = [False]
    root = inputs["egress"]

    def interrupted(path: Path, raw: bytes, mode: int = 0o600) -> None:
        if path == root / "grant.json" and not once[0]:
            once[0] = True
            raise OSError("isolated interrupted write")
        original(path, raw, mode)

    monkeypatch.setattr(material, "atomic", interrupted)
    with pytest.raises(OSError):
        run(inputs)
    assert (root / "client.crt").read_bytes() == inputs["after"]["client.crt"]
    partial = snapshot(root)
    different = copy.deepcopy(inputs)
    different["after"]["grant.json"] = json.dumps(
        {**inputs["grant"], "expires_at": "2031-01-01T00:00:00+00:00"}
    ).encode()
    with pytest.raises(ValueError, match="OPERATION_CHANGED"):
        run(different)
    assert snapshot(root) == partial
    assert run(inputs)["ready"]
    assert not json.loads((root / ".asc-material.json").read_bytes())["pending"]


def test_lost_ack_after_committed_replacement_does_not_replace_again(
    inputs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    original = staging.seed
    once = [False]

    def seed(root: Path, document: dict[str, Any], **kwargs: Any) -> None:
        original(root, document, **kwargs)
        if root == inputs["egress"] and kwargs.get("replace") and not once[0]:
            once[0] = True
            raise OSError("isolated lost acknowledgement")

    monkeypatch.setattr(staging, "seed", seed)
    with pytest.raises(OSError):
        run(inputs)
    current = snapshot(inputs["egress"])
    assert run(inputs)["ready"]
    assert snapshot(inputs["egress"]) == current


def test_interrupted_initial_seed_uses_original_nonreplacing_recovery(
    inputs: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "first-seed"
    root.mkdir(mode=0o700)
    original = material.atomic
    once = [False]

    def interrupted(path: Path, raw: bytes, mode: int = 0o600) -> None:
        if path == root / "client.crt" and not once[0]:
            once[0] = True
            raise OSError("isolated first seed interruption")
        original(path, raw, mode)

    monkeypatch.setattr(material, "atomic", interrupted)
    document = bundle(INSTALLATION, "egress", inputs["after"])
    with pytest.raises(OSError):
        material.seed(root, document)
    assert not json.loads((root / ".asc-material.json").read_bytes())["files"]
    assert run(inputs, target=root)["ready"]
    material.seed(root, document, verify_only=True)


def test_altered_key_in_both_input_and_destination_cannot_bypass_old_manifest(
    inputs: dict[str, Any],
) -> None:
    raw = b"not-the-admitted-key"
    inputs["after"]["client.key"] = raw
    (inputs["egress"] / "client.key").write_bytes(raw)
    before = snapshot(inputs["egress"])
    with pytest.raises(ValueError, match="TRUST_CHANGED"):
        run(inputs)
    assert snapshot(inputs["egress"]) == before


@pytest.mark.parametrize(
    "module",
    [
        "advance_screening.installation_material",
        "advance_screening.installation_migration_material",
        "advance_screening.installation_egress_staging",
        "advance_screening.installation_tls_staging",
    ],
)
@pytest.mark.parametrize("unsafe", [False, True])
def test_docker_propagates_only_closed_material_error_codes(
    monkeypatch: pytest.MonkeyPatch, module: str, unsafe: bool
) -> None:
    code = "ASC_INSTALL_EXISTING_MATERIAL_PRESERVED"
    error = {"code": code, **({"private": "must-not-escape"} if unsafe else {})}

    def failed(*_args: Any, **_kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(
            returncode=1, stdout=b"", stderr=json.dumps(error).encode()
        )

    monkeypatch.setattr(
        transport.subprocess,
        "run",
        failed,
    )
    with pytest.raises(ValueError) as caught:
        transport.execute(["run", "--rm", "-m", module], None)
    assert str(caught.value) == (
        "ASC_INSTALL_DOCKER_OPERATION_FAILED" if unsafe else code
    )


def test_bundle_never_returns_private_material(inputs: dict[str, Any]) -> None:
    result = json.dumps(run(inputs)).encode()
    assert b"PRIVATE" not in result
    assert base64.b64encode(inputs["private"]) not in result


@pytest.mark.parametrize("defect", ["symlink", "hardlink", "permissions", "extra"])
def test_unsafe_staged_file_is_not_repaired(
    inputs: dict[str, Any], tmp_path: Path, defect: str
) -> None:
    root = inputs["egress"]
    path = root / "client.crt"
    if defect == "symlink":
        path.unlink()
        path.symlink_to(root / "ca.crt")
    elif defect == "hardlink":
        import os

        os.link(path, tmp_path / "linked")
    elif defect == "permissions":
        path.chmod(0o644)
    else:
        (root / "unknown").write_bytes(b"retain")
    before = snapshot(root)
    with pytest.raises((OSError, ValueError)):
        run(inputs)
    assert snapshot(root) == before


def test_empty_public_directory_is_not_admitted(
    inputs: dict[str, Any], tmp_path: Path
) -> None:
    root = tmp_path / "public"
    root.mkdir(mode=0o755)
    with pytest.raises(ValueError, match="ROOT_UNSAFE"):
        run(inputs, target=root)
    assert not list(root.iterdir())


@pytest.mark.parametrize(
    "defect",
    [
        None,
        "image",
        "args",
        "payload",
        "size",
        "network",
        "routes",
        "root",
        "readonly",
        "initialize",
    ],
)
def test_docker_task_is_confined_to_one_owned_staging_volume(
    monkeypatch: pytest.MonkeyPatch, defect: str | None
) -> None:
    engine = Engine()
    docker = scoped_docker(engine)
    volume = docker.volume("egress")
    original = docker.inspect

    def inspect(kind: str, name: str) -> dict[str, Any] | None:
        if kind == "image":
            return {
                "Id": name,
                "Config": {
                    "Labels": {
                        "io.aelev.asc.egress-staging-refresh": (
                            "0" if defect == "image" else "1"
                        )
                    }
                },
            }
        return original(kind, name)

    monkeypatch.setattr(docker, "inspect", inspect)
    kwargs: dict[str, Any] = {
        "image_id": IMAGE,
        "module": "advance_screening.installation_egress_staging",
        "arguments": ["--installation-id", docker.installation_id],
        "payload": b"{}",
        "volumes": [(volume, "egress", "/var/lib/aelev-material", False)],
    }
    if defect == "args":
        kwargs["arguments"] = ["--installation-id", INSTALLATION]
    elif defect == "payload":
        kwargs["payload"] = None
    elif defect == "size":
        kwargs["payload"] = b"x" * (2 * 1024**2 + 1)
    elif defect == "network":
        kwargs["network_role"] = "access"
    elif defect == "routes":
        kwargs["routes"] = {"outside": "host-gateway"}
    elif defect in {"root", "readonly"}:
        kwargs["volumes"] = [
            (
                volume,
                "egress",
                "/other" if defect == "root" else "/var/lib/aelev-material",
                defect == "readonly",
            )
        ]
    elif defect == "initialize":
        kwargs["initialize_root"] = True
    if defect is not None:
        with pytest.raises(ValueError, match="STAGING_TASK_SCOPE_INVALID"):
            docker.task(**kwargs)
        assert not any(c[0] == "run" for c in engine.commands)
    else:
        docker.task(**kwargs)
        command = next(c for c in engine.commands if c[0] == "run")
        assert command[command.index("--network") + 1] == "none"
        assert command[command.index("--user") + 1] == "10001:10001"
        assert not any("docker.sock" in item for item in command)
