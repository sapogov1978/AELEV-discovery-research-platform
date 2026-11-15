"""Owner database tests use only an explicitly named disposable PostgreSQL."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from alembic import command
from alembic.config import Config
from deep_screening.storage import Repository


def owned_repository(revision: str) -> Iterator[Repository]:
    raw = os.environ.get("AELEV_DSS_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("requires disposable PostgreSQL test_dss")
    admin = create_engine(raw)
    with admin.begin() as connection:
        assert (
            connection.execute(text("SELECT current_database()")).scalar_one()
            == "test_dss"
        )
        schema = "dss_test_" + uuid4().hex
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    url = make_url(raw).update_query_dict({"options": "-csearch_path=" + schema})
    owned = Repository(url.render_as_string(hide_password=False))
    try:
        with owned.engine.begin() as connection:
            config = Config()
            config.set_main_option(
                "script_location", str(Path(__file__).resolve().parents[1] / "alembic")
            )
            config.attributes["connection"] = connection
            command.upgrade(config, revision)
        if revision == "head":
            owned.verify_schema()
        yield owned
    finally:
        owned.engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture
def repository() -> Iterator[Repository]:
    yield from owned_repository("head")


@pytest.fixture
def legacy_repository() -> Iterator[Repository]:
    yield from owned_repository("20261029_0006")
