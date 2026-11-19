"""Network database settings fail closed before creating a connection pool."""

import os
from pathlib import Path
from typing import Protocol, cast

import pytest
from sqlalchemy import URL, make_url
from sqlalchemy.dialects.postgresql.psycopg import PGDialect_psycopg

from discovery_scope.storage import database_url


class ConnectionArguments(Protocol):
    def create_connect_args(
        self, url: URL
    ) -> tuple[list[object], dict[str, object]]: ...


@pytest.fixture(autouse=True)
def isolated_database_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in tuple(os.environ):
        if name.startswith("AELEV_DSC_DATABASE_") or name == "AELEV_DSC_ENVIRONMENT":
            monkeypatch.delenv(name)


def configure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, local: bool = False
) -> dict[str, str]:
    values = {
        "ENVIRONMENT": "local" if local else "production",
        "DATABASE_HOST": "scope-db.example",
        "DATABASE_PORT": "25432",
        "DATABASE_USER": "discovery_scope",
        "DATABASE_SSLMODE": "verify-full",
    }
    for name, filename in (
        ("DATABASE_PASSWORD_FILE", "password"),
        ("DATABASE_CA_FILE", "ca.crt"),
        ("DATABASE_CLIENT_CERT_FILE", "client.crt"),
        ("DATABASE_CLIENT_KEY_FILE", "client.key"),
    ):
        file = tmp_path / filename
        file.write_text("p@ss:/?#%" if filename == "password" else "test")
        file.chmod(0o600)
        values[name] = str(file)
    for name, value in values.items():
        monkeypatch.setenv("AELEV_DSC_" + name, value)
    return values


@pytest.mark.parametrize("local", [False, True])
def test_network_url_preserves_password_and_explicit_tls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, local: bool
) -> None:
    values = configure(monkeypatch, tmp_path, local=local)
    url = make_url(database_url())
    assert (url.host, url.port, url.password) == (
        "scope-db.example",
        25432,
        "p@ss:/?#%",
    )
    assert url.query == {
        "sslmode": "verify-full",
        "target_session_attrs": "read-write",
        "sslrootcert": values["DATABASE_CA_FILE"],
        "sslcert": values["DATABASE_CLIENT_CERT_FILE"],
        "sslkey": values["DATABASE_CLIENT_KEY_FILE"],
    }


@pytest.mark.parametrize("mode", ["disable", "allow", "prefer", "require", "verify-ca"])
def test_nonlocal_rejects_weaker_verification(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str
) -> None:
    configure(monkeypatch, tmp_path)
    monkeypatch.setenv("AELEV_DSC_DATABASE_SSLMODE", mode)
    with pytest.raises(ValueError, match="DSC_DATABASE_TLS_REQUIRED"):
        database_url()


@pytest.mark.parametrize("suffix", ["CA_FILE", "CLIENT_CERT_FILE", "CLIENT_KEY_FILE"])
def test_missing_tls_file_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, suffix: str
) -> None:
    configure(monkeypatch, tmp_path)
    monkeypatch.delenv("AELEV_DSC_DATABASE_" + suffix)
    with pytest.raises(ValueError, match="DSC_DATABASE_TLS_FILE_INVALID"):
        database_url()


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644])
def test_exposed_client_key_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: int
) -> None:
    values = configure(monkeypatch, tmp_path)
    Path(values["DATABASE_CLIENT_KEY_FILE"]).chmod(mode)
    with pytest.raises(ValueError, match="DSC_DATABASE_TLS_KEY_EXPOSED"):
        database_url()


@pytest.mark.parametrize("port", ["zero", "0", "65536", "-1"])
def test_invalid_port_is_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, port: str
) -> None:
    configure(monkeypatch, tmp_path)
    monkeypatch.setenv("AELEV_DSC_DATABASE_PORT", port)
    with pytest.raises(ValueError, match="DSC_DATABASE_PORT_INVALID"):
        database_url()


def test_direct_url_cannot_bypass_nonlocal_tls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AELEV_DSC_ENVIRONMENT", "production")
    monkeypatch.setenv(
        "AELEV_DSC_DATABASE_URL", "postgresql+psycopg://owner:secret@db/scope"
    )
    with pytest.raises(ValueError, match="DSC_DATABASE_TLS_REQUIRED"):
        database_url()


def test_valid_direct_tls_url_is_preserved(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    configure(monkeypatch, tmp_path)
    expected = database_url()
    monkeypatch.setenv("AELEV_DSC_DATABASE_URL", expected)
    assert database_url() == expected


def test_legacy_local_url_and_default_port_remain_supported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    password = tmp_path / "password"
    password.write_text("test")
    monkeypatch.setenv("AELEV_DSC_DATABASE_PASSWORD_FILE", str(password))
    url = make_url(database_url())
    assert (url.host, url.port, url.username) == (
        "discovery-scope-database",
        5432,
        "discovery_scope",
    )
    assert url.query == {"sslmode": "prefer"}
    direct = "postgresql+psycopg://owner:secret@localhost:15432/scope"
    monkeypatch.setenv("AELEV_DSC_DATABASE_URL", direct)
    assert database_url() == direct


def file_url(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    configure(monkeypatch, tmp_path)
    original = make_url(database_url())
    url = URL.create(
        original.drivername,
        username=original.username,
        password=original.password,
        database=original.database,
        query={
            **original.query,
            "host": "node-a.test,node-b.test,node-c.test",
            "port": "15432,25432,35432",
        },
    )
    file = tmp_path / "url"
    file.write_text(url.render_as_string(hide_password=False))
    file.chmod(0o600)
    monkeypatch.setenv("AELEV_DSC_DATABASE_URL_FILE", str(file))
    return file


def test_file_url_delivers_all_ha_endpoints_to_the_driver(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    file_url(monkeypatch, tmp_path)
    monkeypatch.setenv("AELEV_DSC_DATABASE_HOST", "unused-legacy-host.test")
    url = make_url(database_url())
    dialect = cast(ConnectionArguments, PGDialect_psycopg())
    _, options = dialect.create_connect_args(url)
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
    file = file_url(monkeypatch, tmp_path)
    url = make_url(file.read_text()).update_query_dict({parameter: value})
    file.write_text(url.render_as_string(hide_password=False))
    with pytest.raises(ValueError, match="DSC_DATABASE_" + error):
        database_url()


def test_file_url_rejects_foreign_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    file = file_url(monkeypatch, tmp_path)
    file.write_text(
        make_url(file.read_text())
        .set(database="foreign_owner")
        .render_as_string(hide_password=False)
    )
    with pytest.raises(ValueError, match="DSC_DATABASE_URL_INVALID"):
        database_url()


def test_file_url_missing_or_exposed_cannot_fall_back_to_legacy_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    file = file_url(monkeypatch, tmp_path)
    file.chmod(0o640)
    with pytest.raises(ValueError, match="DSC_DATABASE_CREDENTIALS_INVALID"):
        database_url()
    file.unlink()
    with pytest.raises(ValueError, match="DSC_DATABASE_CREDENTIALS_INVALID"):
        database_url()
