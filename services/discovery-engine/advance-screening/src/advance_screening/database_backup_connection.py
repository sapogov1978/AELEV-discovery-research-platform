"""One owner-only libpq connection policy for host and container backups."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

CLIENT = (
    "postgres:17.6-bookworm@sha256:"
    "f3bd19c606e442c3d7bdfa8002e03fe260a1023351e0ea4598032022b68dd6e3"
)


def connection(secrets: Path) -> tuple[dict[str, str], str]:
    """Require the existing owner's write endpoint and its exact mTLS files."""
    url = urlsplit((secrets / "url").read_text().strip())
    query = parse_qs(url.query)
    if (
        url.scheme != "postgresql+psycopg"
        or url.path != "/advance_screening"
        or unquote(url.username or "") != "advance_screening"
        or query.get("sslmode") != ["verify-full"]
        or query.get("target_session_attrs") != ["read-write"]
    ):
        raise ValueError("ASC_BACKUP_OWN_VERIFIED_DATABASE_REQUIRED")
    allowed = {
        "host",
        "sslmode",
        "sslcert",
        "sslkey",
        "sslrootcert",
        "target_session_attrs",
        "connect_timeout",
    }
    if set(query) - allowed:
        raise ValueError("ASC_BACKUP_UNSUPPORTED_CONNECTION_OPTIONS")
    addresses = query.get("host", [url.netloc.rsplit("@", 1)[-1]])
    hosts: list[str] = []
    ports: list[str] = []
    for address in addresses:
        parsed = urlsplit("//" + address)
        if not parsed.hostname or parsed.username or parsed.path:
            raise ValueError("ASC_BACKUP_HOST_INVALID")
        hosts.append(parsed.hostname)
        ports.append(str(parsed.port or 5432))
    environment = {
        "PGHOST": ",".join(hosts),
        "PGPORT": ",".join(ports),
        "PGUSER": "advance_screening",
        "PGDATABASE": "advance_screening",
        "PGSSLMODE": "verify-full",
        "PGTARGETSESSIONATTRS": "read-write",
        "PGCONNECT_TIMEOUT": query.get("connect_timeout", ["10"])[0],
        "PGAPPNAME": "advance-screening-backup",
        "PGPASSFILE": "/run/backup-password/pgpass",
    }
    for key, variable in (
        ("sslrootcert", "PGSSLROOTCERT"),
        ("sslcert", "PGSSLCERT"),
        ("sslkey", "PGSSLKEY"),
    ):
        values = query.get(key, [])
        if len(values) != 1 or Path(values[0]).parent != Path("/run/secrets/database"):
            raise ValueError("ASC_BACKUP_OWN_TLS_FILES_REQUIRED")
        if not (secrets / Path(values[0]).name).is_file():
            raise ValueError("ASC_BACKUP_OWN_TLS_FILES_REQUIRED")
        environment[variable] = values[0]
    password = (
        unquote(url.password)
        if url.password is not None
        else (secrets / "password").read_text().strip()
    )
    if not password or any(character in password for character in "\r\n"):
        raise ValueError("ASC_BACKUP_PASSWORD_FILE_INVALID")

    def escape(value: str) -> str:
        return value.replace("\\", "\\\\").replace(":", "\\:")

    pgpass = "".join(
        ":".join(
            map(
                escape, (host, port, "advance_screening", "advance_screening", password)
            )
        )
        + "\n"
        for host, port in zip(hosts, ports, strict=True)
    )
    return environment, pgpass
