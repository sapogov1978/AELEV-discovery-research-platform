from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, insert, select, text, update

from zone_ingestion.catalog import TldEntry, TldSnapshot
from zone_ingestion.processes import reset_unfinished
from zone_ingestion.repository import RevisionLeaseBusy, ZoneRepository
from zone_ingestion.schema import zone_acquisition_request


def test_job_generation_fences_a_resumed_worker_and_delays_only_its_zone() -> None:
    url = os.getenv("AELEV_ZIS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("AELEV_ZIS_TEST_DATABASE_URL is required")
    assert url.endswith(
        "/zone_performance_test"
    ), "this test owns only its isolated database"
    engine = create_engine(url)
    repository = ZoneRepository(engine)
    with repository.revision_lease("test-expiry-ownership") as acquired:
        assert acquired is None
        with (
            pytest.raises(RevisionLeaseBusy),
            repository.revision_lease("test-expiry-ownership"),
        ):
            pytest.fail("another executor acquired the same revision")
    repository.store_catalog(
        TldSnapshot(
            "2026100300", "sha256:" + "0" * 64, (TldEntry("com"), TldEntry("research"))
        )
    )
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM zone_acquisition_request"))
        connection.execute(
            insert(zone_acquisition_request),
            [
                {
                    "request_id": zone,
                    "zone_name": zone,
                    "request_kind": "ACQUIRE",
                    "state": "REQUESTED",
                    "requested_by": "test",
                }
                for zone in ("com", "research")
            ],
        )
    first = repository.claim_acquisition_requests(worker_id="old", limit=1)[0]
    assert repository.renew_acquisition_request(
        first["request_id"], worker_id="old", generation=1
    )
    with engine.begin() as connection:
        connection.execute(
            update(zone_acquisition_request)
            .where(zone_acquisition_request.c.request_id == first["request_id"])
            .values(
                claimed_at=datetime.now(UTC) - timedelta(seconds=700),
                lease_until=datetime.now(UTC) - timedelta(seconds=1),
            )
        )
    new = repository.claim_acquisition_requests(worker_id="new", limit=1)[0]
    assert new["request_id"] == first["request_id"]
    assert new["lease_generation"] == 2
    assert not repository.renew_acquisition_request(
        new["request_id"], worker_id="old", generation=1
    )
    with pytest.raises(ValueError, match="lease"):
        repository.finish_acquisition_request(
            new["request_id"],
            state="COMPLETED",
            result_code="stale",
            worker_id="old",
            generation=1,
        )
    repository.retry_acquisition_request(
        new["request_id"],
        worker_id="new",
        generation=2,
        available_at=datetime.now(UTC) + timedelta(seconds=300),
        result_code="DOWNLOAD_FAILED",
    )
    other = repository.claim_acquisition_requests(worker_id="free", limit=1)[0]
    assert other["zone_name"] != new["zone_name"]
    with engine.connect() as connection:
        assert (
            connection.execute(
                select(zone_acquisition_request.c.state).where(
                    zone_acquisition_request.c.request_id == new["request_id"]
                )
            ).scalar_one()
            == "REQUESTED"
        )
    engine.dispose()


def test_process_reset_does_not_reopen_completed_or_live_owned_zone() -> None:
    url = os.getenv("AELEV_ZIS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("isolated PostgreSQL is required")
    assert url.endswith("/zone_performance_test")
    engine = create_engine(url)
    repository = ZoneRepository(engine)
    repository.store_catalog(
        TldSnapshot(
            "2026100300", "sha256:" + "0" * 64, (TldEntry("com"), TldEntry("research"))
        )
    )
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM zone_acquisition_request"))
        for request_id, state in (
            ("done", "COMPLETED"),
            ("live", "CLAIMED"),
            ("bad", "FAILED"),
        ):
            connection.execute(
                text("""
                INSERT INTO zone_acquisition_request(request_id,zone_name,
                    request_kind,state,requested_by,attempt_count,lease_owner,
                    lease_until,lease_generation)
                VALUES (:id,'com','ACQUIRE',:state,'test',3,'owner',
                    now()+interval '5 minutes',7)
            """),
                {"id": request_id, "state": state},
            )
        assert reset_unfinished(connection, "zone-acquisition")
        rows = {
            row["request_id"]: dict(row)
            for row in connection.execute(
                text(
                    "SELECT request_id,state,attempt_count,lease_generation "
                    "FROM zone_acquisition_request"
                )
            ).mappings()
        }
        assert rows["done"]["state"] == "COMPLETED"
        assert rows["live"]["state"] == "CLAIMED"
        assert rows["live"]["lease_generation"] == 7
        assert rows["bad"]["state"] == "REQUESTED"
        assert rows["bad"]["attempt_count"] == 0
        assert rows["bad"]["lease_generation"] == 8
    engine.dispose()
