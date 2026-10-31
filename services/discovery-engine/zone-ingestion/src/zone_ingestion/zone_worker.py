"""Bounded independent zone execution with durable, fenced job ownership."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from aelev_runtime.process_control import ProcessInterrupted

from .catalog import CzdsAvailableZone, CzdsClient
from .health_heartbeat import monitor, operation, progress
from .observability import measured_stage
from .repository import ZoneRepository
from .service import RevisionCancelled, RevisionPaused, ZoneIngestionService

LOGGER = logging.getLogger(__name__)


class AcquisitionLeaseLost(RuntimeError):
    """A superseded worker must stop without completing another owner's job."""


async def run_zone_worker(
    repository: ZoneRepository,
    service_factory: Callable[[], ZoneIngestionService],
    client_factory: Callable[[], CzdsClient],
    *,
    worker_id: str,
    stop: threading.Event,
    health_slot: int = 1,
) -> None:
    service = service_factory()
    client = client_factory()

    def one_job() -> bool:
        jobs = repository.claim_acquisition_requests(limit=1, worker_id=worker_id)
        if not jobs:
            return False
        with measured_stage(
            "zone.acquire",
            zone_name=str(jobs[0]["zone_name"]),
            attempt=int(jobs[0]["attempt_count"]),
        ):
            execute_zone_job(repository, service, client, jobs[0], worker_id=worker_id)
        return True

    with monitor("worker", slot=health_slot):
        await _run_zone_loop(repository, one_job, worker_id=worker_id, stop=stop)


async def _run_zone_loop(
    repository: ZoneRepository,
    one_job: Callable[[], bool],
    *,
    worker_id: str,
    stop: threading.Event,
) -> None:
    while not stop.is_set():
        progress()
        try:
            with operation():
                processed = await asyncio.to_thread(
                    repository.processes.run,
                    "zone-acquisition",
                    one_job,
                    worker_id=worker_id,
                )
            if not processed:
                await asyncio.sleep(1)
                continue
        except Exception as error:
            LOGGER.warning(
                "zone worker iteration failed",
                extra={"reason_code": type(error).__name__},
            )
            await asyncio.sleep(5)


def execute_zone_job(
    repository: ZoneRepository,
    service: ZoneIngestionService,
    client: CzdsClient,
    job: dict[str, Any],
    *,
    worker_id: str,
) -> None:
    request_id = str(job["request_id"])
    zone = str(job["zone_name"])
    generation = int(job["lease_generation"])
    heartbeat_stop = threading.Event()
    lost = threading.Event()
    next_control_check = 0.0

    def guard() -> None:
        nonlocal next_control_check
        progress()
        if lost.is_set():
            raise AcquisitionLeaseLost("zone acquisition lease lost")
        if time.monotonic() >= next_control_check:
            repository.processes.checkpoint("zone-acquisition")
            next_control_check = time.monotonic() + 1

    def heartbeat() -> None:
        while not heartbeat_stop.wait(5):
            try:
                valid = repository.renew_acquisition_request(
                    request_id, worker_id=worker_id, generation=generation
                )
            except Exception:
                valid = False
            if not valid:
                lost.set()
                return

    thread = threading.Thread(target=heartbeat, name="zone-lease", daemon=True)
    thread.start()
    try:
        guard()
        url = repository.acquisition_url(zone)
        if job["request_kind"] == "REFRESH_ACCESS":
            catalogue = client.catalogue()
            repository.reconcile_czds_grants(client.grant_statuses())
            guard()
            repository.record_czds_availability(
                {item.zone_name: item.url for item in catalogue}
            )
            code = (
                "CZDS_ACCESS_AVAILABLE"
                if any(item.zone_name == zone for item in catalogue)
                else "CZDS_ACCESS_NOT_RETURNED"
            )
            revision_id = None
        else:
            allowed = (
                repository.active_granted_zones() & repository.enabled_delegated_zones()
            )
            if zone not in allowed or url is None:
                raise ValueError("CZDS access not currently granted or available")
            link = client.resolve_links((CzdsAvailableZone(zone, url),), {zone})[0]
            guard()
            existing_state = repository.provider_revision_state(
                zone, link.provider_revision
            )
            if existing_state in {"OUTBOX_READY", "PUBLISHED"}:
                repository.retry_acquisition_request(
                    request_id,
                    worker_id=worker_id,
                    generation=generation,
                    available_at=datetime.now(UTC) + timedelta(seconds=300),
                    result_code="NO_NEW_PROVIDER_REVISION",
                )
                return
            revision = service.acquire(client, link, ownership_check=guard)
            revision_id = revision.revision_id
            code = "REVISION_ACCEPTED"
            if revision.state == "PUBLISHED":
                # Rechecking unchanged provider bytes must not create a new
                # request on every scheduler poll.
                repository.retry_acquisition_request(
                    request_id,
                    worker_id=worker_id,
                    generation=generation,
                    available_at=datetime.now(UTC) + timedelta(seconds=300),
                    result_code="NO_NEW_PROVIDER_REVISION",
                )
                return
        guard()
        repository.finish_acquisition_request(
            request_id,
            state="COMPLETED",
            result_code=code,
            revision_id=revision_id,
            worker_id=worker_id,
            generation=generation,
        )
    except (RevisionPaused, RevisionCancelled) as error:
        guard()
        repository.finish_acquisition_request(
            request_id,
            state="COMPLETED",
            result_code=(
                "REVISION_PAUSED"
                if isinstance(error, RevisionPaused)
                else "REVISION_CANCELLED"
            ),
            revision_id=str(error),
            worker_id=worker_id,
            generation=generation,
        )
    except AcquisitionLeaseLost:
        LOGGER.warning("zone job ownership lost", extra={"reason_code": "LEASE_LOST"})
    except ProcessInterrupted as error:
        if not lost.is_set():
            repository.retry_acquisition_request(
                request_id,
                worker_id=worker_id,
                generation=generation,
                available_at=datetime.now(UTC),
                result_code=str(error),
            )
    except Exception as error:
        guard()
        delay = min(3600, 300 * 2 ** min(int(job["attempt_count"]) - 1, 4))
        repository.retry_acquisition_request(
            request_id,
            worker_id=worker_id,
            generation=generation,
            available_at=datetime.now(UTC) + timedelta(seconds=delay),
            result_code=type(error).__name__,
        )
        LOGGER.warning(
            "independent zone job will retry",
            extra={"reason_code": type(error).__name__},
        )
    finally:
        heartbeat_stop.set()
        thread.join(timeout=8)
