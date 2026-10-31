"""Durable owner-local learning orchestration, independent of queue commands."""

from __future__ import annotations

import json
import re
from pathlib import Path
from time import monotonic
from typing import Any

from sqlalchemy import text

from . import relevance_profile
from .environment import getenv
from .events import digest, encode
from .learning_bridge import ComponentStateInvalid, LearningBridge
from .learning_plan import plan
from .learning_quality import compare
from .queue import Queue
from .repository import Repository
from .training import TrainingService
from .training_corpus import TrainingBlocked
from .training_protocol import checksum, encoded

TERMINAL = {"DONE", "ROLLED_BACK"}
BINDING = "_compute_binding"
RETAIN_BINDING = (
    "CASE WHEN checkpoint ? '_compute_binding' THEN "
    "jsonb_build_object('_compute_binding',checkpoint->'_compute_binding') "
    "ELSE '{}'::jsonb END"
)


class LearningCycle:
    def __init__(
        self,
        repository: Repository,
        bridge: LearningBridge,
        baseline: Path,
        baseline_digest: str,
    ) -> None:
        self.repository, self.bridge = repository, bridge
        self.service = TrainingService(repository.engine)
        raw = baseline.read_bytes()
        if len(raw) > 65536 or digest(raw) != baseline_digest:
            raise ValueError("ASC_TRAINING_BASELINE_DIGEST_INVALID")
        self.baseline = json.loads(raw)
        self.baseline_digest = baseline_digest
        self.cached_key: tuple[str, str] | None = None
        self.cached_plan: dict[str, Any] | None = None
        self.submitted = False

    def verify_binding(self, checkpoint: dict[str, Any]) -> None:
        """Legacy cycles keep their existing configuration; new cycles are pinned."""
        if BINDING in checkpoint and checkpoint[BINDING] != self.bridge.binding:
            raise TrainingBlocked("ASC_TRAINING_COMPONENT_BINDING_CHANGED")

    def rollback(self, job: dict[str, Any], plan_digest: str, reason: str) -> None:
        """Persist compensation intent before sending it to the native owner."""
        with self.repository.engine.begin() as connection:
            if not self.service.fence(connection, job):
                return
            connection.execute(
                text(
                    "UPDATE stage_training_cycle SET phase='ROLLBACK_REQUESTED',"
                    "checkpoint=CAST(:checkpoint AS jsonb) || "
                    + RETAIN_BINDING
                    + ",updated_at=now() "
                    "WHERE job_id=:job_id"
                ),
                {**job, "checkpoint": encode({"reason": reason}).decode()},
            )
        self.bridge.decide(job["job_id"], plan_digest, "ROLLBACK")

    def recover(self) -> bool:
        """Compensate orphaned native work after the bounded SQL lease budget."""
        with self.repository.engine.connect() as connection:
            orphan = (
                connection.execute(
                    text(
                        "SELECT c.* FROM stage_training_cycle c "
                        "JOIN stage_training_job j USING(job_id) "
                        "WHERE c.phase NOT IN ('DONE','ROLLED_BACK') "
                        "AND j.state NOT IN ('PENDING','RUNNING') "
                        "ORDER BY c.updated_at LIMIT 1"
                    )
                )
                .mappings()
                .one_or_none()
            )
        if orphan is None:
            return False
        self.verify_binding(orphan["checkpoint"])
        self.bridge.decide(orphan["job_id"], orphan["plan_digest"], "ROLLBACK")
        result = self.bridge.result(orphan["job_id"], orphan["plan_digest"])
        if (
            result is None
            or result.get("state") not in {"ROLLED_BACK", "FAILED"}
            or result.get("baseline_restored") is not True
        ):
            return False
        result = {key: value for key, value in result.items() if key != BINDING}
        with self.repository.engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout='5s'"))
            Queue.lock(connection, "advance-screening:training-request")
            phase = connection.execute(
                text(
                    "SELECT phase FROM stage_training_cycle WHERE job_id=:id FOR UPDATE"
                ),
                {"id": orphan["job_id"]},
            ).scalar_one()
            if phase in TERMINAL:
                return False
            previous = orphan["plan"]["baseline_release"]
            connection.execute(
                text(
                    "UPDATE stage_model_selection SET "
                    "release=CAST(:release AS jsonb),digest=:digest,"
                    "revision=revision+1,selected_at=now() "
                    "WHERE slot=1 AND job_id=:job_id"
                ),
                {
                    "job_id": orphan["job_id"],
                    "release": encode(previous).decode(),
                    "digest": digest(encode(previous)),
                },
            )
            connection.execute(
                text(
                    "UPDATE stage_training_cycle SET phase='ROLLED_BACK',"
                    "checkpoint=CAST(:result AS jsonb) || " + RETAIN_BINDING + ","
                    "updated_at=now() WHERE job_id=:job_id"
                ),
                {"job_id": orphan["job_id"], "result": encode(result).decode()},
            )
        return True

    def advance(self, job: dict[str, Any]) -> bool:
        if not self.service.heartbeat(job):
            return False
        with self.repository.engine.connect() as connection:
            if not self.service.fence(connection, job):
                return False
            Queue.lock(connection, "advance-screening:training-request")
            cycle = (
                connection.execute(
                    text(
                        "SELECT job_id,phase,plan_digest,checkpoint,operator_revision "
                        "FROM stage_training_cycle "
                        "WHERE job_id=:job_id FOR UPDATE"
                    ),
                    job,
                )
                .mappings()
                .one_or_none()
            )
            if cycle is None:
                # Claims and the training hold share this lock. Drain any already
                # leased work before stopping the engine or freezing its baseline.
                if connection.execute(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM stage_job WHERE state='RUNNING' "
                        "AND lease_until>=now())"
                    )
                ).scalar_one():
                    return False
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
                baseline = selected["release"] if selected else self.baseline
                baseline_digest = (
                    selected["digest"] if selected else self.baseline_digest
                )
                if job["baseline_digest"] != baseline_digest:
                    raise TrainingBlocked("ASC_TRAINING_BASELINE_CHANGED")
                seen: set[str] = set()
                seen.update(
                    connection.execute(
                        text(
                            "SELECT DISTINCT item->>'site_id' "
                            "FROM stage_training_cycle c, "
                            "LATERAL jsonb_array_elements(c.plan->'records') item"
                        )
                    ).scalars()
                )
                # The durable training job already holds new claims. Release
                # SQL locks before CPU preparation; keep its lease/health alive.
                connection.commit()
                next_heartbeat = 0.0

                def heartbeat() -> None:
                    nonlocal next_heartbeat
                    if monotonic() >= next_heartbeat:
                        if not self.service.heartbeat(job):
                            raise TrainingBlocked("ASC_TRAINING_LEASE_LOST")
                        from .worker import presence

                        presence(self.repository, "trainer", job["worker_id"])
                        next_heartbeat = monotonic() + 5

                frozen = plan(
                    job,
                    baseline,
                    seen,
                    heartbeat,
                    profile=self.bridge.profile,
                    validation_confirmed=getenv(
                        "AELEV_ASC_LORA_VALIDATION_CONFIRMED", "false"
                    )
                    == "true",
                )
                if not self.service.fence(connection, job):
                    return False
                Queue.lock(connection, "advance-screening:training-request")
                revision = connection.execute(
                    text("SELECT revision FROM process_control WHERE role='worker'")
                ).scalar_one()
                inserted = connection.execute(
                    text(
                        "INSERT INTO stage_training_cycle("
                        "job_id,phase,plan,plan_digest,"
                        "checkpoint,operator_revision) "
                        "SELECT job_id,'SUBMITTED',"
                        "CAST(:plan AS jsonb),:digest,"
                        "CAST(:checkpoint AS jsonb),:revision "
                        "FROM stage_training_job WHERE job_id=:job_id "
                        "AND state='RUNNING' AND worker_id=:worker_id "
                        "AND attempt=:attempt AND lease_until>=clock_timestamp() "
                        "ON CONFLICT(job_id) DO NOTHING "
                        "RETURNING job_id"
                    ),
                    {
                        **job,
                        "plan": encoded(frozen).decode(),
                        "digest": checksum(encoded(frozen)),
                        "revision": revision,
                        "checkpoint": encode({BINDING: self.bridge.binding}).decode(),
                    },
                ).scalar_one_or_none()
                if inserted is None:
                    return False
                connection.commit()
                # Commit the durable hold before making a native request visible.
                return False
            current = dict(cycle)
            key = (job["job_id"], current["plan_digest"])
            if self.cached_key != key:
                loaded = connection.execute(
                    text("SELECT plan FROM stage_training_cycle WHERE job_id=:job_id"),
                    job,
                ).scalar_one()
                if checksum(encoded(loaded)) != current["plan_digest"]:
                    raise TrainingBlocked("ASC_TRAINING_PLAN_DIGEST_MISMATCH")
                self.cached_key, self.cached_plan, self.submitted = key, loaded, False
            assert self.cached_plan is not None
            current["plan"] = self.cached_plan
            connection.commit()
        if current["phase"] in TERMINAL:
            result = {
                key: value
                for key, value in current["checkpoint"].items()
                if key != BINDING
            }
            if current["phase"] == "ROLLED_BACK":
                self.service.finish(
                    job,
                    state="BLOCKED",
                    reason=result.get("reason", "ASC_TRAINING_ROLLED_BACK"),
                    result=result,
                )
            else:
                artifact = encode(
                    {
                        "status": "TRAINED_CANDIDATE",
                        "quality_admitted": False,
                        "training_job_id": job["job_id"],
                        "native_result": result,
                    }
                )
                self.service.finish(
                    job,
                    state="SUCCEEDED",
                    reason=None,
                    result={
                        "artifact_digest": digest(artifact),
                        "quality_admitted": False,
                    },
                    artifact=artifact,
                )
            return True
        self.verify_binding(current["checkpoint"])
        if not self.submitted:
            self.bridge.submit(current["plan"])
            self.submitted = True
        try:
            result = self.bridge.result(job["job_id"], current["plan_digest"])
        except ComponentStateInvalid:
            self.rollback(
                job, current["plan_digest"], "ASC_TRAINING_COMPONENT_STATE_INVALID"
            )
            return False
        if result is None:
            return False
        result = {key: value for key, value in result.items() if key != BINDING}
        state = result.get("state")
        if current["phase"] == "ROLLBACK_REQUESTED":
            self.bridge.decide(job["job_id"], current["plan_digest"], "ROLLBACK")
            if state not in {"ROLLED_BACK", "FAILED"}:
                return False
            result = {**result, "reason": current["checkpoint"]["reason"]}
        if state not in {"COMMITTED", "FAILED", "ROLLED_BACK"} and isinstance(
            state, str
        ):
            with self.repository.engine.begin() as connection:
                if not self.service.fence(connection, job):
                    return False
                connection.execute(
                    text(
                        "UPDATE stage_training_cycle SET phase=:phase,"
                        "checkpoint=CAST(:result AS jsonb) || "
                        + RETAIN_BINDING
                        + ",updated_at=now() "
                        "WHERE job_id=:job_id AND checkpoint "
                        "IS DISTINCT FROM (CAST(:result AS jsonb) || "
                        + RETAIN_BINDING
                        + ")"
                    ),
                    {**job, "phase": state, "result": encode(result).decode()},
                )
        if state == "PREPARED":
            try:
                if (
                    not isinstance(result.get("adapter_sha256"), str)
                    or re.fullmatch(r"[0-9a-f]{64}", result["adapter_sha256"]) is None
                    or result.get("engine_inference_verified") is not True
                    or result.get("holdout_evaluated") is not True
                ):
                    raise ValueError("ASC_TRAINING_COMPONENT_PROOF_INVALID")
                quality = compare(
                    current["plan"]["records"],
                    result["baseline_answers"],
                    result["candidate_answers"],
                )
            except (KeyError, TypeError, ValueError):
                self.rollback(
                    job, current["plan_digest"], "ASC_TRAINING_COMPONENT_PROOF_INVALID"
                )
                return False
            # TODO_MVP is not an admission bypass. Until real validation is
            # confirmed, even a software-valid improved candidate is rolled back.
            admitted = current["plan"]["validation_confirmed"] and quality["improved"]
            if not admitted:
                self.rollback(
                    job,
                    current["plan_digest"],
                    (
                        "ASC_TRAINING_QUALITY_NOT_IMPROVED"
                        if current["plan"]["validation_confirmed"]
                        else "ASC_LORA_REAL_VALIDATION_PENDING"
                    ),
                )
                return False
            if admitted:
                release = dict(current["plan"]["baseline_release"])
                release.update(
                    schema_version="QWEN3_SITE_V4",
                    admission="QUALITY_ADMITTED",
                    routing_policy=relevance_profile.ADMITTED_POLICY,
                    prompt_digest=digest(relevance_profile.SYSTEM.encode()),
                    adapter_sha256=result["adapter_sha256"],
                    training_job_id=job["job_id"],
                    training_corpus_digest=job["corpus_digest"],
                    training_record_count=sum(
                        row["split"] == "TRAIN" for row in current["plan"]["records"]
                    ),
                    admission_scopes=quality["scopes"],
                    model_ref=release["model"] + "+LoRA@" + job["job_id"],
                )
                with self.repository.engine.begin() as connection:
                    if not self.service.fence(connection, job):
                        return False
                    Queue.lock(connection, "advance-screening:training-request")
                    connection.execute(
                        text(
                            "INSERT INTO stage_model_selection(slot,revision,"
                            "job_id,release,digest,previous_release) "
                            "VALUES (1,1,:job_id,CAST(:release AS jsonb),:digest,"
                            "CAST(:previous AS jsonb)) ON CONFLICT(slot) "
                            "DO UPDATE SET revision=stage_model_selection.revision+1,"
                            "job_id=excluded.job_id,release=excluded.release,"
                            "digest=excluded.digest,"
                            "previous_release=excluded.previous_release,"
                            "selected_at=now() "
                            "WHERE stage_model_selection.job_id<>excluded.job_id"
                        ),
                        {
                            **job,
                            "release": encode(release).decode(),
                            "digest": digest(encode(release)),
                            "previous": encode(
                                current["plan"]["baseline_release"]
                            ).decode(),
                        },
                    )
            self.bridge.decide(
                job["job_id"],
                current["plan_digest"],
                "COMMIT" if admitted else "ROLLBACK",
            )
            return False
        if state not in {"ROLLED_BACK", "FAILED", "COMMITTED"}:
            return False
        if state == "COMMITTED":
            if not current["plan"]["validation_confirmed"]:
                self.rollback(
                    job,
                    current["plan_digest"],
                    "ASC_TRAINING_UNCONFIRMED_NATIVE_COMMIT",
                )
                return False
            with self.repository.engine.begin() as connection:
                if not self.service.fence(connection, job):
                    return False
                selected = connection.execute(
                    text(
                        "SELECT digest FROM stage_model_selection "
                        "WHERE job_id=:job_id AND slot=1"
                    ),
                    job,
                ).scalar_one_or_none()
                if selected is None:
                    connection.commit()
                    self.rollback(
                        job, current["plan_digest"], "ASC_TRAINING_SELECTION_NOT_FOUND"
                    )
                    return False
                pending = connection.execute(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM stage_job j "
                        "WHERE j.review_pending AND "
                        "j.state IN ('OPERATOR_REVIEW','FAILED','RUNNING') "
                        "AND NOT EXISTS "
                        "(SELECT 1 FROM stage_assessment a WHERE a.job_id=j.job_id AND "
                        "a.model_digest=:digest AND a.outcome IN "
                        "('ACCEPT','REJECT','REVIEW','FAILED')))"
                    ),
                    {"digest": selected},
                ).scalar_one()
                connection.execute(
                    text(
                        "UPDATE stage_training_cycle SET phase=:phase,"
                        "checkpoint=CAST(:result AS jsonb) || " + RETAIN_BINDING + ","
                        "updated_at=now() WHERE job_id=:job_id"
                    ),
                    {
                        **job,
                        "phase": "RECHECK" if pending else "DONE",
                        "result": encode(result).decode(),
                    },
                )
            if pending:
                return False
            artifact = encode(
                {
                    "status": "TRAINED_CANDIDATE",
                    "quality_admitted": False,
                    "training_job_id": job["job_id"],
                    "native_result": result,
                }
            )
            self.service.finish(
                job,
                state="SUCCEEDED",
                reason=None,
                result={
                    "artifact_digest": digest(artifact),
                    "quality_admitted": False,
                    "selected_release_digest": selected,
                },
                artifact=artifact,
            )
            return True
        reason = result.get("reason", "ASC_LORA_REAL_VALIDATION_PENDING")
        if (
            not isinstance(reason, str)
            or not reason.startswith("ASC_")
            or len(reason) > 128
        ):
            reason = "ASC_TRAINING_COMPONENT_FAILED"
        # The component reports terminal only after restoring and verifying the
        # previous engine. A crash before that leaves the durable hold in place.
        if result.get("baseline_restored") is not True:
            return False
        with self.repository.engine.begin() as connection:
            if not self.service.fence(connection, job):
                return False
            previous = current["plan"]["baseline_release"]
            connection.execute(
                text(
                    "UPDATE stage_model_selection SET "
                    "release=CAST(:release AS jsonb),digest=:digest,"
                    "revision=revision+1,selected_at=now() "
                    "WHERE slot=1 AND job_id=:job_id "
                    "AND digest<>:digest"
                ),
                {
                    **job,
                    "release": encode(previous).decode(),
                    "digest": digest(encode(previous)),
                },
            )
            connection.execute(
                text(
                    "UPDATE stage_training_cycle SET phase='ROLLED_BACK',"
                    "checkpoint=CAST(:result AS jsonb) || "
                    + RETAIN_BINDING
                    + ",updated_at=now() "
                    "WHERE job_id=:job_id"
                ),
                {**job, "result": encode(result).decode()},
            )
        self.service.finish(job, state="BLOCKED", reason=reason, result=result)
        return True
