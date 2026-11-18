"""Exercise the actual Alembic URL handoff without opening a SQL connection."""

import runpy
from pathlib import Path

import pytest
import sqlalchemy
from sqlalchemy import make_url

from alembic.config import Config
from alembic.runtime.environment import EnvironmentContext
from alembic.script import ScriptDirectory

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "password",
    (
        "plain",
        "p%40ss%25%2F%3A%20word",
        "p%25%28missing%29s",
    ),
)
def test_alembic_preserves_url_encoding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, password: str
) -> None:
    # Both encoded credentials and encoded TLS paths must reach libpq unchanged.
    value = (
        "postgresql+psycopg://policy_management:"
        + password
        + "@/policy_management"
        + "?host=db-a,db-b&port=15432,25432&sslmode=verify-full"
        + "&target_session_attrs=read-write&sslrootcert=/certs/a%20b/ca.crt"
    )
    monkeypatch.setattr(
        "policy_management.environment.database_url",
        lambda: make_url(value),
    )

    class ReachedDriver(Exception):
        pass

    def before_connection(configuration: dict[str, str], **_: object) -> None:
        actual = configuration["sqlalchemy.url"]
        assert make_url(actual) == make_url(value)
        assert make_url(actual).password == make_url(value).password
        raise ReachedDriver

    monkeypatch.setattr(sqlalchemy, "engine_from_config", before_connection)
    configuration = Config()
    with (
        EnvironmentContext(configuration, ScriptDirectory(str(ROOT / "alembic"))),
        pytest.raises(ReachedDriver),
    ):
        runpy.run_path(str(ROOT / "alembic/env.py"))
