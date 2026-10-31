"""Initial owned PKCE registration; never repair a revoked completed grant."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from . import oidc_provision as oidc
from .installation_configuration import environment
from .installation_files import atomic
from .installation_journal import Journal, reason
from .installation_material import existing, verified_files
from .installation_plan import Plan
from .json_codec import encode


def specification(plan: Plan, ca: bytes) -> dict[str, Any]:
    """Reuse canonical IDs, redirects, scopes and audience, never a second recipe."""
    values = environment(plan)
    clients: dict[str, dict[str, Any]] = {}
    for role, prefix, label in (
        ("ui", "UI_OIDC_CLIENT_ID", "DRP Advance Screening"),
        ("swagger", "OIDC_CLIENT_ID", "DRP Advance Screening Swagger"),
    ):
        description = oidc.client_description(
            values["AELEV_ASC_" + prefix],
            label,
            values[
                "AELEV_ASC_PRESENTATION_UI_"
                + ("SWAGGER_URL" if role == "swagger" else "PUBLIC_URL")
            ],
            audience=values["AELEV_ASC_OIDC_AUDIENCE"],
            swagger=role == "swagger",
        )
        description["attributes"]["aelev.installation"] = plan.installation_id
        clients[role] = description
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "installation_id": plan.installation_id,
        "admin_url": plan.identity.operator_url,
        "realm": plan.identity.realm,
        "operator_username": plan.identity.operator_username,
        "operator_role": oidc.OPERATOR_ROLE,
        "ca_sha256": hashlib.sha256(ca).hexdigest(),
        "clients": clients,
    }


class InitialSSO:
    """Journal every exact effect and re-observe the public REST resource first."""

    def __init__(
        self,
        spec: dict[str, Any],
        journal: Journal,
        opener: urllib.request.OpenerDirector,
        token: str,
    ) -> None:
        self.spec, self.journal, self.opener, self.token = spec, journal, opener, token
        self.realm = (
            spec["admin_url"]
            + "/admin/realms/"
            + urllib.parse.quote(spec["realm"], safe="")
        )

    def call(
        self, path: str, *, method: str = "GET", body: object = None
    ) -> tuple[int, object]:
        try:
            return oidc.call(
                self.opener,
                self.realm + path,
                method=method,
                token=self.token,
                body=body,
            )
        except Exception as error:
            code = str(error)
            if re.fullmatch(r"ASC_OIDC_[A-Z0-9_]{1,80}", code):
                raise ValueError(
                    "ASC_INSTALL_SSO_" + code.removeprefix("ASC_OIDC_")
                ) from None
            raise ValueError("ASC_INSTALL_SSO_PROVIDER_UNAVAILABLE") from None

    def pin(self, name: str, identifier: object, phase: str | None) -> str:
        """A recreated remote subject is never the previously admitted subject."""
        if not isinstance(identifier, str) or not re.fullmatch(
            r"[A-Za-z0-9_.:-]{1,256}", identifier
        ):
            raise ValueError("ASC_INSTALL_SSO_SUBJECT_INVALID")
        path = self.journal.root / (name + "-subject.json")
        raw = encode({"id": identifier})
        if path.exists() or path.is_symlink():
            if existing(path, 0o600) != raw:
                raise ValueError("ASC_INSTALL_SSO_SUBJECT_CHANGED")
        else:
            if any(
                (phase is None or row["phase"] == phase and row["result"] == "COMPLETE")
                for row in self.journal.records
            ):
                raise ValueError("ASC_INSTALL_SSO_SUBJECT_PROOF_MISSING")
            atomic(path, raw)
        return identifier

    def operator(self) -> str:
        _, raw = self.call(
            "/users?username="
            + urllib.parse.quote(self.spec["operator_username"], safe="")
            + "&exact=true"
        )
        users = oidc.representations(raw)
        if (
            len(users) != 1
            or users[0].get("enabled") is not True
            or users[0].get("username") != self.spec["operator_username"]
        ):
            raise ValueError("ASC_INSTALL_SSO_OPERATOR_NOT_FOUND")
        return self.pin("operator", users[0].get("id"), None)

    def role(self) -> dict[str, Any] | None:
        status, raw = self.call(
            "/roles/" + urllib.parse.quote(oidc.OPERATOR_ROLE, safe="")
        )
        if status == 404:
            return None
        if not isinstance(raw, dict):
            raise ValueError("ASC_INSTALL_SSO_ROLE_INVALID")
        role = cast(dict[str, Any], raw)
        if (
            role.get("name") != oidc.OPERATOR_ROLE
            or role.get("composite") is not False
            or role.get("clientRole") is not False
        ):
            raise ValueError("ASC_INSTALL_SSO_ROLE_INVALID")
        return {
            "id": self.pin("role", role.get("id"), "sso-role"),
            "name": oidc.OPERATOR_ROLE,
        }

    def client(self, name: str) -> str | None:
        wanted = self.spec["clients"][name]
        _, raw = self.call(
            "/clients?clientId=" + urllib.parse.quote(wanted["clientId"], safe="")
        )
        matches = oidc.representations(raw)
        if not matches:
            return None
        if len(matches) != 1:
            raise ValueError("ASC_INSTALL_SSO_CLIENT_AMBIGUOUS")
        if not any(
            row["phase"] == "sso-" + name + "-client" for row in self.journal.records
        ):
            raise ValueError("ASC_INSTALL_SSO_UNTRACKED_CLIENT_PRESERVED")
        identifier = matches[0].get("id")
        if not isinstance(identifier, str) or not re.fullmatch(
            r"[A-Za-z0-9_.:-]{1,256}", identifier
        ):
            raise ValueError("ASC_INSTALL_SSO_SUBJECT_INVALID")
        _, raw = self.call("/clients/" + urllib.parse.quote(identifier, safe=""))
        if not isinstance(raw, dict):
            raise ValueError("ASC_INSTALL_SSO_CLIENT_INVALID")
        actual = cast(dict[str, Any], raw)
        if actual.get("id") != identifier:
            raise ValueError("ASC_INSTALL_SSO_SUBJECT_CHANGED")
        attributes = actual.get("attributes")
        if not isinstance(attributes, dict) or any(
            cast(dict[str, Any], attributes).get(key) != value
            for key, value in wanted["attributes"].items()
        ):
            raise ValueError("ASC_INSTALL_SSO_CLIENT_OWNER_CONFLICT")
        for key, value in wanted.items():
            if key in {"attributes", "protocolMappers"}:
                continue
            found = actual.get(key)
            if isinstance(value, list):
                if (
                    not isinstance(found, list)
                    or any(not isinstance(item, str) for item in cast(list[Any], found))
                    or sorted(cast(list[str], found)) != sorted(cast(list[str], value))
                ):
                    raise ValueError("ASC_INSTALL_SSO_CLIENT_CHANGED")
            elif type(found) is not type(value) or found != value:
                raise ValueError("ASC_INSTALL_SSO_CLIENT_CHANGED")
        mappers = oidc.representations(actual.get("protocolMappers"))
        if len(mappers) != 1 or any(
            mappers[0].get(key) != value
            for key, value in wanted["protocolMappers"][0].items()
        ):
            raise ValueError("ASC_INSTALL_SSO_CLIENT_CHANGED")
        return self.pin(name, identifier, "sso-" + name + "-client")

    def mapping_path(self, name: str) -> str:
        if name == "operator":
            return (
                "/users/"
                + urllib.parse.quote(self.operator(), safe="")
                + "/role-mappings/realm"
            )
        identifier = self.client(name)
        if identifier is None:
            raise ValueError("ASC_INSTALL_SSO_CLIENT_MISSING")
        return (
            "/clients/"
            + urllib.parse.quote(identifier, safe="")
            + "/scope-mappings/realm"
        )

    def mapped(self, name: str) -> bool:
        role = self.role()
        if role is None:
            raise ValueError("ASC_INSTALL_SSO_ROLE_MISSING")
        _, raw = self.call(self.mapping_path(name))
        matches = [
            item
            for item in oidc.representations(raw)
            if item.get("name") == oidc.OPERATOR_ROLE
        ]
        if not matches:
            return False
        if len(matches) != 1 or matches[0].get("id") != role["id"]:
            raise ValueError("ASC_INSTALL_SSO_MAPPING_CHANGED")
        return True

    def grant(self, name: str) -> None:
        role = self.role()
        if role is None:
            raise ValueError("ASC_INSTALL_SSO_ROLE_MISSING")
        self.call(self.mapping_path(name), method="POST", body=[role])

    def run(self, *, verify_only: bool = False) -> dict[str, Any]:
        if verify_only and any(
            next(
                (
                    row["result"]
                    for row in reversed(self.journal.records)
                    if row["phase"] == phase
                ),
                None,
            )
            != "COMPLETE"
            for phase in (
                "sso-role",
                "sso-ui-client",
                "sso-swagger-client",
                "sso-ui-scope",
                "sso-swagger-scope",
                "sso-operator-grant",
            )
        ):
            raise ValueError("ASC_INSTALL_SSO_COMPLETED_PROOF_MISSING")
        self.operator()
        try:
            oidc.available_scopes(self.opener, self.realm, token=self.token)
        except Exception:
            raise ValueError("ASC_INSTALL_SSO_REQUIRED_SCOPES_UNAVAILABLE") from None
        # All existing subjects are checked before creating any remote resource.
        self.role()
        for name in ("ui", "swagger"):
            self.client(name)
        steps: list[tuple[str, Callable[[], None], Callable[[], bool]]] = [
            ("sso-role", self.create_role, lambda: self.role() is not None),
        ]
        for name in ("ui", "swagger"):
            steps.append(
                (
                    "sso-" + name + "-client",
                    lambda name=name: self.create_client(name),
                    lambda name=name: self.client(name) is not None,
                )
            )
        for name in ("ui", "swagger", "operator"):
            steps.append(
                (
                    (
                        "sso-operator-grant"
                        if name == "operator"
                        else "sso-" + name + "-scope"
                    ),
                    lambda name=name: self.grant(name),
                    lambda name=name: self.mapped(name),
                )
            )
        for _ in range(2):
            for phase, apply, verify in steps:

                def effect(_: str, apply: Callable[[], None] = apply) -> None:
                    if verify_only:
                        raise ValueError("ASC_INSTALL_SSO_COMPLETED_PROOF_MISSING")
                    apply()

                self.journal.perform(
                    phase,
                    apply=effect,
                    verify=verify,
                    repeat_safe=False,
                )
        return {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": self.spec["installation_id"],
            "code": "ASC_INSTALL_SSO_VERIFIED",
            "sso_provisioned": True,
            "specification_sha256": hashlib.sha256(encode(self.spec)).hexdigest(),
            "installation_ready": False,
            "queue_resumed": False,
        }

    def create_role(self) -> None:
        self.call(
            "/roles",
            method="POST",
            body={
                "name": oidc.OPERATOR_ROLE,
                "description": "Advance Screening operator permission",
            },
        )

    def create_client(self, name: str) -> None:
        self.call("/clients", method="POST", body=self.spec["clients"][name])


def provision(
    plan: Plan,
    daemon_id: str,
    root: Path,
    identity: Path,
    admin: Path,
    *,
    verify_only: bool = False,
) -> dict[str, Any]:
    """Consume only sealed own initial inputs; no environment or secret output."""
    trust = verified_files(identity, "identity", plan.installation_id)
    credentials = verified_files(admin, "identity-admin", plan.installation_id)
    spec = specification(plan, trust["ca.crt"])
    journal = Journal(
        root,
        installation_id=plan.installation_id,
        role="control",
        project=plan.control.project,
        daemon_id=daemon_id,
        public_plan=spec,
    )
    with journal.exclusive():
        opener = oidc.opener_for(cadata=trust["ca.crt"].decode("ascii"))
        form = {"grant_type": "password", "client_id": "admin-cli"}
        for key, filename in (
            ("username", "admin-user"),
            ("password", "admin-password"),
        ):
            form[key] = credentials[filename].decode("utf-8").strip()
            if not form[key]:
                raise ValueError("ASC_INSTALL_SSO_INITIAL_CREDENTIAL_INVALID")
        try:
            _, raw = oidc.call(
                opener,
                spec["admin_url"] + "/realms/master/protocol/openid-connect/token",
                method="POST",
                form=form,
            )
        except Exception:
            raise ValueError("ASC_INSTALL_SSO_AUTHENTICATION_FAILED") from None
        if not isinstance(raw, dict):
            raise ValueError("ASC_INSTALL_SSO_TOKEN_INVALID")
        response = cast(dict[str, Any], raw)
        if (
            not isinstance(response.get("access_token"), str)
            or not response["access_token"]
        ):
            raise ValueError("ASC_INSTALL_SSO_TOKEN_INVALID")
        token = cast(str, response["access_token"])
        return InitialSSO(spec, journal, opener, token).run(verify_only=verify_only)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(65537)
        if len(raw) > 65536:
            raise ValueError("ASC_INSTALL_PLAN_TOO_LARGE")
        plan = Plan.model_validate_json(raw)
        result = provision(
            plan,
            args.daemon_id,
            Path("/var/lib/aelev-sso-state"),
            Path("/var/lib/aelev-sso-identity"),
            Path("/var/lib/aelev-sso-admin"),
            verify_only=args.verify_only,
        )
        sys.stdout.buffer.write(encode(result) + b"\n")
    except Exception as error:
        logging.getLogger(__name__).error("%s", json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
