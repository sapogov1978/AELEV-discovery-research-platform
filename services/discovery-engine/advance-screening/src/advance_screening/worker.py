"""Controlled owner worker: pause drains one bounded inference, never the queue."""

from __future__ import annotations

import logging
import os
import signal
import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from time import monotonic
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from .compute_journal import Submission
from .compute_provider import OpaqueComputeProvider, ProviderFailure, safe_code
from .database_retry import DatabaseRetries, transient_database_error
from .events import encode
from .handoff import outgoing
from .health import publish, withdraw
from .model_input import model_request
from .model_runtime import ModelUnavailable, Predictor, PredictorLoader
from .quality_feedback import select_feedback
from .queue import Lease, Queue
from .repository import Repository
from .site_gateway import GatewayError

LOGGER = logging.getLogger(__name__)


def presence(
    repository: Repository,
    role: str,
    worker_id: str,
    blocker: str | None = None,
    model_ref: str | None = None,
    model_info: dict[str, Any] | None = None,
) -> None:
    heartbeat_at = monotonic()
    with repository.engine.begin() as connection:
        connection.execute(
            text("""
            INSERT INTO stage_runtime_status(
                role,worker_id,blocker,model_ref,model_info)
            VALUES (:role,:worker,:blocker,:model,CAST(:info AS jsonb))
            ON CONFLICT(role,worker_id) DO UPDATE SET
            heartbeat_at=now(),blocker=excluded.blocker,model_ref=excluded.model_ref,
            model_info=excluded.model_info
        """),
            {
                "role": role,
                "worker": worker_id,
                "blocker": blocker,
                "model": model_ref,
                "info": encode(model_info).decode() if model_info is not None else None,
            },
        )
    publish(role, worker_id, heartbeat_at)


class Worker:
    def __init__(
        self,
        repository: Repository,
        model_path: Path,
        model_digest: str,
        *,
        loader: PredictorLoader = OpaqueComputeProvider,
    ) -> None:
        self.repository = repository
        self.queue = Queue(repository.engine)
        self.worker_id = f"worker-{os.getpid()}-{uuid.uuid4()}"
        self.model_path, self.model_digest = model_path, model_digest
        self.screener: Predictor | None = None
        self.loader = loader
        self.blocker: str | None = "ASC_MODEL_NOT_CONFIGURED"
        self.next_load = 0.0

    def once(self) -> bool:
        if self.loader is OpaqueComputeProvider:
            if isinstance(self.screener, OpaqueComputeProvider):
                try:
                    if not self.screener.client.configuration_current():
                        self.screener = None
                        self.next_load = 0.0
                except ModelUnavailable as error:
                    self.screener = None
                    self.blocker = safe_code(error)
                    self.next_load = 0.0
            with self.repository.engine.connect() as connection:
                selected = (
                    connection.execute(
                        text(
                            "SELECT release,digest FROM stage_model_selection "
                            "WHERE slot=1"
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
            if selected is not None and (
                self.screener is None
                or self.screener.bundle_digest != selected["digest"]
            ):
                try:
                    self.screener = OpaqueComputeProvider.selected(
                        encode(selected["release"]), selected["digest"]
                    )
                    self.blocker = None
                except (ValueError, KeyError, ModelUnavailable) as error:
                    self.screener = None
                    self.blocker = (
                        safe_code(error)
                        if isinstance(error, ModelUnavailable)
                        else "ASC_MODEL_ADMISSION_INVALID"
                    )
                    presence(self.repository, "worker", self.worker_id, self.blocker)
                    return False
        if self.screener is None and monotonic() >= self.next_load:
            self.next_load = monotonic() + 30
            try:
                self.screener = self.loader(self.model_path, self.model_digest)
                self.blocker = None
            except ModelUnavailable as error:
                self.blocker = safe_code(error)
            except (OSError, ValueError, KeyError, TypeError):
                self.blocker = "ASC_MODEL_ADMISSION_INVALID"
        if isinstance(self.screener, OpaqueComputeProvider):
            try:
                self.screener.ready()
                self.blocker = None
            except ModelUnavailable as error:
                self.blocker = safe_code(error)
        presence(
            self.repository,
            "worker",
            self.worker_id,
            self.blocker,
            self.screener.classifier.model_ref if self.screener else None,
            self.screener.info if self.screener else None,
        )
        if self.screener is None or self.blocker is not None:
            return False  # Do not claim, age, fail or count jobs without a model.
        with self.repository.processes.work(
            "worker", worker_id=self.worker_id
        ) as allowed:
            if not allowed:
                return False
            lease = self.queue.claim(
                self.worker_id,
                self.screener.bundle_digest,
                policy_refs=(
                    self.screener.policy_refs
                    if isinstance(self.screener, OpaqueComputeProvider)
                    else None
                ),
            )
            if lease is None:
                return False
            return self.execute(lease)

    def execute(self, lease: Lease, *, step_id: str | None = None) -> bool:
        """One leased site; retain heartbeats while collection/model is running."""
        assert self.screener is not None
        stop, lost = threading.Event(), threading.Event()

        def heartbeat() -> None:
            while not stop.wait(10):
                try:
                    if not self.queue.renew(lease, step_id):
                        lost.set()
                        return
                    presence(
                        self.repository,
                        "worker",
                        self.worker_id,
                        model_ref=(
                            self.screener.classifier.model_ref
                            if self.screener
                            else None
                        ),
                        model_info=self.screener.info if self.screener else None,
                    )
                except Exception:
                    lost.set()
                    return

        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        try:
            if isinstance(self.screener, OpaqueComputeProvider):
                self.screener.client.submission = Submission(
                    self.repository.engine,
                    lease.job_id,
                    lease.generation,
                    lease.attempt,
                    lease.worker_id,
                    self.screener.client.release_digest,
                )
                self.screener.client.retry_allowed = lambda: not lost.is_set()
                self.screener.snapshot_sink = (
                    lambda url, response: self.queue.save_snapshot(
                        lease, url, response.status, response.headers, response.body
                    )
                )
            context = dict(lease.context)
            if isinstance(self.screener, OpaqueComputeProvider):
                hint = model_request(context)["document"]["text"]
                feedback = select_feedback(
                    self.repository.engine, context["policy_ref"], hint
                )
                if feedback is not None:
                    context["quality_feedback"] = feedback
            outcome, result = self.screener.classify(context)
            if lost.is_set():
                return False
            completed = self.queue.complete(
                lease, outcome, result, outgoing(lease, outcome, result)
            )
            if completed:
                self.repository.processes.mark_completed("worker")
            return completed
        except GatewayError as error:
            self.queue.fail(lease, str(error))
            return False
        except ModelUnavailable as error:
            self.queue.fail(
                lease,
                safe_code(error),
                model_attempts=(
                    error.attempts if isinstance(error, ProviderFailure) else None
                ),
            )
            return False
        except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
            code = safe_code(error)
            self.queue.fail(
                lease,
                (
                    code
                    if code != "ASC_COMPUTE_UNAVAILABLE"
                    else "ASC_MATERIAL_OR_INFERENCE_INVALID"
                ),
            )
            return False
        finally:
            stop.set()
            thread.join(timeout=5)


def run(
    repository: Repository,
    role: str,
    operation: Callable[[], Any],
    *,
    controlled: bool = True,
    worker_id: str | None = None,
) -> None:
    stop = threading.Event()
    identifier = worker_id or f"{role}-{os.getpid()}-{uuid.uuid4()}"
    database_retries = DatabaseRetries(role, identifier)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda _signum, _frame: stop.set())
    try:
        while not stop.is_set():
            try:
                if role != "worker":
                    presence(repository, role, identifier)
                done = (
                    repository.processes.run(role, operation)
                    if controlled
                    else operation()
                )
                database_retries.recovered()
                if not done:
                    stop.wait(1)
            except Exception as error:
                if transient_database_error(error):
                    repository.engine.dispose()
                    database_retries.wait(stop, "RUNNING")
                    continue
                # The durable inbox/lease/outbox owns retries; never log payloads
                # or database/Kafka exception strings containing credentials.
                LOGGER.warning(
                    "advance_screening_iteration_retry", extra={"role": role}
                )
                stop.wait(5)
    finally:
        withdraw(role, identifier)
        try:
            with repository.engine.begin() as connection:
                connection.execute(
                    text("""
                        DELETE FROM stage_runtime_status WHERE role=:role AND
                        worker_id=:worker
                    """),
                    {"role": role, "worker": identifier},
                )
        except DBAPIError as error:
            if not transient_database_error(error):
                raise
            # This ephemeral row ages out of read models in 30 seconds. It is
            # not a lease, checkpoint, command or job result to reconcile.
            LOGGER.warning(
                "advance_screening_presence_cleanup_deferred",
                extra={"role": role, "reason_code": "ASC_DATABASE_UNAVAILABLE"},
            )
