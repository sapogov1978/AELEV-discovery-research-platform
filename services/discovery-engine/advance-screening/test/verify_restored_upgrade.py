"""Verify the real owner dump's additive upgrade in an isolated restored DB."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, inspect, text

from advance_screening.repository import HEAD, Repository
from alembic import command
from alembic.config import Config


def snapshot(engine: Engine) -> dict[str, dict[str, Any]]:
    inspector = inspect(engine)
    result: dict[str, dict[str, Any]] = {}
    with engine.connect().execution_options(stream_results=True) as connection:
        for table in sorted(inspector.get_table_names(schema="public")):
            if table in {"alembic_version", "stage_identity"}:
                continue
            primary = inspector.get_pk_constraint(table, schema="public")[
                "constrained_columns"
            ]
            quote = engine.dialect.identifier_preparer.quote
            order = (
                ",".join(quote(key) for key in primary)
                if primary
                else "row_to_json(t)::text"
            )
            rows = connection.execute(
                text(
                    f"SELECT row_to_json(t)::text FROM public.{quote(table)} t "
                    f"ORDER BY {order}"
                )
            ).yield_per(32)
            sha = hashlib.sha256()
            count = 0
            for value in rows.scalars():
                raw = value.encode()
                sha.update(len(raw).to_bytes(8, "big"))
                sha.update(raw)
                count += 1
            result[table] = {"rows": count, "sha256": sha.hexdigest()}
    return result


def main() -> None:
    url = os.environ["AELEV_ASC_TEST_DATABASE_URL"]
    repository = Repository(url, mode="SERVICE")
    engine = repository.engine
    try:
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT current_database()")).scalar_one()
                == "test_ass_restore"
            ), "REFUSING_NON_RESTORED_DATABASE"
            assert (
                connection.execute(
                    text("SELECT owner FROM stage_identity")
                ).scalar_one()
                == "advance-screening"
            )
            before_head = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            assert before_head == "20261018_0012", "REFUSING_ALREADY_UPGRADED_COPY"
        before = snapshot(engine)
        cfg = Config()
        cfg.set_main_option(
            "script_location", str(Path(__file__).resolve().parents[1] / "alembic")
        )
        with engine.begin() as connection:
            cfg.attributes["connection"] = connection
            command.upgrade(cfg, "head")
        repository.verify_schema()
        after = snapshot(engine)
        assert all(after.get(table) == proof for table, proof in before.items()), (
            "RESTORED_UPGRADE_CHANGED_CANONICAL_ROWS"
        )
        assert set(after) - set(before) == {
            "stage_training_cycle",
            "stage_model_selection",
        }
        digest = hashlib.sha256(json.dumps(before, sort_keys=True).encode()).hexdigest()
        print(
            json.dumps(
                {
                    "owner": "advance-screening",
                    "before_head": before_head,
                    "after_head": HEAD,
                    "preserved_tables": len(before),
                    "preserved_rows": sum(value["rows"] for value in before.values()),
                    "canonical_rows_sha256": digest,
                    "exact_preservation": True,
                },
                sort_keys=True,
            )
        )
    finally:
        repository.close()


if __name__ == "__main__":
    main()
