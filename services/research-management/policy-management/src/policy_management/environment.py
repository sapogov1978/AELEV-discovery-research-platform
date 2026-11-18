"""Strict service-owned configuration."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import URL, make_url
from sqlalchemy.exc import ArgumentError


def required(name: str) -> str:
    """Read one mandatory PMS setting without accepting foreign aliases."""
    value = os.environ.get(name, "").strip()
    if not name.startswith("AELEV_PMS_"):
        raise RuntimeError("PMS_ENVIRONMENT_PREFIX_INVALID")
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def database_url() -> URL:
    """Build the owned PostgreSQL URL from PMS-prefixed settings."""
    if os.environ.get("AELEV_PMS_DATABASE_URL_FILE", "").strip():
        path = secure_file("AELEV_PMS_DATABASE_URL_FILE", private=True)
        try:
            url = make_url(Path(path).read_text(encoding="utf-8").strip())
        except (ArgumentError, ValueError, OSError, UnicodeError):
            raise RuntimeError("PMS_DATABASE_URL_INVALID") from None
        if (
            url.drivername != "postgresql+psycopg"
            or url.username
            != os.environ.get("AELEV_PMS_DATABASE_USER", "policy_management")
            or url.database
            != os.environ.get("AELEV_PMS_DATABASE_NAME", "policy_management")
            or not (url.host or url.query.get("host"))
        ):
            raise RuntimeError("PMS_DATABASE_URL_INVALID")
        if url.query.get("sslmode") != "verify-full":
            raise RuntimeError("PMS_DATABASE_TLS_REQUIRED")
        if url.query.get("target_session_attrs") != "read-write":
            raise RuntimeError("PMS_DATABASE_WRITER_SELECTION_REQUIRED")
        for parameter in ("sslrootcert", "sslcert", "sslkey"):
            filename = url.query.get(parameter)
            if not isinstance(filename, str) or not Path(filename).is_file():
                raise RuntimeError("PMS_DATABASE_TLS_FILE_INVALID")
            if (
                parameter == "sslkey"
                and stat.S_IMODE(Path(filename).stat().st_mode) & 0o077
            ):
                raise RuntimeError("PMS_DATABASE_TLS_KEY_EXPOSED")
        return url
    password_path = Path(required("AELEV_PMS_DATABASE_PASSWORD_FILE"))
    password = password_path.read_text(encoding="utf-8").strip()
    if not password:
        raise RuntimeError("PMS_DATABASE_PASSWORD_EMPTY")
    query = {"sslmode": required("AELEV_PMS_DATABASE_SSLMODE")}
    if (
        required("AELEV_PMS_ENVIRONMENT") != "local"
        or query["sslmode"] == "verify-full"
    ):
        query.update(
            target_session_attrs="read-write",
            sslrootcert=secure_file("AELEV_PMS_DATABASE_CA_FILE"),
            sslcert=secure_file("AELEV_PMS_DATABASE_CLIENT_CERT_FILE"),
            sslkey=secure_file("AELEV_PMS_DATABASE_CLIENT_KEY_FILE", private=True),
        )
    return URL.create(
        "postgresql+psycopg",
        username=required("AELEV_PMS_DATABASE_USER"),
        password=password,
        host=required("AELEV_PMS_DATABASE_HOST"),
        port=int(required("AELEV_PMS_DATABASE_PORT")),
        database=required("AELEV_PMS_DATABASE_NAME"),
        query=query,
    )


def secure_file(name: str, *, private: bool = False) -> str:
    """Resolve one mounted credential and reject absent or exposed key material."""
    path = Path(required(name))
    if not path.is_file():
        raise RuntimeError(f"{name} is not a readable file")
    if private and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise RuntimeError(f"{name} must not be accessible by group or other")
    return str(path)


def ensure_kafka_transport() -> None:
    """Reject plaintext Kafka transport outside local mode."""
    environment = required("AELEV_PMS_ENVIRONMENT")
    protocol = required("AELEV_PMS_KAFKA_SECURITY_PROTOCOL").upper()
    if environment != "local" and protocol != "SSL":
        raise RuntimeError("PMS_KAFKA_TLS_REQUIRED")


def ensure_database_transport() -> None:
    """Reject plaintext PostgreSQL transport outside local mode."""
    environment = required("AELEV_PMS_ENVIRONMENT")
    sslmode = required("AELEV_PMS_DATABASE_SSLMODE")
    if environment != "local" and sslmode != "verify-full":
        raise RuntimeError("PMS_DATABASE_TLS_REQUIRED")


def ensure_oidc_transport() -> None:
    """Require authenticated HTTPS discovery endpoints outside local mode."""
    if required("AELEV_PMS_ENVIRONMENT") == "local":
        return
    for name in ("AELEV_PMS_OIDC_ISSUER", "AELEV_PMS_OIDC_JWKS_URL"):
        value = required(name)
        parsed = urlsplit(value)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username:
            raise RuntimeError("PMS_OIDC_HTTPS_REQUIRED")
