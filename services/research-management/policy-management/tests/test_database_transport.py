"""Explicit network TLS also applies when qualifying on a local computer."""

from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import URL
from sqlalchemy.dialects.postgresql.psycopg import PGDialect_psycopg
from sqlalchemy.engine.interfaces import Dialect

from policy_management.environment import database_url


@pytest.mark.parametrize("environment", ["local", "production"])
def test_explicit_verify_full_always_includes_the_client_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, environment: str
) -> None:
    values = {
        "ENVIRONMENT": environment,
        "DATABASE_HOST": "policy-db.example",
        "DATABASE_PORT": "25433",
        "DATABASE_NAME": "policy_management",
        "DATABASE_USER": "policy_management",
        "DATABASE_SSLMODE": "verify-full",
    }
    for suffix, filename in (
        ("PASSWORD_FILE", "password"),
        ("CA_FILE", "ca.crt"),
        ("CLIENT_CERT_FILE", "client.crt"),
        ("CLIENT_KEY_FILE", "client.key"),
    ):
        file = tmp_path / filename
        file.write_text("test")
        file.chmod(0o600)
        values["DATABASE_" + suffix] = str(file)
    for name, value in values.items():
        monkeypatch.setenv("AELEV_PMS_" + name, value)
    url = database_url()
    assert (url.host, url.port) == ("policy-db.example", 25433)
    assert url.query["sslmode"] == "verify-full"
    assert url.query["sslkey"] == values["DATABASE_CLIENT_KEY_FILE"]


def file_url(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    query = {
        "host": "node-a.test,node-b.test,node-c.test",
        "port": "15432,25432,35432",
        "sslmode": "verify-full",
        "target_session_attrs": "read-write",
    }
    for parameter, filename in (
        ("sslrootcert", "ca.crt"),
        ("sslcert", "client.crt"),
        ("sslkey", "client.key"),
    ):
        path = tmp_path / filename
        path.write_text("test")
        path.chmod(0o600)
        query[parameter] = str(path)
    url = URL.create(
        "postgresql+psycopg",
        username="policy_management",
        password="p@ss:/?#%",
        database="policy_management",
        query=query,
    )
    path = tmp_path / "url"
    path.write_text(url.render_as_string(hide_password=False))
    path.chmod(0o600)
    monkeypatch.setenv("AELEV_PMS_DATABASE_URL_FILE", str(path))
    monkeypatch.setenv("AELEV_PMS_DATABASE_USER", "policy_management")
    monkeypatch.setenv("AELEV_PMS_DATABASE_NAME", "policy_management")
    return path


def test_file_url_delivers_all_ha_endpoints_to_the_driver(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    file_url(monkeypatch, tmp_path)
    monkeypatch.setenv("AELEV_PMS_DATABASE_HOST", "unused-legacy-host.test")
    _, options = cast(Dialect, PGDialect_psycopg()).create_connect_args(database_url())
    assert options["host"] == "node-a.test,node-b.test,node-c.test"
    assert options["port"] == "15432,25432,35432"
    assert options["target_session_attrs"] == "read-write"
    assert options["sslmode"] == "verify-full"


@pytest.mark.parametrize(
    "parameter,value,error",
    [
        ("target_session_attrs", "any", "WRITER_SELECTION_REQUIRED"),
        ("sslmode", "require", "TLS_REQUIRED"),
    ],
)
def test_file_url_rejects_weaker_ha_transport(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    parameter: str,
    value: str,
    error: str,
) -> None:
    from sqlalchemy import make_url

    file = file_url(monkeypatch, tmp_path)
    url = make_url(file.read_text()).update_query_dict({parameter: value})
    file.write_text(url.render_as_string(hide_password=False))
    with pytest.raises(RuntimeError, match="PMS_DATABASE_" + error):
        database_url()


def test_file_url_rejects_foreign_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from sqlalchemy import make_url

    file = file_url(monkeypatch, tmp_path)
    file.write_text(
        make_url(file.read_text())
        .set(database="foreign_owner")
        .render_as_string(hide_password=False)
    )
    with pytest.raises(RuntimeError, match="PMS_DATABASE_URL_INVALID"):
        database_url()


def test_exposed_file_url_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    file = file_url(monkeypatch, tmp_path)
    file.chmod(0o640)
    with pytest.raises(RuntimeError, match="must not be accessible"):
        database_url()
