"""Fenced Deep Screening worker using a replaceable owner-local model."""

from __future__ import annotations

import os
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import cast

from .compute_journal import Submission
from .contracts import validate_model_output
from .health_heartbeat import monitor, operation, progress
from .model_connector import ModelConnector, ModelConnectorError
from .policy_projection import PolicyProjection
from .quality_feedback import select_feedback
from .research import (
    INSTRUCTION_DIGEST,
    SEMANTIC_PROFILE,
    Document,
    GatewayClient,
    ResearchError,
    verify_evidence,
)
from .research_batches import (
    CachedResource,
    ResearchBatch,
    ResearchCursor,
    collect_next_batch,
)
from .research_execution import ResearchInterrupted, ResearchLeaseGuard
from .research_state import ResearchState
from .storage import Repository, database_url


class _CheckedGateway(GatewayClient):
    def __init__(self, delegate: GatewayClient, boundary: Callable[[], None]) -> None:
        self.delegate, self.boundary = delegate, boundary

    def fetch(
        self, url: str, maximum: int = 524_288
    ) -> tuple[int, dict[str, str], bytes]:
        self.boundary()
        return self.delegate.fetch(url, maximum)


@dataclass(frozen=True)
class _ResearchSubmission(Submission):
    before_dispatch: Callable[[], None]
    committed: Callable[[], None]

    def before_send(self, body: bytes) -> None:
        self.before_dispatch()
        super().before_send(body)
        self.committed()


@dataclass(frozen=True)
class _FinalBatch:
    batch: ResearchBatch
    task_input: dict[str, object] | None = None
    response: dict[str, object] | None = None
    result: dict[str, object] | None = None


def _coverage(batch: ResearchBatch, unknown_scope: str) -> dict[str, object]:
    cursor = batch.cursor
    reasons = sorted({item["reason"] for item in cursor.omissions})
    prefix = (
        f"Unvisited observed frontier: {len(cursor.frontier)} URLs. "
        if cursor.frontier
        else ""
    )
    if reasons:
        prefix += "Owner resource limitations: " + ", ".join(reasons) + ". "
    return {
        "observed_url_count": len(cursor.completed_urls),
        "candidate_url_count": max(0, len(cursor.seen_urls) - 1),
        "maximum_depth_reached": cursor.maximum_depth_reached,
        "budget_exhausted": any(
            "BUDGET" in reason or reason in {"SOURCE_TRUNCATED", "PROJECTION_LIMITED"}
            for reason in reasons
        ),
        "unknown_scope": prefix + unknown_scope,
    }


def run_once(
    repository: Repository,
    connector: ModelConnector,
    gateway: GatewayClient,
    worker_id: str,
    *,
    target_job_id: str | None = None,
    step_id: str | None = None,
) -> bool:
    control = repository.desired_state("worker")
    if control[0] != ("PAUSED" if step_id is not None else "RUNNING"):
        return False
    status = connector.status()
    if status["state"] != "READY":
        return False
    lease = (
        repository.claim(worker_id, require_subject=True)
        if step_id is None and target_job_id is None
        else repository.claim(
            worker_id,
            target_job_id=target_job_id,
            step_id=step_id,
            require_subject=True,
        )
    )
    if lease is None:
        return False
    state = ResearchState(repository.engine)
    guard: ResearchLeaseGuard | None = None
    pending_model = False
    try:
        policy_ref = lease.effective_policy_ref or lease.policy_ref
        subject = PolicyProjection(repository.engine).resolve(policy_ref)
        feedback = select_feedback(
            repository.engine,
            policy_ref,
            lease.target_url + " " + str(subject["description"]),
        )
        operator_selection: dict[str, object] | None = None
        preferred_urls: tuple[str, ...] = ()
        if lease.operator_guidance is not None:
            guidance_urls = cast(
                list[dict[str, object]], lease.operator_guidance.get("urls", [])
            )
            preferred_urls = tuple(cast(str, item["url"]) for item in guidance_urls)
            operator_selection = {
                "verdict": "SUITABLE",
                "decision_id": lease.selection_id,
                "guidance": lease.operator_guidance,
            }
        session = state.open(
            lease,
            {
                "subject_snapshot": subject,
                "quality_feedback": feedback,
                "operator_selection": operator_selection,
                "semantic_profile": SEMANTIC_PROFILE,
                "instruction_digest": INSTRUCTION_DIGEST,
                "release_digest": status["release_digest"],
                "provider_image_digest": status.get("image_digest"),
            },
            ResearchCursor.initial(lease.target_url, preferred_urls),
        )
        context, cursor = session.context, session.cursor
        frozen_operator = cast(dict[str, object] | None, context["operator_selection"])
        final: _FinalBatch | None = None
        guard = ResearchLeaseGuard(lease, state.renew_lease)

        def boundary() -> None:
            assert guard is not None
            guard.check()
            if repository.desired_state("worker") != control:
                raise ResearchInterrupted("DSS_RESEARCH_CONTROL_CHANGED")

        def progressed() -> None:
            assert guard is not None
            progress()
            guard.progressed()

        def before_dispatch() -> None:
            nonlocal status
            boundary()
            status = connector.status()
            boundary()
            if status["state"] != "READY":
                raise ResearchInterrupted("DSS_RESEARCH_PROVIDER_NOT_READY")
            if (
                status.get("release_digest") != context["release_digest"]
                or status.get("image_digest") != context["provider_image_digest"]
                or context["instruction_digest"] != INSTRUCTION_DIGEST
            ):
                raise ResearchInterrupted("DSS_RESEARCH_PROVIDER_CONTEXT_CHANGED")
            assert guard is not None
            with guard.transition():
                if not state.renew_lease(guard.lease):
                    raise ResearchInterrupted("DSS_RESEARCH_AUTHORITY_LOST")

        def committed() -> None:
            nonlocal pending_model
            pending_model = True
            progressed()

        def load_resource(kind: str, url: str) -> CachedResource | None:
            assert guard is not None
            guard.check()
            resource = state.load_resource(guard.lease, kind, url)
            progressed()
            return resource

        def record_resource(
            kind: str, document: Document, fetched_at: str, saved: ResearchCursor
        ) -> Document:
            assert guard is not None
            guard.check()
            document = state.record_resource(
                guard.lease, kind, document, fetched_at, saved
            )
            progressed()
            return document

        def save_cursor(saved: ResearchCursor) -> None:
            assert guard is not None
            guard.check()
            state.save_cursor(guard.lease, saved)
            progressed()

        with guard:
            checked_gateway = _CheckedGateway(gateway, boundary)
            while True:
                batch = collect_next_batch(
                    checked_gateway,
                    cursor,
                    load_resource=load_resource,
                    record_resource=record_resource,
                    save_cursor=save_cursor,
                    subject_snapshot=cast(
                        dict[str, object], context["subject_snapshot"]
                    ),
                    quality_feedback=cast(
                        dict[str, object] | None, context["quality_feedback"]
                    ),
                    operator_selection=frozen_operator,
                    semantic_profile=cast(str, context["semantic_profile"]),
                )
                if not batch.research.documents:
                    if not batch.exhausted:
                        raise ResearchError("DSS_RESEARCH_EMPTY_NONFINAL_BATCH")
                    with guard.transition():
                        final = _FinalBatch(batch)
                        guard.finished()
                    break
                task_input = batch.research.model_input(
                    lease.target_url, frozen_operator
                )
                before_dispatch()
                ordinal = state.stage_batch(guard.lease, batch.cursor, task_input)
                progressed()
                dispatched = replace(
                    connector,
                    submission=_ResearchSubmission(
                        repository.engine,
                        guard.lease.job_id,
                        guard.lease.attempt,
                        guard.lease.worker_id,
                        cast(str, context["release_digest"]),
                        before_dispatch,
                        committed,
                    ),
                )
                response = dispatched.infer(
                    f"{guard.lease.job_id}:attempt-{guard.lease.attempt}", task_input
                )
                progressed()
                result = validate_model_output(
                    response["output"],
                    site_url=lease.target_url,
                    semantic_profile=cast(str, context["semantic_profile"]),
                )
                if frozen_operator is not None and result["decision"] == "UNSUITABLE":
                    raise ValueError("DSS_MODEL_CANNOT_OVERRIDE_OPERATOR")
                verify_evidence(result, batch.research)
                if result["decision"] == "SUITABLE" or batch.exhausted:
                    with guard.transition():
                        final = _FinalBatch(batch, task_input, response, result)
                        guard.finished()
                    break
                with guard.transition():
                    next_lease = state.checkpoint_nonfinal(
                        guard.lease,
                        batch_ordinal=ordinal,
                        task_input=task_input,
                        response=response,
                        result=result,
                    )
                    guard.replace(next_lease)
                    lease = next_lease
                    cursor = batch.cursor.after_batch()
                    pending_model = False
                    progressed()
        # The renewal context has exited before any final database write.
        lease = guard.lease
        if final.result is None:
            state.finish_exhausted_review(
                lease,
                coverage=_coverage(
                    final.batch,
                    "No usable material was available in the observed frontier.",
                ),
            )
        elif final.result["decision"] != "SUITABLE":
            state.finish_exhausted_review(
                lease,
                batch_ordinal=final.batch.cursor.batch_ordinal,
                task_input=final.task_input,
                response=final.response,
                result=final.result,
                coverage=_coverage(
                    final.batch, cast(str, final.result["unknown_scope"])
                ),
            )
        else:
            repository.complete(
                lease,
                final.result,
                coverage=_coverage(
                    final.batch, cast(str, final.result["unknown_scope"])
                ),
                model_release_digest=cast(str, context["release_digest"]),
                instruction_digest=cast(str, context["instruction_digest"]),
                research_batch_ordinal=final.batch.cursor.batch_ordinal,
                execution_evidence={
                    "admission": {
                        key: status[key]
                        for key in (
                            "admission_id",
                            "admission_digest",
                            "image_digest",
                            "release_digest",
                        )
                    },
                    "research": final.batch.research.evidence(),
                    "research_session": {
                        "batch_ordinal": final.batch.cursor.batch_ordinal,
                        "total_requests": final.batch.cursor.total_requests,
                        "frontier_remaining": len(final.batch.cursor.frontier),
                        "frontier_exhausted": final.batch.exhausted,
                    },
                    "task_input": final.task_input,
                    "task_response": final.response,
                },
            )
        progress()
    except ResearchInterrupted as error:
        lease = guard.lease if guard is not None else lease
        if not pending_model:
            try:
                state.suspend(lease, str(error))
            except ValueError as authority_error:
                repository.fail(lease, str(authority_error) or "DSS_PROCESSING_FAILED")
        else:
            repository.fail(lease, str(error) or "DSS_PROCESSING_FAILED")
    except (ModelConnectorError, ResearchError, ValueError) as error:
        lease = guard.lease if guard is not None else lease
        repository.fail(lease, str(error) or "DSS_PROCESSING_FAILED")
    return True


def run() -> None:
    repository = Repository(database_url())
    repository.verify_schema()
    connector = ModelConnector.environment()
    worker_id = os.environ.get(
        "AELEV_DSS_WORKER_ID", f"{socket.gethostname()}:{os.getpid()}"
    )
    with monitor("worker"):
        while True:
            progress()
            with operation("work"):
                status = connector.status()
            with operation("database"):
                running = repository.desired_state("worker")[0] == "RUNNING"
            if not running or status["state"] != "READY":
                time.sleep(1)
                continue
            gateway = GatewayClient.environment()
            with operation("work"):
                completed = run_once(repository, connector, gateway, worker_id)
            if not completed:
                time.sleep(1)
