"""Each transactional test receives its own schema in a disposable database."""

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from aelev_contracts import validation as contract_validation
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from advance_screening.contract_artifact import verify_contract_artifact
from advance_screening.repository import Repository
from alembic import command
from alembic.config import Config


@pytest.fixture(autouse=True, scope="session")
def service_contract_artifact() -> Iterator[None]:
    """Host and Docker tests validate the same verified service-owned artifact."""
    verify_contract_artifact()
    contract_validation._validator.cache_clear()  # pyright: ignore[reportPrivateUsage]
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(
                contract_validation,
                "CONTRACT_ROOT",
                Path(__file__).resolve().parents[1] / "contracts",
            )
            yield
    finally:
        contract_validation._validator.cache_clear()  # pyright: ignore[reportPrivateUsage]


@pytest.fixture
def repository() -> Iterator[Repository]:
    url = os.environ.get("AELEV_ASC_TEST_DATABASE_URL")
    if not url:
        pytest.skip("requires disposable PostgreSQL")
    admin = create_engine(url)
    schema = "asc_test_" + uuid.uuid4().hex
    with admin.begin() as connection:
        assert (
            connection.execute(text("SELECT current_database()")).scalar_one()
            == "test_ass"
        )
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    local_url = make_url(url).update_query_dict({"options": "-csearch_path=" + schema})
    owned = Repository(local_url.render_as_string(hide_password=False), mode="SERVICE")
    try:
        with owned.engine.begin() as connection:
            cfg = Config()
            cfg.set_main_option(
                "script_location", str(Path(__file__).resolve().parents[1] / "alembic")
            )
            cfg.attributes["connection"] = connection
            command.upgrade(cfg, "head")
        yield owned
    finally:
        owned.close()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()
