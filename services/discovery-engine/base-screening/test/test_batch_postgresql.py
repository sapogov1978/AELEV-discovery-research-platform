# pyright: reportPrivateUsage=false
"""Real owner SQL selection and exact claims in an explicitly disposable schema."""

from __future__ import annotations

import os
from typing import cast
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from base_screening.batch import run_batch
from base_screening.repository import Repository
from base_screening.schema import metadata
from base_screening.triage import TriageWorker


@pytest.mark.parametrize(
    "scope,eligible_count,attempt_count",
    [(None, 20, 10), ("test", 20, 10), ("other", 0, 0)],
)
def test_random_cohort_preserves_authority_and_never_claims_an_extra_item(
    scope: str | None, eligible_count: int, attempt_count: int
) -> None:
    raw = os.environ.get("AELEV_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("requires an explicitly disposable PostgreSQL test database")
    parsed = make_url(raw)
    if not (parsed.database or "").startswith("test"):
        pytest.fail("batch regression requires a test-prefixed disposable database")
    admin = create_engine(raw)
    schema = "bss_batch_" + uuid4().hex
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    owned_url = parsed.update_query_dict({"options": "-csearch_path=" + schema})
    repository = Repository(
        owned_url.render_as_string(hide_password=False), triage_zone_scope=scope
    )
    try:
        metadata.create_all(repository._engine)
        with repository._engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO process_control(role,desired_state) "
                    "VALUES('triage','PAUSED')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO "
                    "domain_delegation(domain_name,zone_name,active,nameservers,first_revision_id,last_revision_id,last_operation)"
                    " "
                    "VALUES('entry.test','test',true,ARRAY[]::text[],'fixture','fixture','ADDED')"
                )
            )
            for index in range(22):
                connection.execute(
                    text(
                        "INSERT INTO frontier_item(frontier_id,domain_name,url,state)"
                        " VALUES(:id,'entry.test',:url,:state)"
                    ),
                    {
                        "id": str(index),
                        "url": f"https://entry.test/{index}",
                        "state": "RECHECK" if index == 21 else "DISCOVERED",
                    },
                )
                connection.execute(
                    text(
                        "INSERT INTO "
                        "frontier_provenance(provenance_id,frontier_id,origin_kind,evidence_ref,active)"
                        " VALUES(:id,:id,'ZONE_INGESTION_DOMAIN','fixture',:active)"
                    ),
                    {"id": str(index), "active": index != 20},
                )
        attempted: list[str] = []

        def factory(identifier: str, request: str) -> TriageWorker:
            worker = MagicMock(spec=TriageWorker)

            def execute() -> bool:
                # A separate connection sees the committed selection before claim.
                with repository._engine.connect() as connection:
                    assert (
                        identifier
                        in connection.execute(
                            text(
                                "SELECT selected_ids FROM frontier_batch WHERE "
                                "request_id=:id"
                            ),
                            {"id": request},
                        ).scalar_one()
                    )
                lease = repository.claim_frontier(
                    worker_id="batch-fixture",
                    lease_seconds=120,
                    frontier_id_scope=identifier,
                    batch_request_id=request,
                )
                assert lease is not None and lease.frontier_id == identifier
                attempted.append(identifier)
                with repository._engine.begin() as connection:
                    connection.execute(
                        text(
                            "UPDATE frontier_item SET "
                            "state='RECHECK',worker_id=NULL,lease_expires_at=NULL "
                            "WHERE frontier_id=:id"
                        ),
                        {"id": identifier},
                    )
                return True

            worker.run_once.side_effect = execute
            return cast(TriageWorker, worker)

        seed, request = str(uuid4()), str(uuid4())
        value = run_batch(
            repository,
            request_id=request,
            seed=seed,
            limit=10,
            actor="disposable-test",
            rationale="bounded random cohort",
            worker_factory=factory,
        )
        assert value["eligible_count"] == eligible_count
        assert len(attempted) == len(set(attempted)) == attempt_count
        assert not {"20", "21"}.intersection(attempted)
        repeated = run_batch(
            repository,
            request_id=request,
            seed=seed,
            limit=10,
            actor="disposable-test",
            rationale="bounded random cohort",
            worker_factory=factory,
        )
        assert repeated["state"] == "COMPLETED" and len(attempted) == attempt_count
        with repository._engine.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT desired_state FROM process_control WHERE role='triage'"
                    )
                ).scalar_one()
                == "PAUSED"
            )
            assert (
                connection.execute(
                    text("SELECT count(*) FROM frontier_item WHERE attempt_count>0")
                ).scalar_one()
                == attempt_count
            )
    finally:
        repository.close()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()
