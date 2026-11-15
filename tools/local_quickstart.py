#!/usr/bin/env python3
"""Idempotent local DRP quickstart without model or translation compute roles."""

from __future__ import annotations

import argparse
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
            *native_compute_arguments(directory),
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


def native_compute_arguments(directory: Path) -> list[str]:
    """Retain explicitly configured owner SVID transports in the group recipe."""
    if directory != DISCOVERY:
        return []
    selected: list[tuple[Path, Path]] = []
    for owner, prefix in (
        ("advance-screening", "AELEV_ASC_COMPUTE_CLIENT_"),
        ("deep-screening", "AELEV_DSS_MODEL_CLIENT_"),
    ):
        owner_root = directory / owner
        owner_env = owner_root / ".env"
        if not owner_env.is_file():
            continue
        values = read_env(owner_env)
        volume = values.get(prefix + "SVID_VOLUME", "").strip()
        policy = values.get(prefix + "IDENTITY_FILE", "").strip()
        if not volume and not policy:
            continue
        if not volume or not policy:
            raise QuickstartError(f"incomplete native compute identity for {owner}")
        selected.append(
            (owner_env, owner_root / "deployment/compose.compute-client.spire.yml")
        )
    if not selected:
        return []
    arguments = []
    if (directory / ".env").is_file():
        arguments.extend(("--env-file", str(directory / ".env")))
    for owner_env, _ in selected:
        arguments.extend(("--env-file", str(owner_env)))
    arguments.extend(("--file", str(directory / "compose.yml")))
    for _, overlay in selected:
        arguments.extend(("--file", str(overlay)))
    return arguments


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


def synchronize_env_keys(path: Path, keys: tuple[str, ...]) -> None:
    """Copy selected public settings from the template without touching other keys."""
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


def infrastructure(command: str, *arguments: str) -> None:
    installation = infrastructure_dependency.ensure(ROOT)
    run(
        [
            sys.executable,
            str(installation / "bootstrap.py"),
            command,
            *(
                argument
                for capability in CAPABILITIES
                for argument in ("--capability", capability)
            ),
            *arguments,
        ]
    )


def initialize() -> None:
    infrastructure_dependency.ensure(ROOT)
    require_tools()
    if ROOT.joinpath(".git").exists() is False:
        raise QuickstartError("run the quickstart from a Git checkout")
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
    synchronize_env_keys(discovery_scope_env, DISCOVERY_SCOPE_ENV_KEYS)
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
    synchronize_env_keys(deep_screening_env, DEEP_SCREENING_ENV_KEYS)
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


def build() -> None:
    infrastructure("build")
    for directory, services in BUILD_SERVICES.items():
        info(f"building {directory.relative_to(ROOT)}")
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


def up() -> None:
    initialize()
    if os.environ.get("DRP_QUICKSTART_SKIP_BUILD") != "1":
        build()
    stop_forbidden_roles()
    info("starting infrastructure required by the product")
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
            "bucket-provisioner",
            environment={
                "AELEV_INFRASTRUCTURE_MINIO_PROVISION_BUCKET": (
                    "zone-ingestion-revisions"
                ),
                "AELEV_INFRASTRUCTURE_MINIO_PROVISION_ACCESS_KEY": access,
                "AELEV_INFRASTRUCTURE_MINIO_PROVISION_SECRET_KEY": secret,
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
    if has_installed_advance_runtime():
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
    status(wait=True)
    info("DRP is ready: https://127.0.0.1:18082")
    info("login: platform-operator")
    info(
        "password file: "
        "services/infrastructure/platform-ui/secrets/provision/operator-password"
    )
    info("LLM models and Translator compute/queue roles were not started")


def running_services() -> set[str]:
    result = set()
    for directory in (RESEARCH, DISCOVERY):
        output = compose(
            directory, "ps", "--status", "running", "--services", capture=True
        )
        result.update(
            line.strip() for line in output.stdout.splitlines() if line.strip()
        )
    return result


def status(*, wait: bool = False) -> None:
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
    forbidden = sorted(running_services() & FORBIDDEN_SERVICES)
    if forbidden:
        raise QuickstartError(
            "forbidden compute/queue roles are running: " + ", ".join(forbidden)
        )


def down() -> None:
    compose(DISCOVERY, "stop", *DISCOVERY_RUNTIME)
    compose(RESEARCH, "stop", *RESEARCH_RUNTIME)
    info(
        "product containers stopped; infrastructure, other consumers, "
        "volumes and credentials were preserved"
    )


def plan() -> None:
    payload = {
        "infrastructure": {
            "release": infrastructure_dependency.load(ROOT)["version"],
            "capabilities": CAPABILITIES,
        },
        "research_management": RESEARCH_RUNTIME,
        "discovery": DISCOVERY_RUNTIME,
        "forbidden": sorted(FORBIDDEN_SERVICES),
        "models_included": False,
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
    arguments = parser.parse_args()
    if (arguments.upgrade_from and arguments.command != "deps") or (
        arguments.rollback and not arguments.upgrade_from
    ):
        parser.error("migration options require deps --upgrade-from PREVIOUS_LOCK")
    try:
        {
            "deps": lambda: (
                infrastructure_dependency.upgrade(
                    ROOT, arguments.upgrade_from.resolve(), rollback=arguments.rollback
                )
                if arguments.upgrade_from
                else infrastructure_dependency.ensure(ROOT)
            ),
            "init": initialize,
            "build": lambda: (initialize(), build()),
            "up": up,
            "status": status,
            "down": down,
            "plan": plan,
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
