"""Release/schema admission shared by the migrator and deployment checks."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, create_engine, inspect, text

from base_screening.environment import require_setting
from base_screening.schema import SCHEMA_HEAD

ROOT = Path(__file__).resolve().parents[2]
MIGRATION_LOCK = 714260180076


def configuration() -> Config:
    config = Config()
    config.set_main_option("script_location", str(ROOT / "alembic"))
    return config


def describe() -> dict[str, str]:
    """Reject an internally inconsistent image before touching PostgreSQL."""
    head = ScriptDirectory.from_config(configuration()).get_current_head()
    if head != SCHEMA_HEAD:
        raise RuntimeError("RELEASE_SCHEMA_HEAD_MISMATCH")
    digest = hashlib.sha256()
    digest.update(Path(__file__).with_name("migration_history.py").read_bytes() + b"\0")
    for path in sorted((ROOT / "alembic").rglob("*")):
        if path.suffix not in {".py", ".sql"}:
            continue
        digest.update(path.relative_to(ROOT).as_posix().encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return {"head": SCHEMA_HEAD, "migrations_sha256": digest.hexdigest()}


def database_revision(connection: Connection) -> str | None:
    if not inspect(connection).has_table("alembic_version"):
        if inspect(connection).get_table_names():
            raise RuntimeError("DATABASE_UNVERSIONED_NONEMPTY")
        return None
    revisions = tuple(
        connection.execute(text("SELECT version_num FROM alembic_version")).scalars()
    )
    if len(revisions) != 1:
        raise RuntimeError("DATABASE_REVISION_NOT_UNIQUE")
    revision = str(revisions[0])
    script = ScriptDirectory.from_config(configuration())
    if revision not in {item.revision for item in script.walk_revisions()}:
        raise RuntimeError("DATABASE_REVISION_NOT_IN_RELEASE")
    return revision


def inspect_database(*, exact: bool) -> dict[str, str | None]:
    release = describe()
    engine = create_engine(require_setting("AELEV_BSS_DATABASE_URL"))
    try:
        with engine.connect() as connection:
            revision = database_revision(connection)
        if exact and revision != release["head"]:
            raise RuntimeError("DATABASE_RELEASE_HEAD_MISMATCH")
        return {**release, "database_revision": revision}
    finally:
        engine.dispose()


def upgrade() -> dict[str, str | None]:
    """Serialize owned migrations and verify both sides of the schema gate."""
    describe()
    engine = create_engine(require_setting("AELEV_BSS_DATABASE_URL"))
    try:
        with engine.connect() as connection:
            locked = connection.execute(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": MIGRATION_LOCK}
            ).scalar_one()
            connection.commit()
            if not locked:
                raise RuntimeError("MIGRATION_ALREADY_RUNNING")
            try:
                database_revision(connection)
                connection.commit()
                config = configuration()
                config.attributes["connection"] = connection
                command.upgrade(config, SCHEMA_HEAD)
                if database_revision(connection) != SCHEMA_HEAD:
                    raise RuntimeError("MIGRATION_POSTCHECK_FAILED")
                connection.commit()
            finally:
                connection.rollback()
                connection.execute(
                    text("SELECT pg_advisory_unlock(:key)"), {"key": MIGRATION_LOCK}
                )
                connection.commit()
        return inspect_database(exact=True)
    finally:
        engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("describe", "preflight", "check", "upgrade"))
    action = parser.parse_args().action
    try:
        if action == "describe":
            result = describe()
        elif action == "upgrade":
            result = upgrade()
        else:
            result = inspect_database(exact=action == "check")
    except Exception as error:
        # Driver exception text may contain a DSN or bound application data.
        code = str(error) if type(error) is RuntimeError else type(error).__name__
        sys.stderr.write(
            json.dumps({"event": "schema_gate_failed", "code": code}) + "\n"
        )
        raise SystemExit(1) from None
    sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
