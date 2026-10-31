"""Durable initial SSO effects, lost replies and revocation preservation."""

from __future__ import annotations

import base64
import copy
import json
import urllib.parse
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from test_installation_plan import public_plan

from advance_screening import installation_sso as sso
from advance_screening import oidc_provision as oidc
from advance_screening.installation_journal import Journal
from advance_screening.installation_material import seed, verified_files
from advance_screening.installation_plan import Plan


class IdentityAPI:
    def __init__(self, spec: dict[str, Any]) -> None:
        self.spec = spec
        self.clients: dict[str, dict[str, Any]] = {}
        self.users: object = [
            {"id": "operator-1", "enabled": True, "username": "platform-operator"}
        ]
        self.role: dict[str, Any] | None = {
            "id": "role-1",
            "name": oidc.OPERATOR_ROLE,
            "clientRole": False,
            "composite": False,
        }
        self.grants: dict[str, list[dict[str, Any]]] = {}
        self.mutations: list[tuple[str, object]] = []
        self.lose_after: str | None = None
        self.lose_before: str | None = None

    def insert_client(self, name: str) -> None:
        client = copy.deepcopy(self.spec["clients"][name])
        client["id"] = "client-" + name
        client["attributes"]["realm_client"] = "false"
        client["protocolMappers"][0]["id"] = "server-generated"
        client["defaultClientScopes"].reverse()
        self.clients[client["clientId"]] = client

    def call(self, _: object, url: str, **kwargs: Any) -> tuple[int, object]:
        method = kwargs.get("method", "GET")
        body: Any = kwargs.get("body")
        if url.endswith("/token"):
            return 200, {"access_token": "fixture-access-token"}
        suffix = url.split("/admin/realms/" + self.spec["realm"], 1)[1]
        parsed = urllib.parse.urlsplit(suffix)
        path = parsed.path
        if path == "/users":
            return 200, copy.deepcopy(self.users)
        if path == "/client-scopes":
            return 200, [
                {"name": name, "id": name} for name in oidc.DEFAULT_CLIENT_SCOPES
            ]
        if path.startswith("/roles/"):
            return (
                (200, copy.deepcopy(self.role))
                if self.role is not None
                else (404, None)
            )
        if path == "/clients" and method == "GET":
            name = urllib.parse.parse_qs(parsed.query)["clientId"][0]
            return 200, (
                [copy.deepcopy(self.clients[name])] if name in self.clients else []
            )
        if path.startswith("/clients/") and not path.endswith("/scope-mappings/realm"):
            client = next(
                (v for v in self.clients.values() if v["id"] == path.rsplit("/", 1)[1]),
                None,
            )
            return (200, copy.deepcopy(client)) if client else (404, None)
        if method == "GET" and path.endswith(
            ("/scope-mappings/realm", "/role-mappings/realm")
        ):
            return 200, copy.deepcopy(self.grants.get(path, []))
        assert method == "POST", (method, path)
        if self.lose_before == path:
            self.lose_before = None
            raise TimeoutError("fixture uncertain provider response")
        self.mutations.append((path, copy.deepcopy(body)))
        if path == "/roles":
            self.role = {
                **body,
                "id": "role-1",
                "composite": False,
                "clientRole": False,
            }
        elif path == "/clients":
            name = next(
                name
                for name, client in self.spec["clients"].items()
                if client["clientId"] == body["clientId"]
            )
            assert body["clientId"] not in self.clients, "duplicate client creation"
            self.insert_client(name)
        else:
            assert path.endswith(("/scope-mappings/realm", "/role-mappings/realm"))
            self.grants[path] = copy.deepcopy(body)
        if self.lose_after == path:
            self.lose_after = None
            raise TimeoutError("fixture lost acknowledgement")
        return 204, None


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Plan, dict[str, Any], IdentityAPI, Path]:
    plan = Plan.model_validate(public_plan())
    spec = sso.specification(plan, b"fixture-trust")
    api = IdentityAPI(spec)
    monkeypatch.setattr(oidc, "_call", api.call)
    return plan, spec, api, tmp_path / "sso"


def run(world: tuple[Plan, dict[str, Any], IdentityAPI, Path]) -> dict[str, Any]:
    plan, spec, _, root = world
    journal = Journal(
        root,
        installation_id=plan.installation_id,
        role="control",
        project=plan.control.project,
        daemon_id="test-engine",
        public_plan=spec,
    )
    with journal.exclusive():
        return sso.InitialSSO(spec, journal, MagicMock(), "fixture-token").run()


def test_initial_provision_repeat_is_read_only(world: Any) -> None:
    _, _, api, root = world
    result = run(world)
    assert result["code"] == "ASC_INSTALL_SSO_VERIFIED"
    assert result["installation_ready"] is False
    assert result["queue_resumed"] is False
    assert len(api.mutations) == 5
    history = (root / "installation-history.jsonl").read_bytes()
    assert run(world) == result
    assert len(api.mutations) == 5
    assert (root / "installation-history.jsonl").read_bytes() == history
    assert b"fixture-token" not in history
    assert b"fixture-trust" not in history


@pytest.mark.parametrize(
    "resource", ["/roles", "/clients", "/users/operator-1/role-mappings/realm"]
)
def test_lost_ack_is_reconciled_without_second_effect(
    world: Any, resource: str
) -> None:
    _, _, api, root = world
    if resource == "/roles":
        api.role = None
    api.lose_after = resource
    with pytest.raises(ValueError, match="UNAVAILABLE"):
        run(world)
    mutations = len(api.mutations)
    assert "UNCONFIRMED" in (root / "installation-history.jsonl").read_text()
    run(world)
    assert sum(path == resource for path, _ in api.mutations) == (
        2 if resource == "/clients" else 1
    )
    assert len(api.mutations) >= mutations


def test_absent_uncertain_grant_is_not_retried(world: Any) -> None:
    _, _, api, _ = world
    api.lose_before = "/users/operator-1/role-mappings/realm"
    with pytest.raises(ValueError, match="UNAVAILABLE"):
        run(world)
    before = copy.deepcopy(api.mutations)
    with pytest.raises(ValueError, match="AMBIGUOUS_OPERATION_REQUIRES_REVIEW"):
        run(world)
    assert api.mutations == before


@pytest.mark.parametrize(
    "target", ["ui", "swagger", "operator", "role", "ui-client", "swagger-client"]
)
def test_revocation_is_never_repaired(world: Any, target: str) -> None:
    _, spec, api, _ = world
    run(world)
    if target == "role":
        api.role = None
    elif target.endswith("-client"):
        del api.clients[spec["clients"][target.removesuffix("-client")]["clientId"]]
    else:
        path = (
            "/users/operator-1/role-mappings/realm"
            if target == "operator"
            else "/clients/client-" + target + "/scope-mappings/realm"
        )
        api.grants[path] = []
    before = copy.deepcopy(api.mutations)
    with pytest.raises(ValueError, match="RESOURCE_CHANGED|CLIENT_MISSING"):
        run(world)
    assert api.mutations == before
    with pytest.raises(ValueError):
        run(world)
    assert api.mutations == before


@pytest.mark.parametrize(
    "change",
    [
        "disabled",
        "owner",
        "installation",
        "redirects",
        "mapper",
        "scopes",
        "id",
        "user",
        "role",
    ],
)
def test_identity_or_configuration_drift_blocks_mutation(
    world: Any, change: str
) -> None:
    _, spec, api, _ = world
    run(world)
    client = api.clients[spec["clients"]["ui"]["clientId"]]
    if change == "disabled":
        client["enabled"] = False
    elif change == "owner":
        client["attributes"]["aelev.owner"] = "other"
    elif change == "installation":
        client["attributes"]["aelev.installation"] = "other"
    elif change == "redirects":
        client["redirectUris"] = ["https://foreign.invalid"]
    elif change == "mapper":
        client["protocolMappers"][0]["config"]["included.custom.audience"] = "foreign"
    elif change == "scopes":
        client["defaultClientScopes"].append("offline_access")
    elif change == "id":
        client["id"] = "recreated-client"
    elif change == "user":
        api.users[0]["id"] = "recreated-operator"
    else:
        api.role["id"] = "recreated-role"
    before = copy.deepcopy(api.mutations)
    with pytest.raises(ValueError, match="CHANGED|CONFLICT"):
        run(world)
    assert api.mutations == before


@pytest.mark.parametrize("subject", ["operator", "role", "ui", "swagger"])
def test_missing_subject_proof_is_not_adopted(world: Any, subject: str) -> None:
    _, _, api, root = world
    run(world)
    (root / (subject + "-subject.json")).unlink()
    before = copy.deepcopy(api.mutations)
    with pytest.raises(ValueError, match="SUBJECT_PROOF_MISSING"):
        run(world)
    assert api.mutations == before


def test_preexisting_client_without_intent_is_preserved(world: Any) -> None:
    _, _, api, _ = world
    api.insert_client("swagger")
    with pytest.raises(ValueError, match="UNTRACKED_CLIENT_PRESERVED"):
        run(world)
    assert api.mutations == []


def test_foreign_environment_cannot_change_client_recipe(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, spec, _, _ = world
    monkeypatch.setenv("AELEV_ASC_UI_OIDC_CLIENT_ID", "foreign")
    monkeypatch.setenv("AELEV_ASC_OIDC_AUDIENCE", "foreign")
    assert sso.specification(plan, b"fixture-trust") == spec


def sealed(root: Path, plan: Plan, role: str, files: dict[str, bytes]) -> None:
    root.mkdir(mode=0o700)
    seed(
        root,
        {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": plan.installation_id,
            "role": role,
            "files": {
                name: base64.b64encode(raw).decode() for name, raw in files.items()
            },
        },
    )


def test_sealed_material_is_verified_not_just_read(tmp_path: Path) -> None:
    plan = Plan.model_validate(public_plan())
    root = tmp_path / "identity"
    sealed(root, plan, "identity", {"ca.crt": b"fixture-trust"})
    assert verified_files(root, "identity", plan.installation_id) == {
        "ca.crt": b"fixture-trust"
    }
    (root / "ca.crt").write_bytes(b"changed-trust")
    with pytest.raises(ValueError, match="MANAGED_MATERIAL_CHANGED|MATERIAL_NOT_READY"):
        verified_files(root, "identity", plan.installation_id)


def test_helper_consumes_exact_sealed_inputs_and_keeps_credentials_out_of_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = Plan.model_validate(public_plan())
    identity, admin = tmp_path / "identity", tmp_path / "admin"
    sealed(identity, plan, "identity", {"ca.crt": b"fixture-trust"})
    sealed(
        admin,
        plan,
        "identity-admin",
        {"admin-user": b"fixture-admin", "admin-password": b"fixture-password"},
    )
    spec = sso.specification(plan, b"fixture-trust")
    api = IdentityAPI(spec)
    monkeypatch.setattr(oidc, "_call", api.call)
    opener = MagicMock(return_value=MagicMock())
    monkeypatch.setattr(oidc, "opener_for", opener)
    root = tmp_path / "operator"
    result = sso.provision(plan, "test-engine", root, identity, admin)
    assert result["sso_provisioned"] is True
    opener.assert_called_once_with(cadata="fixture-trust")
    assert sso.provision(plan, "test-engine", root, identity, admin) == result
    for path in root.iterdir():
        if path.is_file():
            raw = path.read_bytes()
            assert b"fixture-password" not in raw
            assert b"fixture-access-token" not in raw


def test_wrong_secret_owner_blocks_authentication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = Plan.model_validate(public_plan())
    identity, admin = tmp_path / "identity", tmp_path / "admin"
    sealed(identity, plan, "identity", {"ca.crt": b"fixture-trust"})
    sealed(
        admin,
        plan,
        "identity-admin",
        {"admin-user": b"fixture-admin", "admin-password": b"fixture-password"},
    )
    marker = json.loads((admin / ".asc-material.json").read_text())
    marker["installation_id"] = "foreign"
    (admin / ".asc-material.json").write_text(json.dumps(marker))
    opener = MagicMock()
    monkeypatch.setattr(oidc, "opener_for", opener)
    with pytest.raises(ValueError, match="MATERIAL_NOT_READY"):
        sso.provision(plan, "test-engine", tmp_path / "operator", identity, admin)
    opener.assert_not_called()


def test_helper_upgrade_does_not_reset_remote_grant_history(world: Any) -> None:
    plan, spec, api, root = world
    run(world)
    changed = plan.public()
    changed["images"]["installer"] = "aelev/installer@sha256:" + "b" * 64
    upgraded = Plan.model_validate(changed)
    assert sso.specification(upgraded, b"fixture-trust") == spec
    api.grants["/users/operator-1/role-mappings/realm"] = []
    before = copy.deepcopy(api.mutations)
    with pytest.raises(ValueError, match="RESOURCE_CHANGED"):
        run((upgraded, spec, api, root))
    assert api.mutations == before


def test_changed_client_plan_does_not_open_a_new_journal(world: Any) -> None:
    plan, _, api, root = world
    run(world)
    changed = plan.public()
    changed["control"]["ui_url"] = "http://127.0.0.1:18086"
    changed_plan = Plan.model_validate(changed)
    next_spec = sso.specification(changed_plan, b"fixture-trust")
    before = copy.deepcopy(api.mutations)
    with pytest.raises(ValueError, match="EXISTING_DEPLOYMENT_PRESERVED"):
        run((changed_plan, next_spec, api, root))
    assert api.mutations == before


def test_verify_only_requires_complete_history_before_any_grant(world: Any) -> None:
    plan, spec, api, root = world
    journal = Journal(
        root,
        installation_id=plan.installation_id,
        role="control",
        project=plan.control.project,
        daemon_id="test-engine",
        public_plan=spec,
    )
    with journal.exclusive(), pytest.raises(
        ValueError, match="COMPLETED_PROOF_MISSING"
    ):
        sso.InitialSSO(spec, journal, MagicMock(), "fixture-token").run(
            verify_only=True
        )
    assert api.mutations == []


def test_verify_only_of_completed_stage_is_read_only(world: Any) -> None:
    plan, spec, api, root = world
    result = run(world)
    journal = Journal(
        root,
        installation_id=plan.installation_id,
        role="control",
        project=plan.control.project,
        daemon_id="test-engine",
        public_plan=spec,
    )
    before = (root / "installation-history.jsonl").read_bytes()
    with journal.exclusive():
        assert (
            sso.InitialSSO(spec, journal, MagicMock(), "fixture-token").run(
                verify_only=True
            )
            == result
        )
    assert (root / "installation-history.jsonl").read_bytes() == before
    assert len(api.mutations) == 5


@pytest.mark.parametrize(
    "change", ["pending", "incomplete", "extra", "symlink", "mode", "version"]
)
def test_unsealed_secret_input_is_not_read_as_ready(
    tmp_path: Path, change: str
) -> None:
    plan = Plan.model_validate(public_plan())
    root = tmp_path / "admin"
    sealed(
        root,
        plan,
        "identity-admin",
        {"admin-user": b"fixture-admin", "admin-password": b"fixture-password"},
    )
    marker_path = root / ".asc-material.json"
    marker = json.loads(marker_path.read_text())
    if change == "pending":
        marker["pending"] = marker["files"]
    elif change == "incomplete":
        del marker["files"]["admin-password"]
    elif change == "extra":
        (root / "extra").write_bytes(b"fixture")
    elif change == "symlink":
        (root / "admin-password").unlink()
        (root / "admin-password").symlink_to(root / "admin-user")
    elif change == "mode":
        (root / "admin-password").chmod(0o644)
    else:
        marker["schema_version"] = True
    marker_path.write_text(json.dumps(marker))
    with pytest.raises((ValueError, OSError)):
        verified_files(root, "identity-admin", plan.installation_id)
