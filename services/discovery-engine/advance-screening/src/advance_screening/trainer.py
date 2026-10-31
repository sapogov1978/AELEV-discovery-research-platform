"""Execute only explicit durable training requests, separate from queue work."""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from time import monotonic
from typing import Any

from sqlalchemy import text

from .environment import getenv
from .events import encode, object_value
from .learning_bridge import LearningBridge
from .learning_cycle import LearningCycle
from .model_connection import public as public_connection
from .model_connection import read as read_connection
from .model_runtime import ModelUnavailable
from .remote_learning import RemoteLearningBridge
from .repository import Repository
from .training import TrainingService
from .training_corpus import TrainingBlocked
from .worker import presence


class Trainer:
    def __init__(self, repository: Repository, *, qwen_only: bool = True) -> None:
        if not qwen_only:
            raise ValueError("ASC_UNSUPPORTED_TRAINER")
        self.repository = repository
        self.service = TrainingService(repository.engine)
        self.worker_id = f"trainer-{os.getpid()}-{uuid.uuid4()}"
        self.qwen_only = qwen_only
        self.active_job: dict[str, Any] | None = None
        self.cycle: LearningCycle | None = None
        self.cycle_binding: dict[str, Any] | None = None
        self.next_automatic = 0.0
        self.next_poll = 0.0

    def configured_cycle(self) -> LearningCycle:
        if self.cycle is not None and self.cycle_binding is None:
            # Preserve injected component implementations, not a runtime fallback.
            return self.cycle
        descriptor_root = Path(getenv("AELEV_ASC_QWEN_ROOT", "/run/qwen"))
        try:
            configuration = read_connection(descriptor_root)
        except ModelUnavailable:
            configuration = None

        with self.repository.engine.connect() as connection:
            connection.execute(text("SET LOCAL statement_timeout='3s'"))
            bindings = (
                connection.execute(
                    text(
                        "SELECT DISTINCT checkpoint->'_compute_binding' "
                        "FROM stage_training_cycle "
                        "WHERE phase NOT IN ('DONE','ROLLED_BACK') LIMIT 2"
                    )
                )
                .scalars()
                .all()
            )
        if len(bindings) > 1:
            raise ValueError("ASC_TRAINING_COMPONENT_BINDING_AMBIGUOUS")
        raw_binding: Any = bindings[0] if bindings and bindings[0] is not None else None
        if raw_binding is None:
            if configuration is None:
                raise ValueError("ASC_TRAINING_CONNECTION_CONFIGURATION_UNAVAILABLE")
            raw_binding = (
                {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "kind": "https-mtls",
                    "descriptor": public_connection(configuration),
                }
                if configuration.get("transport") == "https-mtls"
                else {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "kind": "local",
                    "requests": getenv(
                        "AELEV_ASC_TRAINING_REQUEST_ROOT", "/run/training/requests"
                    ),
                    "results": getenv(
                        "AELEV_ASC_TRAINING_RESULT_ROOT", "/run/training/results"
                    ),
                }
            )
        binding = object_value(raw_binding)
        if (
            binding.get("owner") != "advance-screening"
            or type(binding.get("schema_version")) is not int
            or binding["schema_version"] != 1
            or binding.get("kind") not in {"https-mtls", "local"}
            or set(binding)
            != (
                {"owner", "schema_version", "kind", "descriptor"}
                if binding.get("kind") == "https-mtls"
                else {"owner", "schema_version", "kind", "requests", "results"}
            )
        ):
            raise ValueError("ASC_TRAINING_COMPONENT_BINDING_INVALID")
        if binding["kind"] == "local" and any(
            not isinstance(binding.get(name), str)
            or not binding[name]
            or "\x00" in binding[name]
            for name in ("requests", "results")
        ):
            raise ValueError("ASC_TRAINING_COMPONENT_BINDING_INVALID")
        if self.cycle is None or binding != self.cycle_binding:
            remote = binding["kind"] == "https-mtls"
            self.cycle = LearningCycle(
                self.repository,
                (
                    RemoteLearningBridge(
                        descriptor_root, descriptor=object_value(binding["descriptor"])
                    )
                    if remote
                    else LearningBridge(
                        Path(binding["requests"]),
                        Path(binding["results"]),
                    )
                ),
                Path(getenv("AELEV_ASC_MODEL_FILE", "/run/model/qwen-review.json")),
                getenv("AELEV_ASC_MODEL_DIGEST", ""),
            )
            self.cycle_binding = self.cycle.bridge.binding
        return self.cycle

    def once(self) -> bool:
        if (
            self.qwen_only
            and self.active_job is not None
            and monotonic() < self.next_poll
        ):
            return False
        if (
            self.qwen_only
            and self.active_job is None
            and monotonic() >= self.next_automatic
        ):
            self.next_automatic = monotonic() + 60
            self.service.automatic_request()
        job = self.active_job or self.service.claim(self.worker_id)
        if job is None:
            if self.qwen_only:
                try:
                    return self.configured_cycle().recover()
                except (OSError, ValueError):
                    return False
            return False
        if self.qwen_only:
            self.next_poll = monotonic() + 10
            if not self.service.heartbeat(job):
                self.active_job = None
                return False
            self.active_job = job
            try:
                if job["corpus"]["blocker"]:
                    raise TrainingBlocked(job["corpus"]["blocker"])
                if not job["corpus"]["records"]:
                    raise TrainingBlocked("ASC_TRAINING_NO_LABELS")
                done = self.configured_cycle().advance(job)
                if done:
                    self.active_job = None
                return done
            except (TrainingBlocked, ValueError, OSError, KeyError) as error:
                # Do not release a durable cycle hold on an ambiguous native
                # failure. Its terminal restoration receipt is required.
                with self.repository.engine.connect() as connection:
                    from sqlalchemy import text

                    started = connection.execute(
                        text(
                            "SELECT EXISTS(SELECT 1 FROM stage_training_cycle "
                            "WHERE job_id=:job_id)"
                        ),
                        job,
                    ).scalar_one()
                if started:
                    reason = str(error)
                    if re.fullmatch(r"ASC_[A-Z0-9_]{1,120}", reason) is None:
                        reason = "ASC_TRAINING_COMPONENT_UNAVAILABLE"
                    with self.repository.engine.begin() as connection:
                        if self.service.fence(connection, job):
                            connection.execute(
                                text(
                                    "UPDATE stage_training_cycle SET checkpoint="
                                    "checkpoint || CAST(:error AS jsonb),"
                                    "updated_at=now() "
                                    "WHERE job_id=:job_id"
                                ),
                                {
                                    **job,
                                    "error": encode(
                                        {
                                            "coordinator_error": reason,
                                        }
                                    ).decode(),
                                },
                            )
                    presence(
                        self.repository,
                        "trainer",
                        self.worker_id,
                        "ASC_TRAINING_RECOVERY_REQUIRED",
                    )
                    return False
                self.service.finish(
                    job,
                    state="BLOCKED",
                    reason=(
                        str(error)
                        if str(error).startswith("ASC_")
                        else "ASC_TRAINING_COMPONENT_NOT_CONFIGURED"
                    ),
                )
                self.active_job = None
                return True
        return False
