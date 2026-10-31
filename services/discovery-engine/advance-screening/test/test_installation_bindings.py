"""Read-only migration projections preserve exact identities and model admission."""

from __future__ import annotations

import copy
import io
import json
import tarfile
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from test_installation_plan import public_plan

from advance_screening import installation_bindings as bindings
from advance_screening import installation_inventory, qwen
from advance_screening.events import digest, encode
from advance_screening.installation_docker import Docker
from advance_screening.installation_plan import Plan
from advance_screening.installation_state import ROLES as STATE_ROLES
from advance_screening.model_runtime import ModelUnavailable
from advance_screening.qwen_release import release


def archive(
    files: list[tuple[str, bytes]], *, mode: int = 0o644, kind: bytes = tarfile.REGTYPE
) -> bytes:
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:") as target:
        for name, value in files:
            member = tarfile.TarInfo(name)
            member.mode, member.type, member.size = mode, kind, len(value)
            target.addfile(member, io.BytesIO(value))
    return stream.getvalue()


def fixture() -> tuple[Plan, dict[str, Any], dict[str, Any], bytes]:
    plan = Plan.model_validate(public_plan())
    source = json.loads(
        (Path(__file__).resolve().parents[1] / "model-lock.json").read_bytes()
    )
    raw = encode(
        release(
            source,
            {
                "owner": "advance-screening",
                "model_digest": source["models"][0]["sha256"],
                "binary_digest": "test-engine",
            },
            stand_heuristic=True,
        )
    )
    ui = {
        "owner": bindings.OWNER,
        "schema_version": 1,
        "keycloak_url": plan.identity.public_url,
        "keycloak_realm": plan.identity.realm,
        "keycloak_client_id": "old-ui",
        "platform_ui_origin": plan.observability.platform_url,
    }
    members: list[dict[str, Any]] = []
    for index, role in enumerate(sorted(installation_inventory.ROLES), 1):
        env = {
            "AELEV_ASC_ENVIRONMENT": plan.environment,
            "AELEV_ASC_MODE": "SERVICE",
            "AELEV_ASC_OIDC_CLIENT_ID": "old-swagger",
            "AELEV_ASC_OIDC_AUDIENCE": "advance-screening",
            "AELEV_ASC_OIDC_ISSUER": plan.identity.public_url
            + "/realms/"
            + plan.identity.realm,
            "AELEV_ASC_MODEL_DIGEST": digest(raw),
            "AELEV_ASC_MODEL_FILE": "/run/model/source.json",
        }
        if role == "status-publisher":
            env.update(
                {
                    "AELEV_ASC_PRESENTATION_UI_MODULE_ID": plan.installation_id,
                    "AELEV_ASC_PRESENTATION_UI_REALM": plan.identity.realm,
                    "AELEV_ASC_PRESENTATION_UI_URL": plan.observability.platform_url,
                    "AELEV_ASC_PRESENTATION_UI_IDENTITY_URL": (
                        plan.identity.operator_url
                    ),
                    "AELEV_ASC_PRESENTATION_UI_CLIENT_ID": "old-status",
                    "AELEV_ASC_PRESENTATION_UI_AUDIENCE": (
                        plan.observability.platform_audience
                    ),
                    "AELEV_ASC_PRESENTATION_UI_DESCRIPTION_REVISION": "7",
                    "AELEV_ASC_PRESENTATION_UI_INTERVAL_SECONDS": "30",
                    "AELEV_ASC_PRESENTATION_UI_TIMEOUT_SECONDS": "5",
                    "AELEV_ASC_PRESENTATION_UI_PUBLIC_URL": plan.control.ui_url,
                    "AELEV_ASC_PRESENTATION_UI_SWAGGER_URL": plan.control.api_url
                    + "/docs",
                }
            )
        members.append(
            {
                "role": role,
                "container_id": f"{index:064x}",
                "name": "existing-" + role,
                "image_id": "sha256:" + "a" * 64,
                "restart_policy": {"Name": "on-failure", "MaximumRetryCount": 2},
                "restart_count": 0,
                "environment": env,
                "mounts": (
                    []
                    if role == "ui"
                    else [{"target": "/run/model", "read_only": True}]
                ),
            }
        )
        for state_role, (owner_role, target) in STATE_ROLES.items():
            if role == owner_role:
                members[-1]["mounts"] = [
                    {
                        "type": "volume",
                        "source": "previous_" + state_role,
                        "target": target,
                        "read_only": False,
                    }
                ]
    inventory = {
        "owner": bindings.OWNER,
        "schema_version": 1,
        "installation_id": plan.installation_id,
        "source_project": plan.control.project,
        "containers": members,
    }
    return plan, inventory, ui, raw


def state_fixture(inventory: dict[str, Any]) -> dict[str, Any]:
    members = {row["role"]: row for row in inventory["containers"]}
    return {
        role: {
            "name": members[source_role]["mounts"][0]["source"],
            "driver": "local",
            "scope": "local",
            "created_at": "2026-10-16T05:25:04Z",
            "labels": {
                "com.docker.compose.project": "previous",
                "com.docker.compose.volume": role,
            },
            "source_role": source_role,
            "source_container_id": members[source_role]["container_id"],
            "target": target,
        }
        for role, (source_role, target) in STATE_ROLES.items()
    }


def test_archive_is_read_without_filesystem_extraction() -> None:
    raw = archive([("./assets/app.js", b"public")])
    assert bindings.archive_files(raw) == {"assets/app.js": b"public"}
    assert bindings.single_file(archive([("model.json", b"{}")]), "model.json") == b"{}"


@pytest.mark.parametrize(
    "name", ["../private", "/private", "a/../../private", "bad\nname"]
)
def test_archive_paths_are_bounded(name: str) -> None:
    with pytest.raises(ValueError, match="PUBLIC_ARCHIVE_INVALID"):
        bindings.archive_files(archive([(name, b"x")]))


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE])
def test_archive_links_and_special_files_are_rejected(kind: bytes) -> None:
    with pytest.raises(ValueError, match="PUBLIC_ARCHIVE_INVALID"):
        bindings.archive_files(archive([("unsafe", b"")], kind=kind))


@pytest.mark.parametrize("raw", [b"", b"corrupt", b"x" * (bindings.LIMIT + 1)])
def test_archive_size_and_format_are_checked(raw: bytes) -> None:
    with pytest.raises(ValueError, match="PUBLIC_ARCHIVE_INVALID"):
        bindings.archive_files(raw)


def test_duplicate_writable_or_oversized_members_are_rejected() -> None:
    for raw in (
        archive([("same", b"x"), ("./same", b"y")]),
        archive([("writable", b"x")], mode=0o666),
        archive([("large", b"x" * (2 * 1024**2 + 1))]),
    ):
        with pytest.raises(ValueError, match="PUBLIC_ARCHIVE_INVALID"):
            bindings.archive_files(raw)
    with pytest.raises(ValueError, match="PUBLIC_ARCHIVE_INVALID"):
        bindings.single_file(archive([("wrong", b"x")]), "wanted")


@pytest.mark.parametrize("fallback", ["literal", "runtime", "compiled"])
def test_legacy_initializer_is_recognised_without_evaluation(fallback: str) -> None:
    _, _, ui, _ = fixture()
    initializer = (
        '{url:"https://identity.example.invalid",realm:"aelev",clientId:"old-ui"}'
    )
    if fallback != "literal":
        initializer = (
            initializer.replace("url:", "url:c?.keycloak_url??")
            .replace("realm:", "realm:c?.keycloak_realm??")
            .replace("clientId:", "clientId:c?.keycloak_client_id??")
        )
    if fallback == "compiled":
        initializer = (
            initializer.replace(
                '"https://identity.example.invalid",',
                '"https://identity.example.invalid"??"https://default.invalid",',
            )
            .replace('"aelev",', '"aelev"??"default-realm",')
            .replace('"old-ui"}', '"old-ui"??"default-ui"}')
        )
    files = {"assets/main.js": initializer.encode()}
    assert bindings.legacy_ui(files, ui["platform_ui_origin"]) == ui
    files["assets/duplicate.js"] = initializer.encode()
    with pytest.raises(ValueError, match="UNRECOGNISED"):
        bindings.legacy_ui(files, ui["platform_ui_origin"])


@pytest.mark.parametrize(
    "expression",
    [
        '"old-ui"??"default"??"third"',
        '"old-ui"??getClient()',
        '"old-ui"||"default"',
        'getClient()??"old-ui"',
        '"old-ui"??"invalid\\q"',
        '"old-ui"??"raw\nnewline"',
    ],
)
def test_legacy_initializer_rejects_unrecognised_expressions(expression: str) -> None:
    files = {
        "assets/main.js": (
            '{url:"https://identity.example.invalid",realm:"aelev",clientId:'
            + expression
            + "}"
        ).encode()
    }
    with pytest.raises(ValueError, match="UI_SOURCE_UNRECOGNISED"):
        bindings.legacy_ui(files, "https://platform.example.invalid")


def test_ui_settings_reject_unknown_fields_and_credential_urls() -> None:
    _, _, ui, _ = fixture()
    for changed in (
        {**ui, "schema_version": True},
        {**ui, "password": "not-allowed"},
        {**ui, "keycloak_url": "https://user:private@idp.example.invalid"},
    ):
        with pytest.raises(ValueError, match="UI_SOURCE_INVALID"):
            bindings.checked_ui(changed)


def test_model_metadata_validation_never_starts_an_executor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, _, _, raw = fixture()
    client = Mock(side_effect=AssertionError("must not create a model client"))
    monkeypatch.setattr(qwen, "ModelClient", client)
    assert (
        qwen.verify_release(raw, digest(raw), environment="local")["admission"]
        == "STAND_HEURISTIC"
    )
    client.assert_not_called()
    with pytest.raises(ModelUnavailable, match="RELEASE_INVALID"):
        qwen.verify_release(raw, digest(raw), environment="production")
    with pytest.raises(ModelUnavailable, match="DIGEST_MISMATCH"):
        qwen.verify_release(raw, digest(b"other"), environment="local")


def test_projection_preserves_old_clients_and_exact_release() -> None:
    plan, inventory, ui, raw = fixture()
    selected = bindings.derive(inventory, ui, raw, {"model_release": digest(raw)})
    overrides = selected.overrides(plan)
    assert overrides["AELEV_ASC_OIDC_CLIENT_ID"] == "old-swagger"
    assert overrides["AELEV_ASC_UI_OIDC_CLIENT_ID"] == "old-ui"
    assert overrides["AELEV_ASC_PRESENTATION_UI_CLIENT_ID"] == "old-status"
    assert overrides["AELEV_ASC_MODEL_DIGEST"] == digest(raw)
    assert selected.release == raw
    assert "QUALITY_ADMITTED" not in selected.document.decode()


def test_docker_leading_slash_is_normalized_only_in_source_instance_name() -> None:
    _, inventory, ui, raw = fixture()
    for row in inventory["containers"]:
        row["name"] = "/" + row["name"]
    selected = bindings.derive(inventory, ui, raw, {})
    document = json.loads(selected.document)
    for role, row in document["source_instances"].items():
        assert row["name"] == "existing-" + role
    assert all(row["name"].startswith("/") for row in inventory["containers"])


@pytest.mark.parametrize("defect", ["client", "issuer", "model", "module", "roles"])
def test_inconsistent_sources_cannot_become_bindings(defect: str) -> None:
    _, inventory, ui, raw = fixture()
    members = {row["role"]: row for row in inventory["containers"]}
    if defect == "client":
        members["worker"]["environment"]["AELEV_ASC_OIDC_CLIENT_ID"] = "new-client"
    elif defect == "issuer":
        members["api"]["environment"]["AELEV_ASC_OIDC_ISSUER"] = "https://other.invalid"
    elif defect == "model":
        members["trainer"]["environment"]["AELEV_ASC_MODEL_DIGEST"] = digest(
            b"different"
        )
    elif defect == "module":
        members["status-publisher"]["environment"][
            "AELEV_ASC_PRESENTATION_UI_MODULE_ID"
        ] = "other"
    else:
        inventory["containers"].pop()
    with pytest.raises(ValueError, match="EXISTING_BINDINGS_"):
        bindings.derive(inventory, ui, raw, {})


def test_existing_projection_rejects_implicit_scope_change() -> None:
    plan, inventory, ui, raw = fixture()
    selected = bindings.derive(inventory, ui, raw, {})
    value = copy.deepcopy(plan.public())
    value["control"]["ui_url"] = "http://127.0.0.1:18086"
    with pytest.raises(ValueError, match="SCOPE_CHANGE_REQUIRES_PLAN"):
        selected.overrides(Plan.model_validate(value))


@pytest.mark.parametrize(
    "changed", ["none", "model", "nginx", "inventory", "malformed"]
)
def test_capture_checks_two_identical_reads(
    monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    plan, inventory, ui, raw = fixture()
    docker = Mock(
        spec=Docker, installation_id=plan.installation_id, project=plan.control.project
    )
    calls: list[str] = []

    def read(source: dict[str, Any], kind: str) -> bytes:
        calls.append(kind)
        if kind == "ui-assets":
            return archive(
                [
                    (
                        "runtime-config.json",
                        b"invalid-json" if changed == "malformed" else encode(ui),
                    )
                ]
            )
        if kind == "ui-nginx":
            origin = (
                "https://other.invalid"
                if changed == "nginx"
                else ui["platform_ui_origin"]
            )
            return archive(
                [("default.conf", f"frame-ancestors 'self' {origin};".encode())]
            )
        content = (
            raw + b" " if changed == "model" and source["role"] == "trainer" else raw
        )
        return archive([("source.json", content)])

    docker.read_public.side_effect = read
    states = state_fixture(inventory)
    from test_installation_networks import network_fixture

    monkeypatch.setattr(
        bindings, "capture_networks", Mock(return_value=network_fixture())
    )

    def inspect(_kind: str, name: str) -> dict[str, Any]:
        value = next(value for value in states.values() if value["name"] == name)
        return {
            "Name": name,
            "Driver": value["driver"],
            "Scope": value["scope"],
            "CreatedAt": value["created_at"],
            "Labels": value["labels"],
        }

    docker.inspect.side_effect = inspect

    def consumers(name: str) -> list[str]:
        return [
            next(
                value["source_container_id"]
                for value in states.values()
                if value["name"] == name
            )
        ]

    docker.volume_consumers.side_effect = consumers
    inventories = Mock(
        side_effect=(
            [inventory, {}] if changed == "inventory" else [inventory, inventory]
        )
    )
    monkeypatch.setattr(bindings, "collect", inventories)
    if changed != "none":
        with pytest.raises(ValueError, match="SOURCE_|MODEL_CHANGED"):
            bindings.capture(docker, inventory)
    else:
        result = bindings.capture(docker, inventory)
        assert result.release == raw
        assert calls == ["ui-assets", "ui-nginx", "model-release", "model-release"] * 2


def test_docker_public_copy_is_fixed_path_and_read_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan, inventory, _, _ = fixture()
    snapshot = next(row for row in inventory["containers"] if row["role"] == "worker")
    calls: list[list[str]] = []

    def execute(args: Any, payload: bytes | None) -> bytes:
        assert payload is None
        command = list(args)
        calls.append(command)
        if command[0] == "info":
            return b'{"ID":"test-engine","OSType":"linux"}'
        if command[:2] == ["container", "inspect"]:
            return b"{}"
        assert command == [
            "cp",
            snapshot["container_id"] + ":/run/model/source.json",
            "-",
        ]
        return b"public-archive"

    checked = Mock(return_value=snapshot)
    monkeypatch.setattr(installation_inventory, "container", checked)
    owner = Docker(
        plan.control.project, plan.installation_id, "test-engine", executor=execute
    )
    assert owner.read_public(snapshot, "model-release") == b"public-archive"
    assert checked.call_count == 2
    assert all(args[0] in {"info", "container", "cp"} for args in calls)
    checked.side_effect = [snapshot, {}]
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        owner.read_public(snapshot, "model-release")
    snapshot["environment"]["AELEV_ASC_MODEL_FILE"] = "/run/secrets/private.json"
    before = len(calls)
    with pytest.raises(ValueError, match="PUBLIC_SOURCE_NOT_MOUNTED"):
        owner.read_public(snapshot, "model-release")
    with pytest.raises(ValueError, match="PUBLIC_SOURCE_SCOPE_INVALID"):
        owner.read_public(snapshot, "arbitrary")
    assert len(calls) == before
