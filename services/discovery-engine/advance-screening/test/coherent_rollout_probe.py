"""Read-only head, owner, process commands and operator decisions during release."""

from __future__ import annotations

import hashlib
import json

from sqlalchemy import text

from advance_screening.environment import database_url
from advance_screening.repository import HEAD, Repository


def main() -> None:
    repository = Repository(database_url(), mode="SERVICE")
    try:
        with repository.engine.connect() as connection:
            connection.execute(text("SET TRANSACTION READ ONLY"))
            connection.execute(text("SET LOCAL statement_timeout='3s'"))
            head = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            identity = connection.execute(
                text("SELECT owner,schema_version FROM stage_identity")
            ).one()
            assert head == HEAD and tuple(identity) == ("advance-screening", 11)
            control = {
                row["role"]: {
                    "state": row["desired_state"],
                    "revision": row["revision"],
                }
                for row in connection.execute(
                    text(
                        "SELECT role,desired_state,revision FROM process_control "
                        "ORDER BY role"
                    )
                ).mappings()
            }
            assert control["worker"]["state"] == "PAUSED"
            decisions = (
                connection.execute(
                    text(
                        "SELECT row_to_json(t)::text FROM stage_operator_decision t "
                        "ORDER BY idempotency_key"
                    )
                )
                .scalars()
                .all()
            )
            selected = (
                connection.execute(
                    text(
                        "SELECT row_to_json(t)::text FROM stage_model_selection t "
                        "ORDER BY slot"
                    )
                )
                .scalars()
                .all()
            )
            jobs = {
                row[0]: row[1]
                for row in connection.execute(
                    text(
                        "SELECT state,count(*) FROM stage_job "
                        "GROUP BY state ORDER BY state"
                    )
                )
            }
            print(
                json.dumps(
                    {
                        "head": head,
                        "owner": identity[0],
                        "schema_version": identity[1],
                        "control": control,
                        "jobs": jobs,
                        "operator_count": len(decisions),
                        "operator_sha256": hashlib.sha256(
                            "\n".join(decisions).encode()
                        ).hexdigest(),
                        "selection_sha256": hashlib.sha256(
                            "\n".join(selected).encode()
                        ).hexdigest(),
                    },
                    sort_keys=True,
                )
            )
    finally:
        repository.close()


if __name__ == "__main__":
    main()
