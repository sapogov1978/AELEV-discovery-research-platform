"""One owner-only verified PostgreSQL connection, without local-server fallback."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit


def validate_database_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        options = parse_qs(parsed.query, keep_blank_values=True)
        owned = (
            parsed.scheme == "postgresql+psycopg"
            and unquote(parsed.username or "") == "deep_screening"
            and parsed.path == "/deep_screening"
            and not parsed.fragment
            and "\n" not in value
            and "\r" not in value
        )
    except ValueError:
        raise ValueError("DSS_DATABASE_URL_INVALID") from None
    if not owned:
        raise ValueError("DSS_DATABASE_URL_INVALID")
    if options.get("sslmode") != ["verify-full"]:
        raise ValueError("DSS_DATABASE_VERIFY_FULL_REQUIRED")
    if options.get("target_session_attrs") != ["read-write"]:
        raise ValueError("DSS_DATABASE_WRITER_SELECTION_REQUIRED")
    for key, filename in (
        ("sslrootcert", "ca.crt"),
        ("sslcert", "client.crt"),
        ("sslkey", "client.key"),
    ):
        if options.get(key) != ["/run/secrets/database/" + filename]:
            raise ValueError("DSS_DATABASE_OWNER_TLS_FILES_REQUIRED")
    return value


def database_url() -> str:
    filename = os.environ.get("AELEV_DSS_DATABASE_URL_FILE", "")
    if filename:
        try:
            value = Path(filename).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            raise ValueError("DSS_DATABASE_CREDENTIALS_UNAVAILABLE") from None
    else:
        value = os.environ.get("AELEV_DSS_DATABASE_URL", "").strip()
    return validate_database_url(value)
