#!/usr/bin/env python3
"""Local DRP startup: management by default, explicit full owner runtime."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from . import infrastructure_dependency
else:
    import infrastructure_dependency


ROOT = Path(__file__).resolve().parents[1]
MINIMUM_OPERATOR_PYTHON = (3, 11)
INFRASTRUCTURE = infrastructure_dependency.home(ROOT)
CAPABILITIES = ("postgresql", "kafka", "object-storage", "identity", "platform-ui")
DATABASE_OWNERS = (
    "zone_ingestion",
    "base_screening",
    "advance_screening",
    "deep_screening",
)
RESEARCH = ROOT / "services/research-management"
DISCOVERY = ROOT / "services/discovery-engine"
PLATFORM = INFRASTRUCTURE / "platform-ui"
KEYCLOAK = INFRASTRUCTURE / "keycloak"
POSTGRESQL = INFRASTRUCTURE / "postgresql"
MINIO = INFRASTRUCTURE / "minio"

FORBIDDEN_SERVICES = frozenset(
    {
        "translator-api",
        "translator-priority-consumer",
        "translator-normal-consumer",
        "translator-outbox",
        "translator-worker",
        "translator-model",
        "advance-screening-worker",
        "advance-screening-trainer",
        "deep-screening-worker",
    }
)

RESEARCH_RUNTIME = (
    "policy-management-database",
    "policy-management-api",
    "policy-management-ui",
    "policy-management-status-publisher",
    "discovery-scope-database",
    "discovery-scope-api",
    "discovery-scope-ui",
    "discovery-scope-outbox",
    "discovery-scope-status-publisher",
)

DISCOVERY_RUNTIME = (
    "zone-ingestion-api",
    "zone-ingestion-operator-ingress",
    "zone-ingestion-ui",
    "zone-ingestion-status-publisher",
    "base-screening-api",
    "base-screening-ui",
    "base-screening-status-publisher",
    "advance-screening-api",
    "advance-screening-ui",
    "advance-screening-status-publisher",
    "deep-screening-api",
    "deep-screening-ui",
    "deep-screening-status-publisher",
)

# Physical startup selection only: definitions and state remain with each owner.
FULL_RESEARCH_RUNTIME = RESEARCH_RUNTIME + (
    "policy-management-localization-consumer",
    "policy-management-translation-consumer",
    "policy-management-localization-retry",
    "policy-management-outbox",
    "policy-management-telemetry-sender",
    "discovery-scope-telemetry-sender",
)
FULL_DISCOVERY_RUNTIME = DISCOVERY_RUNTIME + (
    "zone-ingestion-worker",
    "zone-ingestion-publisher",
    "zone-ingestion-temporary-zone-consumer",
    "zone-ingestion-telemetry-sender",
    "base-screening-delta-consumer",
    "base-screening-policy-projection-consumer",
    "base-screening-outbox-publisher",
    "base-screening-delivery-worker",
    "base-screening-snapshot-recovery-worker",
    "base-screening-triage-worker",
    "base-screening-telemetry-sender",
    "advance-screening-consumer",
    "advance-screening-worker",
    "advance-screening-outbox",
    "advance-screening-durable-delivery",
    "advance-screening-telemetry-sender",
    "deep-screening-consumer",
    "deep-screening-worker",
    "deep-screening-outbox",
    "deep-screening-telemetry-sender",
)
MODEL_WORKER_CHECKS = (
    ("base-screening-triage-worker", "base_screening.batch"),
    ("advance-screening-worker", "advance_screening.single_step"),
    ("deep-screening-worker", "deep_screening.single_step"),
)
FULL_PROVISION_TASKS = {
    RESEARCH: (
        "policy-management-telemetry-data-init",
        "discovery-scope-telemetry-data-init",
        "policy-management-dashboard-publisher",
    ),
    DISCOVERY: (
        "zone-ingestion-telemetry-data-init",
        "base-screening-telemetry-data-init",
        "advance-screening-telemetry-data-init",
        "deep-screening-telemetry-data-init",
        "zone-ingestion-dashboard-publisher",
        "base-screening-dashboard-publisher",
        "advance-screening-dashboard-publisher",
    ),
}
INITIAL_CERTIFICATE_WHEEL = "aelev_observability_tools-1.0.1-py3-none-any.whl"
INITIAL_CERTIFICATE_WHEEL_SHA256 = (
    "c0526efa9e1ec7799a1c01b6b605c23ef4415fee740e922d1eddd89ddffc2364"
)


@dataclass(frozen=True)
class InitialCertificate:
    """Arguments to the existing owner's create-only certificate producer."""

    output: Path
    issuer: Path
    usages: str
    sans: str


@dataclass(frozen=True)
class IdentityVolume:
    """Owner arguments to the normal infrastructure preplacement operation."""

    owner: str
    volume: str
    uid: int
    gid: int
    key: Path
    policy: Path
    settings: Path


@dataclass(frozen=True)
class FullRuntimeInputs:
    """Explicit owner paths; no issuer secrets or provider settings in argv."""

    advance_station_env: Path | None = None
    deep_station_env: Path | None = None
    certificate_maintenance: tuple[tuple[Path, Path], ...] = ()
    certificate_delivery: tuple[tuple[Path, Path], ...] = ()
    allow_local_image_ids: bool = False
    initial_certificates: tuple[InitialCertificate, ...] = ()
    local_certificate_authorities: tuple[Path, ...] = ()
    certificate_trust: tuple[tuple[Path, Path], ...] = ()
    identity_volumes: tuple[IdentityVolume, ...] = ()
    identity_volume_trust: tuple[tuple[str, Path], ...] = ()
    kafka_acls: tuple[Path, ...] = ()
    kafka_bootstrap: str = ""
    kafka_operator_properties: str = ""
    pms_kafka_identities: bool = False


BUILD_SERVICES = {
    RESEARCH: (
        "policy-management-migrator",
        "policy-management-api",
        "policy-management-ui",
        "policy-management-status-publisher",
        "policy-management-topic-provisioner",
        "policy-management-oidc-provision",
        "discovery-scope-migrator",
        "discovery-scope-api",
        "discovery-scope-ui",
        "discovery-scope-status-publisher",
        "discovery-scope-topic-provisioner",
        "discovery-scope-oidc-provision",
    ),
    DISCOVERY: (
        "deep-screening-database-identity-preparer",
        "zone-ingestion-migrator",
        "zone-ingestion-api",
        "zone-ingestion-ui",
        "zone-ingestion-status-publisher",
        "zone-ingestion-topic-provisioner",
        "base-screening-migrator",
        "base-screening-api",
        "base-screening-ui",
        "base-screening-status-publisher",
        "base-screening-topic-provisioner",
        "advance-screening-migrator",
        "advance-screening-api",
        "advance-screening-ui",
        "advance-screening-status-publisher",
        "advance-screening-topic-provisioner",
        "deep-screening-migrator",
        "deep-screening-api",
        "deep-screening-ui",
        "deep-screening-status-publisher",
        "deep-screening-topic-provisioner",
    ),
}

STATUS_OWNERS = (
    RESEARCH / "policy-management",
    RESEARCH / "discovery-scope",
    DISCOVERY / "zone-ingestion",
    DISCOVERY / "base-screening",
    DISCOVERY / "advance-screening",
    DISCOVERY / "deep-screening",
)

OIDC_CA_OWNERS = (
    RESEARCH / "discovery-scope",
    DISCOVERY / "zone-ingestion",
    DISCOVERY / "base-screening",
    DISCOVERY / "advance-screening",
    DISCOVERY / "deep-screening",
)

DISCOVERY_SCOPE_ENV_KEYS = (
    "AELEV_DSC_OIDC_ISSUER",
    "AELEV_DSC_OIDC_JWKS_URL",
    "AELEV_DSC_OIDC_AUDIENCE",
    "AELEV_DSC_OIDC_SECRET_ROOT",
    "AELEV_DSC_KEYCLOAK_URL",
    "AELEV_DSC_KEYCLOAK_ORIGIN",
    "AELEV_DSC_KEYCLOAK_REALM",
    "AELEV_DSC_UI_OIDC_CLIENT_ID",
    "AELEV_DSC_OIDC_ADMIN_URL",
    "AELEV_DSC_UI_IDENTITY_REALM",
    "AELEV_DSC_OPERATOR_USER",
    "AELEV_DSC_PRESENTATION_UI_DESCRIPTION_REVISION",
)

DEEP_SCREENING_ENV_KEYS = (
    "AELEV_DSS_OIDC_ISSUER",
    "AELEV_DSS_OIDC_JWKS_URL",
    "AELEV_DSS_OIDC_AUDIENCE",
    "AELEV_DSS_OIDC_SECRET_ROOT",
    "AELEV_DSS_KEYCLOAK_URL",
    "AELEV_DSS_KEYCLOAK_ORIGIN",
    "AELEV_DSS_KEYCLOAK_REALM",
    "AELEV_DSS_UI_OIDC_CLIENT_ID",
    "AELEV_DSS_OIDC_ADMIN_URL",
    "AELEV_DSS_UI_IDENTITY_REALM",
    "AELEV_DSS_OPERATOR_USER",
    "AELEV_DSS_PRESENTATION_UI_DESCRIPTION_REVISION",
)

DISCOVERY_PROVISION_TASKS = (
    "deep-screening-database-identity-preparer",
    "zone-ingestion-database-identity-preparer",
    "zone-ingestion-topic-provisioner",
    "zone-ingestion-migrator",
    "base-screening-topic-provisioner",
    "base-screening-migrator",
    "deep-screening-topic-provisioner",
    "deep-screening-migrator",
    "zone-ingestion-oidc-provision",
    "base-screening-oidc-provision",
    "deep-screening-oidc-provision",
    "zone-ingestion-status-provision",
    "base-screening-status-provision",
    "deep-screening-status-provision",
)


class QuickstartError(RuntimeError):
    """Safe operator-facing quickstart failure."""


def info(message: str) -> None:
    print(f"[drp] {message}", flush=True)


def run(
    arguments: list[str] | tuple[str, ...],
    *,
    cwd: Path = ROOT,
    environment: dict[str, str] | None = None,
    capture: bool = False,
) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    if environment:
        merged.update(environment)
    return subprocess.run(
        list(arguments),
        cwd=cwd,
        env=merged,
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )


def compose(
    directory: Path,
    *arguments: str,
    environment: dict[str, str] | None = None,
    capture: bool = False,
) -> subprocess.CompletedProcess[str]:
    return run(
        [
            "docker",
            "compose",
            *owner_compute_arguments(directory),
            "--profile",
            "ui",
            "--profile",
            "provision",
            "--profile",
            "provisioning",
            *arguments,
        ],
        cwd=directory,
        environment=environment,
        capture=capture,
    )


def owner_compute_arguments(directory: Path) -> list[str]:
    """Carry explicitly declared owner PEM lifecycle settings, without overlays."""
    if directory != DISCOVERY:
        return []
    selected: list[Path] = []
    for owner, setting in (
        ("advance-screening", "AELEV_ASC_COMPUTE_CLIENT_CERTIFICATE_LIFECYCLE_CONFIG"),
        ("deep-screening", "AELEV_DSS_MODEL_CLIENT_CERTIFICATE_LIFECYCLE_CONFIG"),
    ):
        owner_env = directory / owner / ".env"
        if owner_env.is_file() and read_env(owner_env).get(setting, "").strip():
            selected.append(owner_env)
    if not selected:
        return []
    arguments: list[str] = []
    if (directory / ".env").is_file():
        arguments.extend(("--env-file", str(directory / ".env")))
    for owner_env in selected:
        arguments.extend(("--env-file", str(owner_env)))
    arguments.extend(("--file", str(directory / "compose.yml")))
    return arguments


def full_compose(
    directory: Path, *arguments: str, capture: bool = False
) -> subprocess.CompletedProcess[str]:
    """Select existing owner profiles, but always name the intended services."""
    return compose(directory, "--profile", "*", *arguments, capture=capture)


def require_full_inputs(inputs: FullRuntimeInputs, *, stations: bool) -> None:
    paths = [path for pair in inputs.certificate_maintenance for path in pair]
    paths.extend(path for pair in inputs.certificate_delivery for path in pair)
    paths.extend(inputs.local_certificate_authorities)
    paths.extend(path for pair in inputs.certificate_trust for path in pair)
    paths.extend(inputs.kafka_acls)
    paths.extend(path for _, path in inputs.identity_volume_trust)
    paths.extend(
        path
        for item in inputs.identity_volumes
        for path in (item.key, item.policy, item.settings)
    )
    paths.extend(
        path
        for certificate in inputs.initial_certificates
        for path in (certificate.output, certificate.issuer)
    )
    if stations:
        if inputs.advance_station_env is None or inputs.deep_station_env is None:
            raise QuickstartError(
                "full runtime requires explicit Advance and Deep station env files"
            )
        paths.extend((inputs.advance_station_env, inputs.deep_station_env))
    for path in paths:
        if (
            not path.is_absolute()
            or ".." in path.parts
            or any(part.is_symlink() for part in (path, *path.parents))
        ):
            raise QuickstartError(
                "full runtime requires absolute, non-symlink owner paths"
            )
    maintenance_states = [state for state, _ in inputs.certificate_maintenance]
    if len(set(maintenance_states)) != len(maintenance_states):
        raise QuickstartError("duplicate owner certificate maintenance state")
    delivery_states = [state for state, _ in inputs.certificate_delivery]
    if len(set(delivery_states)) != len(delivery_states) or not set(
        delivery_states
    ) <= set(maintenance_states):
        raise QuickstartError(
            "certificate delivery must match one declared maintenance state"
        )
    for _, approval in (*inputs.certificate_maintenance, *inputs.certificate_delivery):
        if not approval.is_file() or approval.stat().st_size > 131072:
            raise QuickstartError(
                "declared owner certificate approval/binding is missing"
            )
    if stations:
        for path in (inputs.advance_station_env, inputs.deep_station_env):
            if path is None or not path.is_file() or path.stat().st_size > 1024 * 1024:
                raise QuickstartError("declared owner station env file is missing")


def prepare_initial_certificates(inputs: FullRuntimeInputs) -> None:
    """Call the existing local producer only for explicitly approved empty pairs."""
    require_full_inputs(inputs, stations=False)
    if not inputs.initial_certificates and not inputs.local_certificate_authorities:
        return
    approved: set[tuple[Path, Path, Path, Path]] = set()
    for _, approval in inputs.certificate_maintenance:
        value = json.loads(approval.read_text())
        if not isinstance(value, dict) or value.get("environment") not in {
            "local",
            "test",
        }:
            raise QuickstartError(
                "initial owner PKI requires an explicit local/test approval"
            )
        entries = value.get("certificates")
        if not isinstance(entries, list):
            raise QuickstartError("owner certificate approval is invalid")
        for entry in entries:
            fields = ("certificate", "key", "issuer_certificate", "issuer_key")
            if not isinstance(entry, dict) or any(
                not isinstance(entry.get(key), str) for key in fields
            ):
                raise QuickstartError("owner certificate approval is invalid")
            approved.add(tuple(Path(entry[key]) for key in fields))
    authorities = set(inputs.local_certificate_authorities)
    if len(authorities) != len(inputs.local_certificate_authorities):
        raise QuickstartError("duplicate initial owner authority")
    outputs = [item.output for item in inputs.initial_certificates]
    if len(set(outputs)) != len(outputs):
        raise QuickstartError("duplicate initial owner certificate")
    for stem in (
        *authorities,
        *outputs,
        *(item.issuer for item in inputs.initial_certificates),
    ):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", stem.name):
            raise QuickstartError(
                "initial certificate/issuer stem must have no extension"
            )
        pair = (stem.with_suffix(".crt"), stem.with_suffix(".key"))
        if any(path.is_symlink() for path in pair) or any(
            path.exists() and not path.is_file() for path in pair
        ):
            raise QuickstartError(
                "initial certificate/issuer path is not a regular file"
            )
        if pair[0].exists() != pair[1].exists():
            raise QuickstartError(
                "partial owner certificate/issuer exists; no overwrite is allowed"
            )
    for item in inputs.initial_certificates:
        if (
            item.output.with_suffix(".crt"),
            item.output.with_suffix(".key"),
            item.issuer.with_suffix(".crt"),
            item.issuer.with_suffix(".key"),
        ) not in approved:
            raise QuickstartError(
                "initial certificate must match an existing owner renewal approval"
            )
        if (
            item.issuer not in authorities
            and not item.issuer.with_suffix(".key").is_file()
        ):
            raise QuickstartError(
                "initial certificate needs its declared existing issuer"
            )
        usages = item.usages.split(",")
        sans = item.sans.split(",")
        if (
            not usages
            or len(set(usages)) != len(usages)
            or not set(usages) <= {"serverAuth", "clientAuth"}
        ):
            raise QuickstartError(
                "initial certificate EKU must be explicit serverAuth/clientAuth"
            )
        if (
            not sans
            or len(set(sans)) != len(sans)
            or any(not re.fullmatch(r"(?:URI|DNS|IP):[^\s,\r\n]+", san) for san in sans)
        ):
            raise QuickstartError(
                "initial certificate SANs must be explicit URI/DNS/IP values"
            )
    if not authorities <= {item.issuer for item in inputs.initial_certificates}:
        raise QuickstartError(
            "local authority must belong to a declared initial certificate"
        )
    wheel = (
        infrastructure_dependency.ensure(ROOT)
        / "observability/delivery/vendor"
        / INITIAL_CERTIFICATE_WHEEL
    )
    if (
        not wheel.is_file()
        or hashlib.sha256(wheel.read_bytes()).hexdigest()
        != INITIAL_CERTIFICATE_WHEEL_SHA256
    ):
        raise QuickstartError(
            "the pinned infrastructure initial-certificate producer is unavailable"
        )
    # This is the existing producer API, not a second signer or report format.
    producer = (
        "import sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); "
        "from aelev_observability_tools import authority,certificate; "
        "p=Path(sys.argv[3]); "
        "authority(p.parent,p.name) if sys.argv[2]=='authority' else "
        "(p.parent.mkdir(mode=0o700,parents=True,exist_ok=True), "
        "certificate(p.parent,p.name,Path(sys.argv[4]),sys.argv[5],sys.argv[6].split(',')))"
    )
    for stem in inputs.local_certificate_authorities:
        run(
            [sys.executable, "-c", producer, str(wheel), "authority", str(stem)],
            capture=True,
        )
    for item in inputs.initial_certificates:
        if not item.output.with_suffix(".crt").exists():
            run(
                [
                    sys.executable,
                    "-c",
                    producer,
                    str(wheel),
                    "certificate",
                    str(item.output),
                    str(item.issuer),
                    item.usages,
                    item.sans,
                ],
                capture=True,
            )


def prepare_certificate_trust(inputs: FullRuntimeInputs) -> None:
    """Create only owner-declared public CA copies, preserving existing bytes."""
    if not inputs.certificate_trust:
        return
    require_full_inputs(inputs, stations=False)
    issuers: set[Path] = set()
    for _, approval in inputs.certificate_maintenance:
        value = json.loads(approval.read_text())
        issuers.update(
            Path(entry["issuer_certificate"]) for entry in value["certificates"]
        )
    destinations: set[Path] = set()
    pending: list[tuple[Path, bytes]] = []
    for source, target in inputs.certificate_trust:
        if source not in issuers or target in destinations or not source.is_file():
            raise QuickstartError(
                "public trust copy must name one approved issuer and unique output"
            )
        destinations.add(target)
        raw = source.read_bytes()
        if len(raw) > 256 * 1024 or raw.count(b"-----BEGIN CERTIFICATE-----") != 1:
            raise QuickstartError("public trust copy requires one PEM certificate")
        try:
            ssl.PEM_cert_to_DER_cert(raw.decode("ascii"))
        except (ValueError, UnicodeError):
            raise QuickstartError(
                "public trust copy requires a PEM certificate"
            ) from None
        if b"PRIVATE KEY" in raw:
            raise QuickstartError("public trust copy cannot contain private material")
        if target.exists():
            if not target.is_file() or target.read_bytes() != raw:
                raise QuickstartError(
                    "existing owner trust differs; explicit trust transition is required"
                )
        else:
            pending.append((target, raw))
    for target, raw in pending:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        with target.open("xb") as output:
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        target.chmod(0o644)


def preplace_private_identities(inputs: FullRuntimeInputs) -> None:
    """Prepare only explicit owner volumes, before the existing public delivery."""
    if not inputs.identity_volumes:
        if inputs.identity_volume_trust:
            raise QuickstartError(
                "peer trust needs an explicitly declared own identity volume"
            )
        return
    require_full_inputs(inputs, stations=True)
    operator = infrastructure_dependency.ensure(ROOT) / "prepare_identity_volume.py"
    if not operator.is_file():
        raise QuickstartError(
            "the pinned infrastructure lacks owner initial private preplacement"
        )
    declared: dict[str, set[str]] = {}
    runtime_names: dict[str, tuple[str, str]] = {}
    for owner, station, provider_key, client_key in (
        (
            "advance-screening",
            inputs.advance_station_env,
            "AELEV_ASC_COMPUTE_TLS_VOLUME",
            "AELEV_ASC_COMPUTE_CLIENT_TLS_VOLUME",
        ),
        (
            "deep-screening",
            inputs.deep_station_env,
            "AELEV_DSS_MODEL_MODULE_TLS_VOLUME",
            "AELEV_DSS_MODEL_CLIENT_TLS_VOLUME",
        ),
    ):
        assert station is not None
        provider = read_env(station).get(provider_key, "")
        client = read_env(DISCOVERY / owner / ".env").get(client_key, "")
        if provider and client and provider == client:
            raise QuickstartError(
                "provider and client must not share private identity volumes"
            )
        declared[owner] = {name for name in (provider, client) if name}
        if provider:
            runtime_names[provider] = ("server.key", "client-ca.crt")
        if client:
            runtime_names[client] = ("client.key", "ca.crt")
    approvals = {
        state: json.loads(approval.read_text())
        for state, approval in inputs.certificate_maintenance
    }
    plans: list[tuple[IdentityVolume, Path]] = []
    seen: set[str] = set()
    for item in inputs.identity_volumes:
        if (
            item.volume in seen
            or item.volume not in declared.get(item.owner, set())
            or (item.uid, item.gid) != (10001, 10001)
        ):
            raise QuickstartError(
                "private identity volume must match its own recipe and renewal approval"
            )
        seen.add(item.volume)
        key_name, trust_name = runtime_names[item.volume]
        if item.key.name != key_name or not any(
            volume == item.volume and path.name == trust_name
            for volume, path in inputs.identity_volume_trust
        ):
            raise QuickstartError(
                "private identity needs its published key filename and explicit peer trust"
            )
        matches: list[Path] = []
        for state, binding in inputs.certificate_delivery:
            approval = approvals[state]
            ids = {
                entry["id"]
                for entry in approval["certificates"]
                if Path(entry["key"]) == item.key
            }
            spec = json.loads(binding.read_text())
            if spec["consumer_owner"] == approval["consumer_owner"] and any(
                row["id"] in ids and row["volume"] == item.volume
                for row in spec["destinations"]
            ):
                matches.append(binding)
        if len(matches) != 1:
            raise QuickstartError(
                "private identity needs one exact existing public delivery binding"
            )
        for path in (item.key, item.policy, item.settings):
            if (
                not path.is_file()
                or path.stat().st_nlink != 1
                or not 0 < path.stat().st_size <= 256 * 1024
            ):
                raise QuickstartError(
                    "owner private preplacement input is missing or invalid"
                )
        plans.append((item, matches[0]))
    for volume, _ in inputs.identity_volume_trust:
        if volume not in seen:
            raise QuickstartError(
                "explicit peer trust must belong to a declared own identity volume"
            )
    for item, binding in plans:
        trust = [
            argument
            for volume, path in inputs.identity_volume_trust
            if volume == item.volume
            for argument in ("--trust", str(path))
        ]
        run(
            [
                sys.executable,
                str(operator),
                "--binding",
                str(binding),
                "--volume",
                item.volume,
                "--key",
                str(item.key),
                "--policy",
                str(item.policy),
                "--settings",
                str(item.settings),
                "--uid",
                str(item.uid),
                "--gid",
                str(item.gid),
                *trust,
            ],
            capture=True,
        )
    info(
        "owner private identities preplaced; issuer keys remain outside runtime volumes"
    )


def maintain_certificates(inputs: FullRuntimeInputs, *, install: bool) -> None:
    """Coordinate the existing owner operator; never manufacture a receipt."""
    require_full_inputs(inputs, stations=False)
    if not inputs.certificate_maintenance:
        raise QuickstartError(
            "full runtime needs declared owner certificate maintenance; empty TLS directories are not ready"
        )
    prepare_initial_certificates(inputs)
    prepare_certificate_trust(inputs)
    if inputs.pms_kafka_identities:
        prepare_pms_kafka_identities(inputs)
    preplace_private_identities(inputs)
    operator = (
        infrastructure_dependency.ensure(ROOT) / "observability/delivery/renewal.py"
    )
    if not operator.is_file():
        raise QuickstartError(
            "the pinned infrastructure lacks the owner certificate operator"
        )
    bindings = dict(inputs.certificate_delivery)
    for state, approval in inputs.certificate_maintenance:
        actions = [("enroll", ("--input", str(approval)))]
        if state in bindings:
            actions.append(("bind-delivery", ("--input", str(bindings[state]))))
        actions.extend((("once", ()), ("check", ())))
        if install:
            actions.append(("install", ()))
        for action, extra in actions:
            try:
                run(
                    [
                        sys.executable,
                        str(operator),
                        action,
                        "--state",
                        str(state),
                        *extra,
                    ],
                    capture=True,
                )
            except subprocess.CalledProcessError as error:
                code = "OWNER_CERTIFICATE_OPERATION_FAILED"
                try:
                    value = json.loads(error.stdout or "{}")
                    candidate = value.get("code") if isinstance(value, dict) else None
                    if isinstance(candidate, str) and re.fullmatch(
                        r"[A-Z][A-Z0-9_]{0,99}", candidate
                    ):
                        code = candidate
                except (ValueError, TypeError):
                    pass
                raise QuickstartError(
                    f"owner certificate {action} failed: {code}"
                ) from None
        info("owner certificate maintenance and delivery verified")


def station_action(action: str, inputs: FullRuntimeInputs) -> None:
    require_full_inputs(inputs, stations=True)
    for owner, env_file in (
        ("advance-screening", inputs.advance_station_env),
        ("deep-screening", inputs.deep_station_env),
    ):
        command = [
            sys.executable,
            str(DISCOVERY / owner / "compute-runtime/station.py"),
            action,
            "--env-file",
            str(env_file),
        ]
        if inputs.allow_local_image_ids:
            command.append("--allow-local-image-ids")
        run(command)


def prepare_pms_kafka_identities(inputs: FullRuntimeInputs) -> None:
    """Reuse the PMS 3-file owner preparer, preserving current SQL/password APIs."""
    owner = RESEARCH / "policy-management"
    environment = read_env(owner / ".env")
    selected = Path(environment.get("AELEV_PMS_KAFKA_COMPOSE_FILE", ""))
    selected = selected if selected.is_absolute() else owner / selected
    if selected.resolve() != (owner / "deployment/compose.kafka-network.yml").resolve():
        raise QuickstartError(
            "full PMS Kafka needs its own selected directory/volume recipe"
        )
    approvals = {
        state: json.loads(approval.read_text())
        for state, approval in inputs.certificate_maintenance
    }
    plans: list[tuple[str, str, Path]] = []
    for purpose, source_key, volume_key in (
        (
            "admin",
            "AELEV_PMS_KAFKA_ADMIN_SECRET_ROOT",
            "AELEV_PMS_KAFKA_ADMIN_IDENTITY_VOLUME",
        ),
        (
            "runtime",
            "AELEV_PMS_KAFKA_SECRET_ROOT",
            "AELEV_PMS_KAFKA_RUNTIME_IDENTITY_VOLUME",
        ),
    ):
        source = Path(environment.get(source_key, ""))
        source = source if source.is_absolute() else owner / source
        source = source.resolve()
        volume = environment.get(volume_key, "")
        if not volume or not all(
            (source / name).is_file() for name in ("ca.crt", "client.crt", "client.key")
        ):
            raise QuickstartError(
                "PMS " + purpose + " requires its own complete issued Kafka identity"
            )
        matches: list[Path] = []
        for state, binding in inputs.certificate_delivery:
            approval = approvals[state]
            ids = {
                entry["id"]
                for entry in approval["certificates"]
                if Path(entry["key"]) == source / "client.key"
            }
            spec = json.loads(binding.read_text())
            if (
                spec["consumer_owner"] == approval["consumer_owner"]
                and spec["report"]["volume"] == volume
                and any(
                    row["id"] in ids and row["volume"] == volume
                    for row in spec["destinations"]
                )
            ):
                matches.append(binding)
        if len(matches) != 1:
            raise QuickstartError(
                "PMS " + purpose + " requires one exact owner renewal delivery binding"
            )
        plans.append((purpose, volume, matches[0]))
    for purpose, volume, binding in plans:
        result = run(
            [
                sys.executable,
                str(owner / "deployment/prepare_kafka_identity.py"),
                "--ensure-volume",
                str(binding),
                "--volume",
                volume,
            ],
            capture=True,
        )
        report = json.loads(result.stdout)["report_file"]
        full_compose(
            RESEARCH,
            "run",
            "--rm",
            "--no-deps",
            "-e",
            "AELEV_PMS_KAFKA_IDENTITY_REPORT_FILE=" + report,
            "policy-management-kafka-" + purpose + "-identity-preparer",
        )


def check_paused_model_workers() -> None:
    """Ask each owner to inspect only its own control state before worker start."""
    for service, module in MODEL_WORKER_CHECKS:
        full_compose(
            DISCOVERY,
            "run",
            "--rm",
            "--no-deps",
            "--entrypoint",
            "python",
            service,
            "-m",
            module,
            "--check-only",
        )


def start_full_pipeline(inputs: FullRuntimeInputs) -> None:
    require_full_inputs(inputs, stations=True)
    # Refuse reused RUNNING model controls before any full-pipeline work.
    check_paused_model_workers()
    for directory, tasks in FULL_PROVISION_TASKS.items():
        available = set(
            full_compose(directory, "config", "--services", capture=True).stdout.split()
        )
        if absent := sorted(set(tasks) - available):
            raise QuickstartError(
                "pinned owner recipes lack required provisioning roles: "
                + ", ".join(absent)
            )
        for task in tasks:
            full_compose(directory, "run", "--rm", "--no-deps", task)
    # A new model lease is forbidden until the owner's actual control check passes.
    # These checks do not construct providers, request inference or change state.
    maintain_certificates(inputs, install=True)
    station_action("doctor", inputs)
    station_action("prepare", inputs)
    station_action("start", inputs)
    full_compose(
        RESEARCH,
        "up",
        "-d",
        "--wait",
        "--wait-timeout",
        "240",
        "--no-build",
        "--no-deps",
        *FULL_RESEARCH_RUNTIME,
    )
    full_compose(
        DISCOVERY,
        "up",
        "-d",
        "--wait",
        "--wait-timeout",
        "240",
        "--no-build",
        "--no-deps",
        *FULL_DISCOVERY_RUNTIME,
    )
    station_action("status", inputs)


def require_network_kafka() -> None:
    """Full application consumers require the existing authenticated Kafka profile."""
    environment = infrastructure_dependency.ensure(ROOT) / "kafka/.env"
    if (
        not environment.is_file()
        or read_env(environment).get("AELEV_INFRASTRUCTURE_KAFKA_PROFILE") != "network"
    ):
        raise QuickstartError(
            "full runtime requires the declared Kafka network mTLS/ACL profile; local PLAINTEXT is not a substitute"
        )


def require_owner_kafka_tls() -> None:
    """A broker's TLS profile cannot replace the caller's own TLS configuration."""
    for directory, prefix in (
        (RESEARCH / "policy-management", "AELEV_PMS_"),
        (RESEARCH / "discovery-scope", "AELEV_DSC_"),
        (DISCOVERY / "zone-ingestion", "AELEV_ZIS_"),
        (DISCOVERY / "base-screening", "AELEV_BSS_"),
        (DISCOVERY / "advance-screening", "AELEV_ASC_"),
        (DISCOVERY / "deep-screening", "AELEV_DSS_"),
    ):
        if (
            read_env(directory / ".env")
            .get(prefix + "KAFKA_SECURITY_PROTOCOL", "")
            .upper()
            != "SSL"
        ):
            raise QuickstartError(
                directory.name
                + " needs its own declared SSL Kafka identity before full startup"
            )


def native_acl_commands(inputs: FullRuntimeInputs) -> list[list[str]]:
    """Validate pure owner declarations; resource ownership stays in their Source."""
    if (
        not inputs.kafka_acls
        or not inputs.kafka_bootstrap
        or not inputs.kafka_operator_properties
    ):
        raise QuickstartError(
            "full runtime needs explicit owner Kafka ACL declarations and operator inputs"
        )
    if (
        re.fullmatch(r"[A-Za-z0-9_.-]+:[0-9]{1,5}", inputs.kafka_bootstrap) is None
        or not 1 <= int(inputs.kafka_bootstrap.rsplit(":", 1)[1]) <= 65535
    ):
        raise QuickstartError(
            "Kafka operator needs one explicit routed bootstrap host:port"
        )
    if inputs.kafka_operator_properties in {".", ".."} or (
        re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", inputs.kafka_operator_properties
        )
        is None
    ):
        raise QuickstartError("Kafka operator properties must be an own filename")
    commands: list[list[str]] = []
    for path in inputs.kafka_acls:
        if (
            not path.is_absolute()
            or any(p.is_symlink() for p in (path, *path.parents))
            or not path.is_file()
            or not 0 < path.stat().st_size <= 1024 * 1024
        ):
            raise QuickstartError("owner Kafka ACL declaration is missing or invalid")
        value = json.loads(path.read_text())
        if not isinstance(value, list) or not 1 <= len(value) <= 512:
            raise QuickstartError(
                "owner Kafka ACL declaration must contain native argument lists"
            )
        for arguments in value:
            if (
                not isinstance(arguments, list)
                or not 8 <= len(arguments) <= 32
                or any(
                    not isinstance(arg, str)
                    or not arg
                    or len(arg) > 4096
                    or any(ord(char) < 32 or ord(char) == 127 for char in arg)
                    for arg in arguments
                )
            ):
                raise QuickstartError("owner Kafka ACL native arguments are invalid")
            fields: dict[str, list[str]] = {}
            index = 0
            while index < len(arguments):
                flag = arguments[index]
                if flag in {"--add", "--cluster"}:
                    item = ""
                    index += 1
                elif flag in {
                    "--allow-principal",
                    "--operation",
                    "--resource-pattern-type",
                    "--topic",
                    "--group",
                } and index + 1 < len(arguments):
                    item = arguments[index + 1]
                    index += 2
                else:
                    raise QuickstartError(
                        "Kafka ACL bootstrap allows only exact native add operations"
                    )
                fields.setdefault(flag, []).append(item)
            resources = set(fields) & {"--topic", "--group", "--cluster"}
            principals = fields.get("--allow-principal", [])
            operations = fields.get("--operation", [])
            if (
                fields.get("--add") != [""]
                or fields.get("--resource-pattern-type") != ["literal"]
                or len(principals) != 1
                or not principals[0].startswith("User:")
                or len(principals[0]) <= 5
                or "*" in principals[0]
                or len(resources) != 1
                or not operations
                or len(operations) != len(set(operations))
            ):
                raise QuickstartError(
                    "Kafka ACL bootstrap requires one literal resource and exact principal"
                )
            resource = next(iter(resources))
            allowed = {
                "--topic": {"Create", "Describe", "DescribeConfigs", "Read", "Write"},
                "--group": {"Read", "Describe"},
                "--cluster": {"IdempotentWrite"},
            }[resource]
            if (
                not set(operations) <= allowed
                or len(fields[resource]) != 1
                or (
                    resource != "--cluster"
                    and re.fullmatch(
                        r"[A-Za-z0-9][A-Za-z0-9._:-]{0,254}", fields[resource][0]
                    )
                    is None
                )
            ):
                raise QuickstartError(
                    "Kafka ACL bootstrap refuses wildcard or administrative expansion"
                )
            if arguments not in commands:
                commands.append(arguments)
    return commands


def apply_kafka_permissions(
    inputs: FullRuntimeInputs, commands: list[list[str]]
) -> None:
    installation = infrastructure_dependency.ensure(ROOT)
    recipe = installation / "kafka/compose.operator.yml"
    if not recipe.is_file():
        raise QuickstartError(
            "the pinned infrastructure lacks the native Kafka operator recipe"
        )
    prefix = [
        "docker",
        "compose",
        "--env-file",
        str(installation / "kafka/.env"),
        "-f",
        str(recipe),
        "--profile",
        "provision",
        "run",
        "--rm",
        "--no-deps",
        "kafka-acl-provisioner",
        "--bootstrap-server",
        inputs.kafka_bootstrap,
        "--command-config",
        "/run/secrets/kafka-operator/" + inputs.kafka_operator_properties,
    ]
    for arguments in commands:
        run([*prefix, *arguments], capture=True)
    info("native owner Kafka ACL operations applied before topic provisioning")


def require_tools() -> None:
    if sys.version_info[:2] < MINIMUM_OPERATOR_PYTHON:
        raise QuickstartError("Python 3.11 or newer is required")
    for command in ("docker", "openssl"):
        if shutil.which(command) is None:
            raise QuickstartError(f"required command is unavailable: {command}")
    run(["docker", "version"], capture=True)
    version = compose(INFRASTRUCTURE, "version", "--short", capture=True).stdout.strip()
    match = re.search(r"(?:^|v)(\d+)\.(\d+)\.(\d+)", version)
    if match is None:
        raise QuickstartError("Docker Compose version could not be determined")
    if tuple(map(int, match.groups())) < (2, 24, 4):
        raise QuickstartError("Docker Compose 2.24.4 or newer is required")


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text().splitlines():
        if line and not line.lstrip().startswith("#"):
            key, separator, value = line.partition("=")
            if not separator or key in values:
                raise QuickstartError(f"invalid environment template: {path}")
            values[key] = value
    return values


def write_private(path: Path, value: str | bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    descriptor = os.open(path, flags, mode)
    with os.fdopen(descriptor, "wb") as output:
        output.write(value.encode() if isinstance(value, str) else value)


def initialize_env(path: Path, updates: dict[str, str] | None = None) -> None:
    if path.exists():
        return
    example = path.with_name(".env.example")
    if not example.is_file():
        raise QuickstartError(f"missing environment template: {example}")
    values = read_env(example)
    values.update(updates or {})
    write_private(path, "".join(f"{key}={value}\n" for key, value in values.items()))


def synchronize_env_keys(
    path: Path, keys: tuple[str, ...], *, only_missing: bool = False
) -> None:
    """Copy selected public settings from the template without touching other keys."""
    if only_missing:
        current = read_env(path)
        keys = tuple(key for key in keys if key not in current)
        if not keys:
            return
    example = read_env(path.with_name(".env.example"))
    absent = [key for key in keys if key not in example]
    if absent:
        raise QuickstartError(
            f"missing environment template keys for {path}: {', '.join(absent)}"
        )
    source = path.read_text().splitlines()
    synchronized: list[str] = []
    observed: set[str] = set()
    changed = False
    for line in source:
        key, separator, _ = line.partition("=")
        if separator and not line.lstrip().startswith("#") and key in keys:
            if key in observed:
                raise QuickstartError(f"duplicate environment key in {path}: {key}")
            observed.add(key)
            replacement = f"{key}={example[key]}"
            synchronized.append(replacement)
            changed = changed or replacement != line
        else:
            synchronized.append(line)
    for key in keys:
        if key not in observed:
            synchronized.append(f"{key}={example[key]}")
            changed = True
    if not changed:
        return
    mode = path.stat().st_mode & 0o777
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".env.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            output.write("\n".join(synchronized) + "\n")
        temporary.chmod(mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def openssl(*arguments: str) -> None:
    run(["openssl", *arguments], capture=True)


def status_identity_trusted(certificate: Path) -> bool:
    try:
        run(
            [
                "openssl",
                "verify",
                "-CAfile",
                str(PLATFORM / "secrets/nginx/publisher-ca.crt"),
                str(certificate),
            ],
            capture=True,
        )
    except subprocess.CalledProcessError:
        return False
    return True


def rotate_status_identity(status: Path) -> None:
    with tempfile.TemporaryDirectory(
        prefix=".status-identity-", dir=status.parent
    ) as temporary:
        staged = Path(temporary) / "status"
        run(
            [
                sys.executable,
                str(PLATFORM / "client/src/aelev_platform_ui_client/prepare.py"),
                "--root",
                str(staged),
                "--ca-cert",
                str(PLATFORM / "secrets/issuer/publisher.crt"),
                "--ca-key",
                str(PLATFORM / "secrets/issuer/publisher.key"),
            ]
        )
        os.replace(staged / "publisher.key", status / "publisher.key")
        os.replace(staged / "publisher.crt", status / "publisher.crt")
        directory = os.open(status, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def prepare_status_identity(owner: Path) -> None:
    status = owner / "secrets/status"
    admin = owner / "secrets/status-admin"
    certificate = status / "publisher.crt"
    key = status / "publisher.key"
    if certificate.exists() != key.exists():
        raise QuickstartError(f"partial status publisher identity exists: {owner}")
    if certificate.exists():
        if not status_identity_trusted(certificate):
            rotate_status_identity(status)
            info(f"rotated untrusted local status publisher identity: {owner.name}")
        write_private(
            status / "shell-ca.crt",
            (PLATFORM / "secrets/nginx/ca.crt").read_bytes(),
            0o640,
        )
        write_private(
            status / "identity-ca.crt",
            (KEYCLOAK / "secrets/https/ca.crt").read_bytes(),
            0o640,
        )
        write_private(admin / "admin-user", "admin\n", 0o640)
        write_private(
            admin / "admin-password",
            (KEYCLOAK / "secrets/admin-password").read_bytes(),
            0o640,
        )
        return
    run(
        [
            sys.executable,
            str(PLATFORM / "client/src/aelev_platform_ui_client/prepare.py"),
            "--root",
            str(status),
            "--ca-cert",
            str(PLATFORM / "secrets/issuer/publisher.crt"),
            "--ca-key",
            str(PLATFORM / "secrets/issuer/publisher.key"),
            "--trust",
            f"shell-ca.crt={PLATFORM / 'secrets/nginx/ca.crt'}",
            "--trust",
            f"identity-ca.crt={KEYCLOAK / 'secrets/https/ca.crt'}",
            "--admin-root",
            str(admin),
            "--admin-user",
            "admin",
            "--admin-password-file",
            str(KEYCLOAK / "secrets/admin-password"),
        ]
    )


def database_identity_directory(owner: str) -> Path:
    directory = DISCOVERY / owner.replace("_", "-")
    if owner == "deep_screening":
        environment = directory / ".env"
        value = read_env(environment).get(
            "AELEV_DSS_DATABASE_SECRET_ROOT", "./secrets/database"
        )
        path = Path(value)
        return path if path.is_absolute() else directory / path
    return directory / "secrets/database"


def issue_database_identity(owner: str) -> None:
    directory = database_identity_directory(owner)
    required = (
        directory / "url",
        directory / "ca.crt",
        directory / "client.crt",
        directory / "client.key",
    )
    if all(path.is_file() for path in required):
        return
    if owner == "deep_screening" and (directory / "password").exists():
        raise QuickstartError(
            "Deep Screening uses a legacy database; "
            "verified owner migration is required before startup"
        )
    if any(path.exists() for path in required):
        raise QuickstartError(f"partial database identity exists for {owner}")
    issuer = POSTGRESQL / "secrets/issuer/postgresql.crt"
    issuer_key = POSTGRESQL / "secrets/issuer/postgresql.key"
    if not issuer.is_file() or not issuer_key.is_file():
        if owner == "deep_screening":
            raise QuickstartError(
                "Deep Screening requires its delivered PostgreSQL TLS identity"
            )
        info(f"preserving the deployed external database identity for {owner}")
        return
    directory.mkdir(parents=True, exist_ok=True)
    password = secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory(prefix=f"drp-{owner}-db-") as temporary:
        scratch = Path(temporary)
        openssl(
            "req",
            "-new",
            "-newkey",
            "rsa:3072",
            "-nodes",
            "-subj",
            f"/CN={owner}",
            "-keyout",
            str(directory / "client.key"),
            "-out",
            str(scratch / "client.csr"),
        )
        (scratch / "extensions").write_text(
            "basicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=clientAuth\n"
        )
        openssl(
            "x509",
            "-req",
            "-days",
            "90",
            "-sha256",
            "-in",
            str(scratch / "client.csr"),
            "-CA",
            str(issuer),
            "-CAkey",
            str(issuer_key),
            "-set_serial",
            str(secrets.randbits(128)),
            "-extfile",
            str(scratch / "extensions"),
            "-out",
            str(directory / "client.crt"),
        )
    shutil.copyfile(issuer, directory / "ca.crt")
    encoded = urllib.parse.quote(password, safe="")
    url = (
        f"postgresql+psycopg://{owner}:{encoded}@/{owner}"
        "?host=postgresql-1,postgresql-2,postgresql-3"
        "&port=15432,25432,35432&target_session_attrs=read-write"
        "&sslmode=verify-full&sslrootcert=/run/secrets/database/ca.crt"
        "&sslcert=/run/secrets/database/client.crt"
        "&sslkey=/run/secrets/database/client.key&connect_timeout=3\n"
    )
    write_private(directory / "url", url)
    write_private(directory / ".quickstart-password", password + "\n")
    for path in required:
        path.chmod(0o600)


def initialize_functional_secrets() -> None:
    for owner in STATUS_OWNERS:
        prepare_status_identity(owner)
    identity_ca = KEYCLOAK / "secrets/https/ca.crt"
    for owner in OIDC_CA_OWNERS:
        target = owner / "secrets/identity/ca.crt"
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(identity_ca, target)
    policy = RESEARCH / "policy-management"
    if not (policy / "secrets/oidc-ca").exists():
        shutil.copyfile(identity_ca, policy / "secrets/oidc-ca")
    write_private(
        policy / "secrets/database-password", secrets.token_urlsafe(32) + "\n"
    )
    policy_ui = policy / "secrets/ui"
    if not (policy_ui / "server.crt").exists():
        policy_ui.mkdir(parents=True, exist_ok=True)
        openssl(
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "365",
            "-subj",
            "/CN=policy-management-ui",
            "-addext",
            "subjectAltName=DNS:policy-management-ui,DNS:localhost,IP:127.0.0.1",
            "-keyout",
            str(policy_ui / "server.key"),
            "-out",
            str(policy_ui / "server.crt"),
        )
        shutil.copyfile(identity_ca, policy_ui / "oidc-ca.crt")
        (policy_ui / "server.key").chmod(0o600)
    write_private(
        RESEARCH / "discovery-scope/secrets/database/password",
        secrets.token_urlsafe(32) + "\n",
    )
    for owner in DATABASE_OWNERS:
        issue_database_identity(owner)
    object_storage = DISCOVERY / "zone-ingestion/secrets/object-storage"
    write_private(
        object_storage / "access-key", "drp-zone-" + secrets.token_hex(8) + "\n"
    )
    write_private(object_storage / "secret-key", secrets.token_urlsafe(40) + "\n")
    if not (object_storage / "ca.crt").exists():
        object_storage.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(MINIO / "secrets/sites-ca.crt", object_storage / "ca.crt")
    empty_directories = (
        RESEARCH / "policy-management/secrets/telemetry/client",
        RESEARCH / "discovery-scope/secrets/kafka",
        RESEARCH / "discovery-scope/secrets/kafka-admin",
        DISCOVERY / "zone-ingestion/secrets/kafka",
        DISCOVERY / "zone-ingestion/secrets/kafka-admin",
        DISCOVERY / "zone-ingestion/secrets/kafka-reader",
        DISCOVERY / "zone-ingestion/secrets/telemetry/client",
        DISCOVERY / "base-screening/secrets/kafka",
        DISCOVERY / "base-screening/secrets/kafka-admin",
        DISCOVERY / "base-screening/secrets/telemetry/client",
        DISCOVERY / "advance-screening/secrets/kafka",
        DISCOVERY / "advance-screening/secrets/kafka-admin",
        DISCOVERY / "advance-screening/secrets/telemetry/client",
        DISCOVERY / "deep-screening/secrets/kafka",
        DISCOVERY / "deep-screening/secrets/kafka-admin",
        DISCOVERY / "deep-screening/secrets/model-client",
        DISCOVERY / "deep-screening/secrets/egress",
        DISCOVERY / "deep-screening/runtime/compute-admission",
    )
    for directory in empty_directories:
        directory.mkdir(parents=True, exist_ok=True)


def infrastructure(
    command: str,
    *arguments: str,
    full_runtime: bool = False,
    capabilities: tuple[str, ...] = CAPABILITIES,
) -> None:
    installation = infrastructure_dependency.ensure(ROOT)
    run(
        [
            sys.executable,
            str(installation / "bootstrap.py"),
            command,
            *(
                ("--full-runtime",)
                if full_runtime
                else (
                    argument
                    for capability in capabilities
                    for argument in ("--capability", capability)
                )
            ),
            *arguments,
        ],
        cwd=installation,
    )


def initialize(*, full_runtime: bool = False) -> None:
    infrastructure_dependency.ensure(ROOT)
    require_tools()
    if ROOT.joinpath(".git").exists() is False:
        raise QuickstartError("run the quickstart from a Git checkout")
    if full_runtime:
        infrastructure("init", full_runtime=True)
    else:
        infrastructure("init")
    initialize_env(RESEARCH / ".env")
    initialize_env(DISCOVERY / ".env")
    initialize_env(
        RESEARCH / "policy-management/.env",
        {
            "AELEV_PMS_PRESENTATION_UI_PROVISION_UID": str(os.getuid()),
            "AELEV_PMS_PRESENTATION_UI_SECRET_GID": str(os.getgid()),
            "AELEV_PMS_UI_SECRET_GID": str(os.getgid()),
        },
    )
    discovery_scope_env = RESEARCH / "discovery-scope/.env"
    initialize_env(
        discovery_scope_env,
        {
            "AELEV_DSC_PRESENTATION_UI_PROVISION_UID": str(os.getuid()),
            "AELEV_DSC_SECRET_GID": str(os.getgid()),
        },
    )
    synchronize_env_keys(
        discovery_scope_env, DISCOVERY_SCOPE_ENV_KEYS, only_missing=full_runtime
    )
    initialize_env(
        DISCOVERY / "zone-ingestion/.env",
        {
            "AELEV_ZIS_PRESENTATION_UI_PROVISION_UID": str(os.getuid()),
            "AELEV_ZIS_PRESENTATION_UI_SECRET_GID": str(os.getgid()),
            "AELEV_ZIS_SECRET_GID": str(os.getgid()),
        },
    )
    initialize_env(
        DISCOVERY / "base-screening/.env",
        {
            "AELEV_BSS_PRESENTATION_UI_PROVISION_UID": str(os.getuid()),
            "AELEV_BSS_SECRET_GID": str(os.getgid()),
        },
    )
    initialize_env(
        DISCOVERY / "advance-screening/.env",
        {
            "AELEV_ASC_PRESENTATION_UI_PROVISION_UID": str(os.getuid()),
            "AELEV_ASC_SECRET_GID": str(os.getgid()),
            "AELEV_ASC_MODEL_DIGEST": "UNCONFIGURED",
        },
    )
    deep_screening_env = DISCOVERY / "deep-screening/.env"
    initialize_env(
        deep_screening_env,
        {
            "AELEV_DSS_PRESENTATION_UI_PROVISION_UID": str(os.getuid()),
            "AELEV_DSS_SECRET_GID": str(os.getgid()),
            "AELEV_DSS_MODEL_ENDPOINT": "",
            "AELEV_DSS_MODEL_RELEASE_DIGEST": "",
        },
    )
    synchronize_env_keys(
        deep_screening_env, DEEP_SCREENING_ENV_KEYS, only_missing=full_runtime
    )
    existing_deep = read_env(deep_screening_env)
    added_deep_keys = tuple(
        key
        for key in (
            "AELEV_DSS_DATABASE_NETWORK",
            "AELEV_DSS_DATABASE_IDENTITY_VOLUME",
            "AELEV_DSS_DATABASE_IDENTITY_EXTERNAL",
            "AELEV_DSS_IDENTITY_NETWORK",
        )
        if key not in existing_deep
    )
    if added_deep_keys:
        synchronize_env_keys(deep_screening_env, added_deep_keys)
    for group in (RESEARCH, DISCOVERY):
        for example in sorted(group.glob("**/.env.example")):
            initialize_env(example.with_name(".env"))
    initialize_functional_secrets()
    for directory in (RESEARCH, DISCOVERY):
        compose(directory, "config", "--quiet")
    info("local configuration prepared without printing credentials")


def build(*, full_runtime: bool = False) -> None:
    if full_runtime:
        infrastructure("build", full_runtime=True)
    else:
        infrastructure("build")
    for directory, services in BUILD_SERVICES.items():
        info(f"building {directory.relative_to(ROOT)}")
        if full_runtime:
            selected = (
                FULL_RESEARCH_RUNTIME
                if directory == RESEARCH
                else FULL_DISCOVERY_RUNTIME
            )
            full_compose(directory, "build", *dict.fromkeys((*services, *selected)))
        else:
            compose(directory, "build", *services)


def configured_services(directory: Path) -> set[str]:
    result = compose(directory, "config", "--services", capture=True)
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}


def stop_forbidden_roles() -> None:
    for directory in (DISCOVERY,):
        forbidden = sorted(configured_services(directory) & FORBIDDEN_SERVICES)
        if forbidden:
            compose(directory, "stop", *forbidden)


def wait_url(url: str, *, cafile: Path | None = None, timeout: int = 180) -> None:
    context = ssl.create_default_context(cafile=str(cafile)) if cafile else None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, context=context, timeout=5) as response:
                if response.status < 500:
                    return
        except (OSError, urllib.error.URLError):
            time.sleep(2)
    raise QuickstartError(f"service did not become available: {url}")


def provision_database(name: str) -> None:
    password_file = database_identity_directory(name) / ".quickstart-password"
    if not password_file.is_file():
        info(f"preserving the existing database role: {name}")
        return
    password = password_file.read_text().strip()
    environment = {
        "AELEV_INFRASTRUCTURE_POSTGRESQL_PROVISION_DATABASE": name,
        "AELEV_INFRASTRUCTURE_POSTGRESQL_PROVISION_ROLE": name,
        "AELEV_INFRASTRUCTURE_POSTGRESQL_PROVISION_PASSWORD": password,
    }
    compose(
        INFRASTRUCTURE,
        "run",
        "--rm",
        "-e",
        "AELEV_INFRASTRUCTURE_POSTGRESQL_PROVISION_DATABASE",
        "-e",
        "AELEV_INFRASTRUCTURE_POSTGRESQL_PROVISION_ROLE",
        "-e",
        "AELEV_INFRASTRUCTURE_POSTGRESQL_PROVISION_PASSWORD",
        "database-provisioner",
        environment=environment,
    )


def run_task(directory: Path, service: str) -> None:
    compose(directory, "run", "--rm", service)


def has_installed_advance_runtime() -> bool:
    path = DISCOVERY / "advance-screening/.env"
    if not path.is_file():
        return False
    selected = read_env(path).get("AELEV_ASC_DEPLOYMENT_COMPOSE_FILE", "")
    return "runtime/installed/" in selected


def up(
    *, full_runtime: bool = False, full_inputs: FullRuntimeInputs | None = None
) -> None:
    inputs = full_inputs or FullRuntimeInputs()
    acl_commands: list[list[str]] = []
    if full_runtime:
        require_full_inputs(inputs, stations=True)
        acl_commands = native_acl_commands(inputs)
        initialize(full_runtime=True)
    else:
        initialize()
    if os.environ.get("DRP_QUICKSTART_SKIP_BUILD") != "1":
        if full_runtime:
            build(full_runtime=True)
        else:
            build()
    if not full_runtime:
        stop_forbidden_roles()
    else:
        require_network_kafka()
        require_owner_kafka_tls()
        # Prepare/deliver before any infrastructure compute receiver can start.
        maintain_certificates(inputs, install=True)
    info("starting infrastructure required by the product")
    if full_runtime:
        # Same root project and broker volume; Translator may start only after ACLs.
        infrastructure("up", "--no-build", capabilities=("kafka",))
        apply_kafka_permissions(inputs, acl_commands)
        infrastructure("up", "--no-build", full_runtime=True)
    else:
        infrastructure("up", "--no-build")
    wait_url(
        "https://127.0.0.1:18443/realms/master",
        cafile=KEYCLOAK / "secrets/https/ca.crt",
        timeout=300,
    )
    for name in DATABASE_OWNERS:
        provision_database(name)
    if (MINIO / "secrets/sites-ca.crt").is_file():
        access = (
            (DISCOVERY / "zone-ingestion/secrets/object-storage/access-key")
            .read_text()
            .strip()
        )
        secret = (
            (DISCOVERY / "zone-ingestion/secrets/object-storage/secret-key")
            .read_text()
            .strip()
        )
        compose(
            INFRASTRUCTURE,
            "run",
            "--rm",
            "--no-deps",
            "-e",
            "AELEV_INFRASTRUCTURE_MINIO_PROVISION_BUCKET",
            "-e",
            "AELEV_INFRASTRUCTURE_MINIO_PROVISION_ACCESS_KEY",
            "-e",
            "AELEV_INFRASTRUCTURE_MINIO_PROVISION_SECRET_KEY",
            "-e",
            "AELEV_INFRASTRUCTURE_MINIO_PROVISION_POLICY",
            "bucket-provisioner",
            environment={
                "AELEV_INFRASTRUCTURE_MINIO_PROVISION_BUCKET": (
                    "zone-ingestion-revisions"
                ),
                "AELEV_INFRASTRUCTURE_MINIO_PROVISION_ACCESS_KEY": access,
                "AELEV_INFRASTRUCTURE_MINIO_PROVISION_SECRET_KEY": secret,
                "AELEV_INFRASTRUCTURE_MINIO_PROVISION_POLICY": (
                    "zone-ingestion-revisions"
                ),
            },
        )
    else:
        info(
            "preserving the existing object-storage bucket "
            "without restoring its offline CA bundle"
        )
    wait_url(
        "https://127.0.0.1:18082/healthz", cafile=PLATFORM / "secrets/nginx/ca.crt"
    )

    for task in (
        "policy-management-topic-provisioner",
        "policy-management-migrator",
        "discovery-scope-topic-provisioner",
        "discovery-scope-migrator",
    ):
        run_task(RESEARCH, task)
    for task in (
        "policy-management-oidc-provision",
        "policy-management-status-provision",
        "discovery-scope-oidc-provision",
        "discovery-scope-status-provision",
    ):
        run_task(RESEARCH, task)
    compose(RESEARCH, "up", "-d", "--no-build", "--no-deps", *RESEARCH_RUNTIME)

    discovery_tasks = list(DISCOVERY_PROVISION_TASKS)
    if not full_runtime and has_installed_advance_runtime():
        info("preserving the existing installer-managed Advance Screening deployment")
    else:
        discovery_tasks.extend(
            (
                "advance-screening-topic-provisioner",
                "advance-screening-migrator",
                "advance-screening-oidc-provision",
                "advance-screening-status-provision",
            )
        )
    for task in discovery_tasks:
        run_task(DISCOVERY, task)
    compose(DISCOVERY, "up", "-d", "--no-build", "--no-deps", *DISCOVERY_RUNTIME)
    if full_runtime:
        start_full_pipeline(inputs)
        status(wait=True, full_runtime=True, full_inputs=inputs)
    else:
        status(wait=True)
    info("DRP is ready: https://127.0.0.1:18082")
    info("login: platform-operator")
    info(
        "password file: "
        "services/infrastructure/platform-ui/secrets/provision/operator-password"
    )
    if full_runtime:
        info(
            "full owner runtime started; model workers remain PAUSED, no RESUME was issued"
        )
    else:
        info("LLM models and Translator compute/queue roles were not started")


def running_services(*, full_runtime: bool = False) -> set[str]:
    result = set()
    for directory in (RESEARCH, DISCOVERY):
        operation = full_compose if full_runtime else compose
        output = operation(
            directory, "ps", "--status", "running", "--services", capture=True
        )
        result.update(
            line.strip() for line in output.stdout.splitlines() if line.strip()
        )
    return result


def status(
    *,
    wait: bool = False,
    full_runtime: bool = False,
    full_inputs: FullRuntimeInputs | None = None,
) -> None:
    urls = (
        (
            "Platform UI",
            "https://127.0.0.1:18082/healthz",
            PLATFORM / "secrets/nginx/ca.crt",
        ),
        ("Policy Management", "http://127.0.0.1:18088/", None),
        ("Discovery Scope", "http://127.0.0.1:18089/", None),
        ("Zone Ingestion", "http://127.0.0.1:18083/", None),
        ("Base Screening", "http://127.0.0.1:18084/", None),
        ("Advance Screening", "http://127.0.0.1:18085/", None),
        ("Deep Screening", "http://127.0.0.1:18086/", None),
    )
    for name, url, ca in urls:
        if wait:
            wait_url(url, cafile=ca, timeout=240)
        else:
            wait_url(url, cafile=ca, timeout=5)
        info(f"ready: {name} ({url})")
    if full_runtime:
        actual = running_services(full_runtime=True)
        required = set(FULL_RESEARCH_RUNTIME) | set(FULL_DISCOVERY_RUNTIME)
        absent = sorted(required - actual)
        if absent:
            raise QuickstartError(
                "required owner runtime roles are not running: " + ", ".join(absent)
            )
        station_action("status", full_inputs or FullRuntimeInputs())
        info(
            "runtime liveness is separate from owner processing state and E2E acceptance"
        )
        return
    forbidden = sorted(running_services() & FORBIDDEN_SERVICES)
    if forbidden:
        raise QuickstartError(
            "forbidden compute/queue roles are running: " + ", ".join(forbidden)
        )


def down(
    *, full_runtime: bool = False, full_inputs: FullRuntimeInputs | None = None
) -> None:
    if full_runtime:
        require_full_inputs(full_inputs or FullRuntimeInputs(), stations=True)
        # Refuse a stop while processing is active; no hidden PAUSE/control write.
        check_paused_model_workers()
        full_compose(DISCOVERY, "stop", *FULL_DISCOVERY_RUNTIME)
        full_compose(RESEARCH, "stop", *FULL_RESEARCH_RUNTIME)
        station_action("stop", full_inputs or FullRuntimeInputs())
    else:
        compose(DISCOVERY, "stop", *DISCOVERY_RUNTIME)
        compose(RESEARCH, "stop", *RESEARCH_RUNTIME)
    info(
        "product containers stopped; infrastructure, other consumers, "
        "volumes and credentials were preserved"
    )


def plan(*, full_runtime: bool = False) -> None:
    payload = {
        "infrastructure": {
            "release": infrastructure_dependency.load(ROOT)["version"],
            "capabilities": "owner full-runtime profile"
            if full_runtime
            else CAPABILITIES,
        },
        "research_management": FULL_RESEARCH_RUNTIME
        if full_runtime
        else RESEARCH_RUNTIME,
        "discovery": FULL_DISCOVERY_RUNTIME if full_runtime else DISCOVERY_RUNTIME,
        "forbidden": ["advance-screening-trainer"]
        if full_runtime
        else sorted(FORBIDDEN_SERVICES),
        "models_included": full_runtime,
        "opaque_images_supplied_by_owners": full_runtime,
        "implicit_resume": False,
        "full_runtime": full_runtime,
    }
    print(json.dumps(payload, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=("deps", "init", "build", "up", "status", "down", "plan"),
        nargs="?",
        default="up",
    )
    parser.add_argument("--upgrade-from", type=Path)
    parser.add_argument("--rollback", action="store_true")
    parser.add_argument("--full-runtime", action="store_true")
    parser.add_argument("--allow-local-image-ids", action="store_true")
    parser.add_argument("--advance-station-env", type=Path)
    parser.add_argument("--deep-station-env", type=Path)
    parser.add_argument(
        "--certificate-maintenance",
        nargs=2,
        action="append",
        type=Path,
        default=[],
        metavar=("STATE", "APPROVAL"),
    )
    parser.add_argument(
        "--certificate-delivery",
        nargs=2,
        action="append",
        type=Path,
        default=[],
        metavar=("STATE", "BINDING"),
    )
    parser.add_argument(
        "--initial-certificate",
        nargs=4,
        action="append",
        default=[],
        metavar=("OUTPUT_STEM", "ISSUER_STEM", "EKU", "SANS"),
    )
    parser.add_argument(
        "--local-certificate-authority",
        type=Path,
        action="append",
        default=[],
        metavar="ISSUER_STEM",
    )
    parser.add_argument(
        "--certificate-trust",
        nargs=2,
        action="append",
        type=Path,
        default=[],
        metavar=("ISSUER_CERTIFICATE", "OUTPUT"),
    )
    parser.add_argument(
        "--identity-volume",
        nargs=7,
        action="append",
        default=[],
        metavar=(
            "OWNER",
            "VOLUME",
            "UID",
            "GID",
            "KEY",
            "IDENTITY_POLICY",
            "LIFECYCLE_SETTINGS",
        ),
    )
    parser.add_argument("--kafka-acls", type=Path, action="append", default=[])
    parser.add_argument(
        "--identity-volume-trust",
        nargs=2,
        action="append",
        default=[],
        metavar=("VOLUME", "PUBLIC_CA"),
    )
    parser.add_argument("--kafka-bootstrap-server", default="")
    parser.add_argument("--kafka-operator-properties", default="")
    arguments = parser.parse_args()
    if not arguments.full_runtime and (
        arguments.allow_local_image_ids
        or arguments.advance_station_env
        or arguments.deep_station_env
        or arguments.certificate_maintenance
        or arguments.certificate_delivery
        or arguments.initial_certificate
        or arguments.local_certificate_authority
        or arguments.certificate_trust
        or arguments.identity_volume
        or arguments.identity_volume_trust
        or arguments.kafka_acls
        or arguments.kafka_bootstrap_server
        or arguments.kafka_operator_properties
    ):
        parser.error("owner compute/certificate options require --full-runtime")
    if (arguments.upgrade_from and arguments.command != "deps") or (
        arguments.rollback and not arguments.upgrade_from
    ):
        parser.error("migration options require deps --upgrade-from PREVIOUS_LOCK")
    try:
        inputs = FullRuntimeInputs(
            advance_station_env=arguments.advance_station_env,
            deep_station_env=arguments.deep_station_env,
            certificate_maintenance=tuple(
                tuple(pair) for pair in arguments.certificate_maintenance
            ),
            certificate_delivery=tuple(
                tuple(pair) for pair in arguments.certificate_delivery
            ),
            allow_local_image_ids=arguments.allow_local_image_ids,
            initial_certificates=tuple(
                InitialCertificate(Path(output), Path(issuer), usages, sans)
                for output, issuer, usages, sans in arguments.initial_certificate
            ),
            local_certificate_authorities=tuple(arguments.local_certificate_authority),
            certificate_trust=tuple(
                tuple(pair) for pair in arguments.certificate_trust
            ),
            identity_volumes=tuple(
                IdentityVolume(
                    owner,
                    volume,
                    int(uid),
                    int(gid),
                    Path(key),
                    Path(policy),
                    Path(settings),
                )
                for owner, volume, uid, gid, key, policy, settings in arguments.identity_volume
            ),
            identity_volume_trust=tuple(
                (volume, Path(path)) for volume, path in arguments.identity_volume_trust
            ),
            kafka_acls=tuple(arguments.kafka_acls),
            kafka_bootstrap=arguments.kafka_bootstrap_server,
            kafka_operator_properties=arguments.kafka_operator_properties,
            pms_kafka_identities=arguments.full_runtime,
        )
        {
            "deps": lambda: (
                infrastructure_dependency.upgrade(
                    ROOT, arguments.upgrade_from.resolve(), rollback=arguments.rollback
                )
                if arguments.upgrade_from
                else infrastructure_dependency.ensure(ROOT)
            ),
            "init": lambda: (
                (
                    initialize(full_runtime=True),
                    maintain_certificates(inputs, install=True),
                )
                if arguments.full_runtime
                else initialize()
            ),
            "build": lambda: (
                (initialize(full_runtime=True), build(full_runtime=True))
                if arguments.full_runtime
                else (initialize(), build())
            ),
            "up": lambda: up(full_runtime=True, full_inputs=inputs)
            if arguments.full_runtime
            else up(),
            "status": lambda: status(full_runtime=True, full_inputs=inputs)
            if arguments.full_runtime
            else status(),
            "down": lambda: down(full_runtime=True, full_inputs=inputs)
            if arguments.full_runtime
            else down(),
            "plan": lambda: plan(full_runtime=arguments.full_runtime),
        }[arguments.command]()
    except (
        QuickstartError,
        subprocess.CalledProcessError,
        OSError,
        ValueError,
    ) as error:
        print(f"[drp] ERROR: {error}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
