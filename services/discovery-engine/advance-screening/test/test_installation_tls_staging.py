"""Renewed staging leaves retain trust, identity, usage and exact replay."""

from __future__ import annotations

import base64
import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
import test_installation_egress_delivery as certificate_tests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from test_installation_docker import IMAGE, Engine
from test_installation_docker import docker as scoped_docker
from test_installation_egress_delivery import INSTALLATION, leaf
from test_installation_migration import IMAGE as MIGRATION_IMAGE
from test_installation_migration import Destination as MigrationDestination

from advance_screening import installation_material as material
from advance_screening import installation_tls_staging as staging
from advance_screening import installation_workflow as workflow
from advance_screening.installation_docker import Docker
from advance_screening.installation_egress_delivery import bundle
from advance_screening.installation_migration import stage
from advance_screening.installation_migration_material import transfer

delivery_fixture = certificate_tests.fixture


def separate_server_authority(
    key: ec.EllipticCurvePrivateKey | None = None, name: str = "server-only-ca"
) -> bytes:
    """A real peer-server CA deliberately cannot sign the client's leaf."""
    key = key or ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )


@pytest.fixture
def inputs(request: pytest.FixtureRequest, tmp_path: Path) -> dict[str, Any]:
    pki: dict[str, Any] = request.getfixturevalue("delivery_fixture")
    return {**pki, "root": tmp_path / "tls-stage"}


def prepare(data: dict[str, Any], role: str = "database") -> dict[str, Any]:
    before = {name: b"fixture-value" for name in material.FILES[role]}
    after = dict(before)
    issuers: dict[str, str] = {}
    for name, (key, ca) in staging.PAIRS[role].items():
        identity = "spiffe://fixture/advance/" + role + "/" + name
        server = role == "telemetry-sender" and name == "sender.crt"
        before[key] = after[key] = data["private"]
        if ca is not None:
            before[ca] = after[ca] = data["ca"]
        else:
            peer = {
                "status": "identity-ca.crt",
                "telemetry-client": "sender-ca.crt",
            }.get(role, "central-ca.crt")
            before[peer] = after[peer] = separate_server_authority()
            issuers[name] = base64.b64encode(data["ca"]).decode()
        before[name] = leaf(
            data["key"],
            data["issuer_key"],
            identity=identity,
            days=2,
            client=not server,
        )
        after[name] = leaf(
            data["key"],
            data["issuer_key"],
            identity=identity,
            days=7,
            client=not server,
        )
    root = data["root"]
    root.mkdir(mode=0o700)
    material.seed(root, bundle(INSTALLATION, role, before))
    return {**data, "role": role, "before": before, "after": after, "issuers": issuers}


def snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        p.name: (p.read_bytes(), p.stat().st_ino) for p in root.iterdir() if p.is_file()
    }


def run(data: dict[str, Any]) -> dict[str, Any]:
    return staging.refresh(
        data["root"],
        bundle(INSTALLATION, data["role"], data["after"]),
        INSTALLATION,
        issuers=data["issuers"],
    )


@pytest.mark.parametrize("role", sorted(staging.PAIRS))
def test_renewal_and_repeat_preserve_all_other_material(
    inputs: dict[str, Any], role: str
) -> None:
    data = prepare(inputs, role)
    before = snapshot(data["root"])
    assert run(data) == {"ready": True, "code": staging.CODE}
    after = snapshot(data["root"])
    for name in data["after"].keys() - staging.PAIRS[role].keys():
        assert after[name] == before[name]
    assert run(data) == {"ready": True, "code": staging.CODE}
    assert snapshot(data["root"]) == after


@pytest.mark.parametrize("role", ["telemetry-client", "telemetry-sender"])
def test_peer_trust_anchor_is_not_a_client_issuer(
    inputs: dict[str, Any], role: str
) -> None:
    data = prepare(inputs, role)
    before = snapshot(data["root"])
    data["issuers"] = {}
    with pytest.raises(ValueError, match="ISSUER_REQUIRED"):
        run(data)
    assert snapshot(data["root"]) == before
    leaf_name = "runtime.crt" if role == "telemetry-client" else "central-write.crt"
    peer = "sender-ca.crt" if role == "telemetry-client" else "central-ca.crt"
    data["issuers"] = {leaf_name: base64.b64encode(data["before"][peer]).decode()}
    with pytest.raises(ValueError, match="CERTIFICATE_REJECTED"):
        run(data)
    assert snapshot(data["root"]) == before
    data["issuers"] = {leaf_name: base64.b64encode(data["ca"]).decode()}
    assert run(data)["ready"] is True
    assert (data["root"] / peer).read_bytes() == data["before"][peer]


@pytest.mark.parametrize(
    "defect", ["key", "leaf", "base64", "extra", "role", "text", "large"]
)
def test_issuer_input_rejects_private_or_unscoped_material(
    inputs: dict[str, Any], defect: str
) -> None:
    value: Any = {"runtime.crt": base64.b64encode(inputs["ca"]).decode()}
    if defect == "key":
        value["runtime.crt"] = base64.b64encode(
            inputs["ca"] + inputs["private"]
        ).decode()
    elif defect == "leaf":
        value["runtime.crt"] = base64.b64encode(inputs["old"]).decode()
    elif defect == "base64":
        value["runtime.crt"] = "not base64"
    elif defect == "extra":
        value["unknown.crt"] = value["runtime.crt"]
    elif defect == "role":
        value = "wrong-type"
    elif defect == "text":
        value["runtime.crt"] = base64.b64encode(
            inputs["ca"] + b"unexpected data"
        ).decode()
    elif defect == "large":
        value["runtime.crt"] = "A" * 350001
    with pytest.raises(ValueError, match="ISSUERS_INVALID"):
        staging.issuer_candidates(value, "telemetry-client")


def test_candidate_chain_must_verify_both_leaves_with_one_issuer(
    inputs: dict[str, Any],
) -> None:
    data = prepare(inputs, "telemetry-client")
    before = snapshot(data["root"])
    foreign_key = ec.generate_private_key(ec.SECP256R1())
    foreign_ca = separate_server_authority(foreign_key, "fixture-ca")
    data["after"]["runtime.crt"] = leaf(
        data["key"],
        foreign_key,
        identity="spiffe://fixture/advance/telemetry-client/runtime.crt",
        days=7,
    )
    data["issuers"] = {
        "runtime.crt": base64.b64encode(data["ca"] + foreign_ca).decode()
    }
    with pytest.raises(ValueError, match="CERTIFICATE_REJECTED"):
        run(data)
    assert snapshot(data["root"]) == before


def test_migration_issuer_scope_is_checked_before_copy(
    inputs: dict[str, Any], tmp_path: Path
) -> None:
    docker = MigrationDestination()
    root = tmp_path / "operator"
    request: dict[str, Any] = {
        "inventory": docker.inventory,
        "helper_image": MIGRATION_IMAGE,
        "tls_issuers": {
            "telemetry-client": {"runtime.crt": base64.b64encode(inputs["ca"]).decode()}
        },
    }
    with pytest.raises(ValueError, match="TLS_STAGING_HELPER_REQUIRED"):
        stage(request, "engine", root, docker=docker)
    assert docker.tasks == [] and not root.exists()
    request["tls_issuers"] = {"unknown-role": {}}
    with pytest.raises(ValueError, match="TLS_STAGING_ISSUERS_INVALID"):
        stage(request, "engine", root, docker=docker)
    assert docker.tasks == [] and not root.exists()


def test_migration_repeat_binds_public_issuer_input(
    inputs: dict[str, Any], tmp_path: Path
) -> None:
    class Destination(MigrationDestination):
        def __init__(self) -> None:
            super().__init__()
            original = self._execute

            def execute(arguments: Any, payload: bytes | None) -> bytes:
                raw = original(arguments, payload)
                if list(arguments[:2]) == ["image", "inspect"]:
                    record = json.loads(raw)
                    record["Config"]["Labels"].update(
                        {
                            "io.aelev.asc.tls-staging-refresh": "1",
                            "io.aelev.asc.tls-staging-issuers": "1",
                        }
                    )
                    return json.dumps(record).encode()
                return raw

            self._execute = execute

        def volume_consumers(self, name: str) -> list[str]:
            del name
            return []

        def task(self, **kwargs: Any) -> bytes:
            if kwargs["module"] == "advance_screening.installation_tls_staging":
                return json.dumps({"ready": True, "code": staging.CODE}).encode()
            return super().task(**kwargs)

    docker = Destination()
    root = tmp_path / "operator"
    issuers = {
        "telemetry-client": {"runtime.crt": base64.b64encode(inputs["ca"]).decode()}
    }
    request: dict[str, Any] = {
        "inventory": docker.inventory,
        "helper_image": MIGRATION_IMAGE,
        "tls_issuers": issuers,
    }
    first = stage(request, "engine", root, docker=docker)
    files = {
        p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()
    }
    seeds = docker.tasks.count("seed")
    assert stage(request, "engine", root, docker=docker) == first
    assert docker.tasks.count("seed") == seeds
    changed = copy.deepcopy(request)
    changed["tls_issuers"]["telemetry-client"]["runtime.crt"] = base64.b64encode(
        inputs["ca"] + b"\n"
    ).decode()
    second = stage(changed, "engine", root, docker=docker)
    assert first["tls_issuers_sha256"] != second["tls_issuers_sha256"]
    assert len(list((root / "migration-material").iterdir())) == 2
    assert all((root / path).read_bytes() == raw for path, raw in files.items())


@pytest.mark.parametrize("role", ["telemetry-client", "telemetry-sender"])
def test_transfer_sends_issuer_only_to_the_tls_verifier(
    inputs: dict[str, Any], role: str
) -> None:
    data = prepare(inputs, role)
    document = bundle(INSTALLATION, role, data["after"])
    raw = json.dumps(document).encode()
    calls: list[dict[str, Any]] = []

    class Destination:
        installation_id = INSTALLATION

        def read_material(self, *_args: Any, **_kwargs: Any) -> bytes:
            return raw

        def volume(self, selected_role: str) -> str:
            assert selected_role == role
            return "owned-" + role

        def volume_consumers(self, _name: str) -> list[str]:
            return []

        def task(self, **kwargs: Any) -> bytes:
            calls.append(kwargs)
            if kwargs["module"] == "advance_screening.installation_tls_staging":
                received = json.loads(kwargs["payload"])
                issuers = received.pop("issuer_certificates")
                return json.dumps(
                    staging.refresh(
                        data["root"], received, INSTALLATION, issuers=issuers
                    )
                ).encode()
            action = kwargs["arguments"][0]
            if action == "initialize":
                return b""
            assert kwargs["payload"] == raw
            material.seed(data["root"], document, verify_only=action == "verify")
            return b'{"ready":true,"code":"ASC_INSTALL_MATERIAL_READY"}'

    result = transfer(
        cast(Docker, Destination()),
        {},
        image_id=IMAGE,
        role=role,
        refresh_tls=True,
        tls_issuers=data["issuers"],
    )
    assert result["source_changed"] is False
    assert result["runtime_switched"] is False
    assert (
        len(
            [
                c
                for c in calls
                if c["module"] == "advance_screening.installation_tls_staging"
            ]
        )
        == 1
    )


def test_workflow_passes_issuer_proof_to_the_canonical_migration(
    inputs: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_installation_workflow import setup

    document, docker, _, root = setup(tmp_path, monkeypatch)
    plan, inventory, _ = workflow.request(document)
    issuers = {
        "telemetry-client": {"runtime.crt": base64.b64encode(inputs["ca"]).decode()}
    }
    document["tls_issuers"] = issuers
    assert workflow.request(document)[0] == plan
    captured: list[dict[str, Any]] = []

    def stage_request(
        value: dict[str, Any], _daemon: str, _root: Path, **_kwargs: Any
    ) -> dict[str, Any]:
        captured.append(value)
        return {"ready": False}

    monkeypatch.setattr(workflow, "stage", stage_request)
    assert workflow.execute_phase(
        "credentials",
        docker,
        plan,
        inventory,
        {"installer": MIGRATION_IMAGE},
        "restore",
        "test-engine",
        root,
        issuers,
    ) == {"ready": False}
    assert captured == [
        {
            "inventory": inventory,
            "helper_image": MIGRATION_IMAGE,
            "tls_issuers": issuers,
        }
    ]


@pytest.mark.parametrize(
    "role,name",
    [
        ("database", "url"),
        ("database", "password"),
        ("database", "ca.crt"),
        ("database", "client.key"),
        ("telemetry-client", "runtime.key"),
        ("telemetry-client", "sender-ca.crt"),
        ("telemetry-sender", "health-ca.crt"),
        ("telemetry-sender", "central-ca.crt"),
        ("telemetry-sender", "local-write.key"),
    ],
)
def test_trust_key_password_and_endpoint_changes_are_rejected_before_write(
    inputs: dict[str, Any], role: str, name: str
) -> None:
    data = prepare(inputs, role)
    before = snapshot(data["root"])
    data["after"][name] = b"different-value"
    with pytest.raises(ValueError, match="TRUST_CHANGED"):
        run(data)
    assert snapshot(data["root"]) == before


@pytest.mark.parametrize(
    "defect", ["identity", "key", "usage", "issuer", "expired", "rollback", "ca"]
)
def test_changed_certificate_authority_or_profile_is_not_admitted(
    inputs: dict[str, Any], defect: str
) -> None:
    data = prepare(inputs)
    before = snapshot(data["root"])
    key, issuer = data["key"], data["issuer_key"]
    identity = "spiffe://fixture/advance/database/client.crt"
    if defect == "identity":
        identity += "/different"
    elif defect == "key":
        key = ec.generate_private_key(ec.SECP256R1())
    elif defect == "issuer":
        issuer = ec.generate_private_key(ec.SECP256R1())
    data["after"]["client.crt"] = (
        data["ca"]
        if defect == "ca"
        else leaf(
            key,
            issuer,
            identity=identity,
            days=-1 if defect == "expired" else 1 if defect == "rollback" else 7,
            client=defect != "usage",
        )
    )
    with pytest.raises(ValueError, match="CERTIFICATE_REJECTED"):
        run(data)
    assert snapshot(data["root"]) == before


def test_expired_old_leaf_can_receive_its_valid_renewal(inputs: dict[str, Any]) -> None:
    data = prepare(inputs)
    data["before"]["client.crt"] = leaf(
        data["key"],
        data["issuer_key"],
        identity="spiffe://fixture/advance/database/client.crt",
        days=-1,
    )
    material.seed(
        data["root"], bundle(INSTALLATION, "database", data["before"]), replace=True
    )
    assert run(data)["ready"] is True


def test_missing_material_and_unknown_files_remain_protected(
    inputs: dict[str, Any],
) -> None:
    data = prepare(inputs)
    (data["root"] / "unknown-admin-secret").write_bytes(b"untouched")
    before = snapshot(data["root"])
    with pytest.raises(ValueError, match="UNKNOWN_MATERIAL_PRESERVED"):
        run(data)
    assert snapshot(data["root"]) == before


def test_matching_source_and_external_destination_change_cannot_rebind_manifest(
    inputs: dict[str, Any],
) -> None:
    data = prepare(inputs)
    data["after"]["ca.crt"] = b"not-the-admitted-authority"
    for name, raw in data["after"].items():
        (data["root"] / name).write_bytes(raw)
    before = snapshot(data["root"])
    with pytest.raises(ValueError, match="MATERIAL_NOT_READY"):
        run(data)
    assert snapshot(data["root"]) == before


def test_external_leaf_change_cannot_rebind_a_partially_matching_manifest(
    inputs: dict[str, Any],
) -> None:
    data = prepare(inputs, "telemetry-sender")
    (data["root"] / "sender.crt").write_bytes(data["after"]["sender.crt"])
    before = snapshot(data["root"])
    with pytest.raises(ValueError, match="MANAGED_MATERIAL_CHANGED"):
        run(data)
    assert snapshot(data["root"]) == before


def test_interrupted_leaf_write_is_reconciled_without_rewriting_leaf(
    inputs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    data = prepare(inputs)
    original = material.atomic
    interrupted = [False]

    def atomic(path: Path, raw: bytes, mode: int = 0o600) -> None:
        original(path, raw, mode)
        if path == data["root"] / "client.crt" and not interrupted[0]:
            interrupted[0] = True
            raise OSError("lost acknowledgement")

    monkeypatch.setattr(material, "atomic", atomic)
    with pytest.raises(OSError, match="lost acknowledgement"):
        run(data)
    inode = (data["root"] / "client.crt").stat().st_ino
    assert run(data)["ready"] is True
    assert (data["root"] / "client.crt").stat().st_ino == inode
    marker = json.loads((data["root"] / ".asc-material.json").read_bytes())
    assert marker["pending"] == {}


def test_different_pending_renewal_is_not_replaced(
    inputs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    data = prepare(inputs)
    original = material.atomic

    def atomic(path: Path, raw: bytes, mode: int = 0o600) -> None:
        original(path, raw, mode)
        if path == data["root"] / "client.crt":
            raise OSError("interrupted")

    monkeypatch.setattr(material, "atomic", atomic)
    with pytest.raises(OSError):
        run(data)
    monkeypatch.setattr(material, "atomic", original)
    before = snapshot(data["root"])
    data["after"]["client.crt"] = leaf(
        data["key"],
        data["issuer_key"],
        identity="spiffe://fixture/advance/database/client.crt",
        days=10,
    )
    with pytest.raises(ValueError, match="OPERATION_CHANGED"):
        run(data)
    assert snapshot(data["root"]) == before


@pytest.mark.parametrize(
    "field,value",
    [
        ("installation_id", "00000000-0000-0000-0000-000000000000"),
        ("owner", "foreign"),
        ("role", "status"),
        ("schema_version", True),
    ],
)
def test_foreign_scope_is_rejected(
    inputs: dict[str, Any], field: str, value: object
) -> None:
    data = prepare(inputs)
    before = snapshot(data["root"])
    document = copy.deepcopy(bundle(INSTALLATION, "database", data["after"]))
    document[field] = value
    with pytest.raises(ValueError, match="SCOPE_INVALID"):
        staging.refresh(data["root"], document, INSTALLATION)
    assert snapshot(data["root"]) == before


@pytest.mark.parametrize(
    "defect",
    [
        None,
        "image",
        "args",
        "role",
        "payload",
        "size",
        "network",
        "routes",
        "root",
        "readonly",
        "initialize",
        "gpu",
    ],
)
def test_docker_tls_task_is_confined_to_one_owned_role(
    monkeypatch: pytest.MonkeyPatch, defect: str | None
) -> None:
    engine = Engine()
    docker = scoped_docker(engine)
    volume = docker.volume("database")
    original = docker.inspect

    def inspect(kind: str, name: str) -> dict[str, Any] | None:
        if kind == "image":
            return {
                "Id": name,
                "Config": {
                    "Labels": {
                        "io.aelev.asc.tls-staging-refresh": (
                            "0" if defect == "image" else "1"
                        )
                    }
                },
            }
        return original(kind, name)

    monkeypatch.setattr(docker, "inspect", inspect)
    kwargs: dict[str, Any] = {
        "image_id": IMAGE,
        "module": "advance_screening.installation_tls_staging",
        "arguments": [
            "--installation-id",
            docker.installation_id,
            "--role",
            "database",
        ],
        "payload": b"{}",
        "volumes": [(volume, "database", "/var/lib/aelev-material", False)],
    }
    if defect == "args":
        kwargs["arguments"] = ["--installation-id", INSTALLATION, "--role", "database"]
    elif defect == "role":
        kwargs["arguments"][-1] = "egress"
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
                "database",
                "/other" if defect == "root" else "/var/lib/aelev-material",
                defect == "readonly",
            )
        ]
    elif defect == "initialize":
        kwargs["initialize_root"] = True
    elif defect == "gpu":
        kwargs["gpu_id"] = (
            "GPU-"
            + "a" * 8
            + "-"
            + "b" * 4
            + "-"
            + "c" * 4
            + "-"
            + "d" * 4
            + "-"
            + "e" * 12
        )
    if defect is not None:
        with pytest.raises(
            ValueError,
            match=(
                "COMPUTE_GPU_SCOPE_INVALID"
                if defect == "gpu"
                else "TLS_STAGING_TASK_SCOPE_INVALID"
            ),
        ):
            docker.task(**kwargs)
        assert not any(command[0] == "run" for command in engine.commands)
    else:
        docker.task(**kwargs)
        command = next(command for command in engine.commands if command[0] == "run")
        assert command[command.index("--network") + 1] == "none"
        assert not any("docker.sock" in argument for argument in command)


@pytest.mark.parametrize("running", [False, True, None])
def test_transfer_never_refreshes_a_live_or_unconfirmed_consumer(
    inputs: dict[str, Any], running: bool | None
) -> None:
    data = prepare(inputs)
    before = snapshot(data["root"])
    document = bundle(INSTALLATION, "database", data["after"])
    raw = json.dumps(document).encode()
    tls_calls: list[str] = []

    class Destination:
        installation_id = INSTALLATION

        def read_material(self, *_args: Any, **_kwargs: Any) -> bytes:
            return raw

        def volume(self, role: str) -> str:
            assert role == "database"
            return "owned-database"

        def volume_consumers(self, name: str) -> list[str]:
            assert name == "owned-database"
            return ["a" * 64]

        def inspect(self, *_args: Any) -> dict[str, Any] | None:
            return None if running is None else {"State": {"Running": running}}

        def task(self, **kwargs: Any) -> bytes:
            if kwargs["module"] == "advance_screening.installation_tls_staging":
                tls_calls.append("refresh")
                return json.dumps(run(data)).encode()
            action = kwargs["arguments"][0]
            if action == "initialize":
                return b""
            material.seed(data["root"], document, verify_only=action == "verify")
            return b'{"ready":true,"code":"ASC_INSTALL_MATERIAL_READY"}'

    destination = cast(Docker, Destination())
    if running is False:
        assert (
            transfer(
                destination, {}, image_id=IMAGE, role="database", refresh_tls=True
            )["runtime_switched"]
            is False
        )
        assert tls_calls == ["refresh"]
    else:
        with pytest.raises(
            ValueError,
            match=(
                "CONSUMERS_CHANGED"
                if running is None
                else "EXISTING_MATERIAL_PRESERVED"
            ),
        ):
            transfer(destination, {}, image_id=IMAGE, role="database", refresh_tls=True)
        assert not tls_calls
        assert snapshot(data["root"]) == before


def test_interrupted_initial_seed_uses_only_the_original_seed(
    inputs: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = prepare(inputs)
    root = tmp_path / "first-seed"
    root.mkdir(mode=0o700)
    document = bundle(INSTALLATION, "database", data["after"])
    original = material.atomic
    failed = [False]

    def atomic(path: Path, raw: bytes, mode: int = 0o600) -> None:
        original(path, raw, mode)
        if path.parent == root and path.name == "ca.crt" and not failed[0]:
            failed[0] = True
            raise OSError("interrupted first seed")

    monkeypatch.setattr(material, "atomic", atomic)
    with pytest.raises(OSError):
        material.seed(root, document)
    assert staging.refresh(root, document, INSTALLATION)["ready"] is True
    material.seed(root, document, verify_only=True)
