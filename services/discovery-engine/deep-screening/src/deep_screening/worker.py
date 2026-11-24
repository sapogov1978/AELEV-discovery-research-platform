"""Fenced Deep Screening worker using a replaceable owner-local model."""

from __future__ import annotations

import os
import socket
import time
from dataclasses import replace
from typing import cast

from .compute_journal import Submission
from .contracts import validate_model_output
from .health_heartbeat import monitor, operation, progress
from .model_connector import ModelConnector, ModelConnectorError
from .research import (
    INSTRUCTION_DIGEST,
    GatewayClient,
    ResearchError,
    research_site,
    verify_evidence,
)
from .storage import Repository, database_url


def run_once(
    repository: Repository,
    connector: ModelConnector,
    gateway: GatewayClient,
    worker_id: str,
    *,
    target_job_id: str | None = None,
    step_id: str | None = None,
) -> bool:
    status = connector.status()
    if status["state"] != "READY":
        return False
    lease = (
        repository.claim(worker_id)
        if step_id is None and target_job_id is None
        else repository.claim(worker_id, target_job_id=target_job_id, step_id=step_id)
    )
    if lease is None:
        return False
    try:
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
        research = research_site(
            gateway,
            lease.target_url,
            preferred_urls,
            snapshot_sink=lambda document, kind: repository.save_document(
                lease, document, kind
            ),
            operator_selection=operator_selection,
        )
        task_input = research.model_input(lease.target_url, operator_selection)
        dispatched = replace(
            connector,
            submission=Submission(
                repository.engine,
                lease.job_id,
                lease.attempt,
                lease.worker_id,
                cast(str, status["release_digest"]),
            ),
        )
        response = dispatched.infer(
            f"{lease.job_id}:attempt-{lease.attempt}",
            task_input,
        )
        result = validate_model_output(response["output"], site_url=lease.target_url)
        if operator_selection is not None and result["decision"] == "UNSUITABLE":
            raise ValueError("DSS_MODEL_CANNOT_OVERRIDE_OPERATOR")
        verify_evidence(result, research)
        repository.complete(
            lease,
            result,
            coverage=research.coverage(cast(str, result["unknown_scope"])),
            model_release_digest=cast(str, status["release_digest"]),
            instruction_digest=INSTRUCTION_DIGEST,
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
                "research": research.evidence(),
                "task_input": task_input,
                "task_response": response,
            },
        )
    except (ModelConnectorError, ResearchError, ValueError) as error:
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
