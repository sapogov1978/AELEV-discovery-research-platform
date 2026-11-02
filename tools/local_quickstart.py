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


ROOT = Path(__file__).resolve().parents[1]
INFRASTRUCTURE = ROOT / "services/infrastructure"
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

INFRASTRUCTURE_RUNTIME = (
    "etcd-1",
    "etcd-2",
    "etcd-3",
    "postgresql-fencer",
    "postgresql-1",
    "postgresql-2",
    "postgresql-3",
    "kafka",
    "minio-site-a-1",
    "minio-site-a-2",
    "minio-site-a-3",
    "minio-site-a-4",
    "minio-site-b-1",
    "minio-site-b-2",
    "minio-site-b-3",
    "minio-site-b-4",
    "keycloak-database",
    "keycloak",
    "platform-ui-api",
    "platform-ui",
)

RESEARCH_RUNTIME = (
    "policy-management-database",
    "policy-management-api",
    "policy-management-ui",
    "policy-management-status-publisher",
    "discovery-scope-database",
    "discovery-scope-api",
    "discovery-scope-ui",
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
    "deep-screening-database",
    "deep-screening-api",
    "deep-screening-ui",
    "deep-screening-status-publisher",
)

INFRASTRUCTURE_CORE = tuple(
    service for service in INFRASTRUCTURE_RUNTIME if service not in {"platform-ui-api", "platform-ui"}
)

BUILD_SERVICES = {
    INFRASTRUCTURE: (
        "postgresql-1",
        "kafka",
        "keycloak",
        "platform-ui-api",
        "platform-ui",
        "platform-ui-configuration-init",
    ),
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
    ),
    DISCOVERY: (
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
        ["docker", "compose", "--profile", "ui", "--profile", "provision", "--profile", "provisioning", *arguments],
        cwd=directory,
        environment=environment,
        capture=capture,
    )


def require_tools() -> None:
    if sys.version_info < (3, 11):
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


def openssl(*arguments: str) -> None:
    run(["openssl", *arguments], capture=True)


def initialize_keycloak() -> None:
    initialize_env(
        KEYCLOAK / ".env",
        {
            "AELEV_INFRASTRUCTURE_KEYCLOAK_BIND": "127.0.0.1",
            "AELEV_INFRASTRUCTURE_KEYCLOAK_HTTPS_PORT": "18443",
            "AELEV_INFRASTRUCTURE_KEYCLOAK_PUBLIC_URL": "https://127.0.0.1:18443",
            "AELEV_INFRASTRUCTURE_KEYCLOAK_ADMIN_ENDPOINT": "https://127.0.0.1:18443",
            "AELEV_INFRASTRUCTURE_KEYCLOAK_UI_URL": "https://host.docker.internal:18082",
            "AELEV_INFRASTRUCTURE_KEYCLOAK_SECRET_GID": str(os.getgid()),
            "AELEV_INFRASTRUCTURE_KEYCLOAK_UI_SECRET_GID": str(os.getgid()),
            "AELEV_INFRASTRUCTURE_KEYCLOAK_UI_PROVISION_UID": str(os.getuid()),
        },
    )
    secrets_root = KEYCLOAK / "secrets"
    write_private(secrets_root / "admin-password", secrets.token_urlsafe(32) + "\n")
    write_private(secrets_root / "database-password", secrets.token_urlsafe(32) + "\n")
    tls = secrets_root / "https"
    required = (tls / "ca.crt", tls / "tls.crt", tls / "tls.key")
    if all(item.is_file() for item in required):
        return
    if any(item.exists() for item in required):
        raise QuickstartError("partial Keycloak TLS identity exists; refusing to overwrite it")
    tls.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="drp-keycloak-pki-") as temporary:
        scratch = Path(temporary)
        openssl(
            "req", "-x509", "-newkey", "rsa:3072", "-nodes", "-days", "365",
            "-subj", "/CN=DRP local identity CA",
            "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign",
            "-keyout", str(scratch / "ca.key"), "-out", str(tls / "ca.crt"),
        )
        openssl(
            "req", "-new", "-newkey", "rsa:3072", "-nodes",
            "-subj", "/CN=keycloak", "-keyout", str(tls / "tls.key"),
            "-out", str(scratch / "server.csr"),
        )
        (scratch / "extensions").write_text(
            "basicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=serverAuth\n"
            "subjectAltName=DNS:keycloak,DNS:localhost,DNS:host.docker.internal,IP:127.0.0.1\n"
        )
        openssl(
            "x509", "-req", "-days", "365", "-sha256",
            "-in", str(scratch / "server.csr"), "-CA", str(tls / "ca.crt"),
            "-CAkey", str(scratch / "ca.key"), "-CAcreateserial",
            "-extfile", str(scratch / "extensions"), "-out", str(tls / "tls.crt"),
        )
    (tls / "tls.key").chmod(0o600)
    (tls / "tls.crt").chmod(0o644)
    (tls / "ca.crt").chmod(0o644)


def initialize_platform() -> None:
    initialize_env(
        PLATFORM / ".env",
        {"AELEV_INFRASTRUCTURE_PLATFORM_UI_SECRET_GID": str(os.getgid())},
    )
    secrets_root = PLATFORM / "secrets"
    if not (secrets_root / "nginx/server.crt").exists():
        run(
            [
                sys.executable,
                "prepare.py",
                "development-pki",
                "--identity-ca",
                str(KEYCLOAK / "secrets/https/ca.crt"),
                "--admin-password-file",
                str(KEYCLOAK / "secrets/admin-password"),
            ],
            cwd=PLATFORM,
        )
    status_admin = secrets_root / "status-admin"
    write_private(status_admin / "admin-user", "admin\n", 0o640)
    write_private(
        status_admin / "admin-password",
        (KEYCLOAK / "secrets/admin-password").read_bytes(),
        0o640,
    )
    run([sys.executable, "prepare.py", "render"], cwd=PLATFORM)


def initialize_minio() -> None:
    if not (MINIO / ".env").exists():
        run(["sh", "generate-local-configuration.sh"], cwd=MINIO)


def initialize_postgresql() -> None:
    initialize_env(POSTGRESQL / ".env")
    issuer = POSTGRESQL / "secrets/issuer/postgresql.crt"
    if not issuer.exists() and (POSTGRESQL / "secrets/node-1/server.crt").exists():
        info("preserving the existing PostgreSQL installation without restoring its offline issuer")
        return
    if not issuer.exists():
        run([sys.executable, "prepare-tls.py"], cwd=POSTGRESQL)


def prepare_status_identity(owner: Path) -> None:
    status = owner / "secrets/status"
    admin = owner / "secrets/status-admin"
    certificate = status / "publisher.crt"
    key = status / "publisher.key"
    if certificate.exists() != key.exists():
        raise QuickstartError(f"partial status publisher identity exists: {owner}")
    if certificate.exists():
        write_private(status / "shell-ca.crt", (PLATFORM / "secrets/nginx/ca.crt").read_bytes(), 0o640)
        write_private(status / "identity-ca.crt", (KEYCLOAK / "secrets/https/ca.crt").read_bytes(), 0o640)
        write_private(admin / "admin-user", "admin\n", 0o640)
        write_private(admin / "admin-password", (KEYCLOAK / "secrets/admin-password").read_bytes(), 0o640)
        return
    run(
        [
            sys.executable,
            str(PLATFORM / "client/src/aelev_platform_ui_client/prepare.py"),
            "--root", str(status),
            "--ca-cert", str(PLATFORM / "secrets/issuer/publisher.crt"),
            "--ca-key", str(PLATFORM / "secrets/issuer/publisher.key"),
            "--trust", f"shell-ca.crt={PLATFORM / 'secrets/nginx/ca.crt'}",
            "--trust", f"identity-ca.crt={KEYCLOAK / 'secrets/https/ca.crt'}",
            "--admin-root", str(admin),
            "--admin-user", "admin",
            "--admin-password-file", str(KEYCLOAK / "secrets/admin-password"),
        ]
    )


def issue_database_identity(owner: str) -> None:
    directory = DISCOVERY / owner.replace("_", "-") / "secrets/database"
    required = (directory / "url", directory / "ca.crt", directory / "client.crt", directory / "client.key")
    if all(path.is_file() for path in required):
        return
    if any(path.exists() for path in required):
        raise QuickstartError(f"partial database identity exists for {owner}")
    issuer = POSTGRESQL / "secrets/issuer/postgresql.crt"
    issuer_key = POSTGRESQL / "secrets/issuer/postgresql.key"
    if not issuer.is_file() or not issuer_key.is_file():
        info(f"preserving the deployed external database identity for {owner}")
        return
    directory.mkdir(parents=True, exist_ok=True)
    password = secrets.token_urlsafe(32)
    with tempfile.TemporaryDirectory(prefix=f"drp-{owner}-db-") as temporary:
        scratch = Path(temporary)
        openssl(
            "req", "-new", "-newkey", "rsa:3072", "-nodes",
            "-subj", f"/CN={owner}", "-keyout", str(directory / "client.key"),
            "-out", str(scratch / "client.csr"),
        )
        (scratch / "extensions").write_text(
            "basicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=clientAuth\n"
        )
        openssl(
            "x509", "-req", "-days", "90", "-sha256",
            "-in", str(scratch / "client.csr"),
            "-CA", str(issuer),
            "-CAkey", str(issuer_key),
            "-set_serial", str(secrets.randbits(128)),
            "-extfile", str(scratch / "extensions"),
            "-out", str(directory / "client.crt"),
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
    for owner in (DISCOVERY / "zone-ingestion", DISCOVERY / "base-screening", DISCOVERY / "advance-screening"):
        target = owner / "secrets/identity/ca.crt"
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(identity_ca, target)
    policy = RESEARCH / "policy-management"
    if not (policy / "secrets/oidc-ca").exists():
        shutil.copyfile(identity_ca, policy / "secrets/oidc-ca")
    write_private(policy / "secrets/database-password", secrets.token_urlsafe(32) + "\n")
    policy_ui = policy / "secrets/ui"
    if not (policy_ui / "server.crt").exists():
        policy_ui.mkdir(parents=True, exist_ok=True)
        openssl(
            "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "365",
            "-subj", "/CN=policy-management-ui",
            "-addext", "subjectAltName=DNS:policy-management-ui,DNS:localhost,IP:127.0.0.1",
            "-keyout", str(policy_ui / "server.key"),
            "-out", str(policy_ui / "server.crt"),
        )
        shutil.copyfile(identity_ca, policy_ui / "oidc-ca.crt")
        (policy_ui / "server.key").chmod(0o600)
    write_private(RESEARCH / "discovery-scope/secrets/database/password", secrets.token_urlsafe(32) + "\n")
    write_private(DISCOVERY / "deep-screening/secrets/database/password", secrets.token_urlsafe(32) + "\n")
    for owner in ("zone_ingestion", "base_screening", "advance_screening"):
        issue_database_identity(owner)
    object_storage = DISCOVERY / "zone-ingestion/secrets/object-storage"
    write_private(object_storage / "access-key", "drp-zone-" + secrets.token_hex(8) + "\n")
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
    )
    for directory in empty_directories:
        directory.mkdir(parents=True, exist_ok=True)


def initialize() -> None:
    require_tools()
    if ROOT.joinpath(".git").exists() is False:
        raise QuickstartError("run the quickstart from a Git checkout")
    initialize_env(INFRASTRUCTURE / ".env")
    initialize_env(RESEARCH / ".env")
    initialize_env(DISCOVERY / ".env")
    owner_environments = {
        INFRASTRUCTURE / "kafka",
        INFRASTRUCTURE / "public-egress-gateway",
    }
    for directory in owner_environments:
        initialize_env(directory / ".env")
    initialize_env(
        RESEARCH / "policy-management/.env",
        {
            "AELEV_PMS_PRESENTATION_UI_PROVISION_UID": str(os.getuid()),
            "AELEV_PMS_PRESENTATION_UI_SECRET_GID": str(os.getgid()),
            "AELEV_PMS_UI_SECRET_GID": str(os.getgid()),
        },
    )
    initialize_env(
        RESEARCH / "discovery-scope/.env",
        {
            "AELEV_DSC_PRESENTATION_UI_PROVISION_UID": str(os.getuid()),
            "AELEV_DSC_SECRET_GID": str(os.getgid()),
        },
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
    initialize_env(
        DISCOVERY / "deep-screening/.env",
        {
            "AELEV_DSS_PRESENTATION_UI_PROVISION_UID": str(os.getuid()),
            "AELEV_DSS_SECRET_GID": str(os.getgid()),
            "AELEV_DSS_MODEL_ENDPOINT": "",
            "AELEV_DSS_MODEL_RELEASE_DIGEST": "",
        },
    )
    initialize_keycloak()
    initialize_minio()
    initialize_postgresql()
    initialize_platform()
    for example in sorted((ROOT / "services").glob("**/.env.example")):
        initialize_env(example.with_name(".env"))
    initialize_functional_secrets()
    for directory in (INFRASTRUCTURE, RESEARCH, DISCOVERY):
        compose(directory, "config", "--quiet")
    info("local configuration prepared without printing credentials")


def build() -> None:
    for directory, services in BUILD_SERVICES.items():
        info(f"building {directory.relative_to(ROOT)}")
        compose(directory, "build", *services)


def configured_services(directory: Path) -> set[str]:
    result = compose(directory, "config", "--services", capture=True)
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}


def stop_forbidden_roles() -> None:
    for directory in (INFRASTRUCTURE, DISCOVERY):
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
    password_file = DISCOVERY / name.replace("_", "-") / "secrets/database/.quickstart-password"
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
        "run", "--rm",
        "-e", "AELEV_INFRASTRUCTURE_POSTGRESQL_PROVISION_DATABASE",
        "-e", "AELEV_INFRASTRUCTURE_POSTGRESQL_PROVISION_ROLE",
        "-e", "AELEV_INFRASTRUCTURE_POSTGRESQL_PROVISION_PASSWORD",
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
    compose(INFRASTRUCTURE, "up", "-d", "--no-build", *INFRASTRUCTURE_CORE)
    wait_url("https://127.0.0.1:18443/realms/master", cafile=KEYCLOAK / "secrets/https/ca.crt", timeout=300)
    for name in ("zone_ingestion", "base_screening", "advance_screening"):
        provision_database(name)
    if (MINIO / "secrets/sites-ca.crt").is_file():
        access = (DISCOVERY / "zone-ingestion/secrets/object-storage/access-key").read_text().strip()
        secret = (DISCOVERY / "zone-ingestion/secrets/object-storage/secret-key").read_text().strip()
        compose(
            INFRASTRUCTURE,
            "run", "--rm", "--no-deps",
            "-e", "AELEV_INFRASTRUCTURE_MINIO_PROVISION_BUCKET",
            "-e", "AELEV_INFRASTRUCTURE_MINIO_PROVISION_ACCESS_KEY",
            "-e", "AELEV_INFRASTRUCTURE_MINIO_PROVISION_SECRET_KEY",
            "bucket-provisioner",
            environment={
                "AELEV_INFRASTRUCTURE_MINIO_PROVISION_BUCKET": "zone-ingestion-revisions",
                "AELEV_INFRASTRUCTURE_MINIO_PROVISION_ACCESS_KEY": access,
                "AELEV_INFRASTRUCTURE_MINIO_PROVISION_SECRET_KEY": secret,
            },
        )
    else:
        info("preserving the existing object-storage bucket without restoring its offline CA bundle")
    if (PLATFORM / "secrets/status/client-secret").is_file():
        info("preserving the existing Platform UI realm and local network ownership")
    else:
        run_task(INFRASTRUCTURE, "platform-ui-configuration-init")
        compose(INFRASTRUCTURE, "up", "-d", "--no-build", "--no-deps", "platform-ui-api", "platform-ui")
    wait_url("https://127.0.0.1:18082/healthz", cafile=PLATFORM / "secrets/nginx/ca.crt")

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
        "discovery-scope-status-provision",
    ):
        run_task(RESEARCH, task)
    compose(RESEARCH, "up", "-d", "--no-build", "--no-deps", *RESEARCH_RUNTIME)

    discovery_tasks = [
        "zone-ingestion-database-identity-preparer",
        "zone-ingestion-topic-provisioner",
        "zone-ingestion-migrator",
        "base-screening-topic-provisioner",
        "base-screening-migrator",
        "deep-screening-topic-provisioner",
        "deep-screening-migrator",
        "zone-ingestion-oidc-provision",
        "base-screening-oidc-provision",
        "zone-ingestion-status-provision",
        "base-screening-status-provision",
        "deep-screening-status-provision",
    ]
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
    info("password file: services/infrastructure/platform-ui/secrets/provision/operator-password")
    info("LLM models and Translator compute/queue roles were not started")


def running_services() -> set[str]:
    result = run(
        ["docker", "ps", "--format", "{{.Label \"com.docker.compose.service\"}}"],
        capture=True,
    )
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}


def status(*, wait: bool = False) -> None:
    urls = (
        ("Platform UI", "https://127.0.0.1:18082/healthz", PLATFORM / "secrets/nginx/ca.crt"),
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
        raise QuickstartError("forbidden compute/queue roles are running: " + ", ".join(forbidden))


def down() -> None:
    compose(DISCOVERY, "stop", *DISCOVERY_RUNTIME)
    compose(RESEARCH, "stop", *RESEARCH_RUNTIME)
    compose(INFRASTRUCTURE, "stop", *INFRASTRUCTURE_RUNTIME)
    info("quickstart containers stopped; volumes and generated credentials were preserved")


def plan() -> None:
    payload = {
        "infrastructure": INFRASTRUCTURE_RUNTIME,
        "research_management": RESEARCH_RUNTIME,
        "discovery": DISCOVERY_RUNTIME,
        "forbidden": sorted(FORBIDDEN_SERVICES),
        "models_included": False,
    }
    print(json.dumps(payload, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "build", "up", "status", "down", "plan"), nargs="?", default="up")
    arguments = parser.parse_args()
    try:
        {
            "init": initialize,
            "build": lambda: (initialize(), build()),
            "up": up,
            "status": status,
            "down": down,
            "plan": plan,
        }[arguments.command]()
    except (QuickstartError, subprocess.CalledProcessError, OSError) as error:
        print(f"[drp] ERROR: {error}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
