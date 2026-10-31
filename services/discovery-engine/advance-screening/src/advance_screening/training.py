"""Owned immutable training requests and model-status projections."""

from __future__ import annotations

import json
import uuid
from datetime import UTC
from typing import Any, cast

from sqlalchemy import Connection, Engine, text

from .binary_profile import SYSTEM as BINARY_SYSTEM
from .confidence_profile import SYSTEM as CONFIDENCE_SYSTEM
from .events import digest, encode
from .handoff import site_identity
from .model_input import canonical_language, model_request, normalize_search_text
from .queue import Queue
from .relevance_profile import SYSTEM

MAX_TRAINING_RECORDS = 2000
MAX_CORPUS_BYTES = 32 * 1024**2


class TrainingConflict(ValueError):
    pass


class TrainingService:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    @staticmethod
    def corpus(connection: Connection) -> dict[str, Any]:
        if connection.execute(
            text("SELECT owner FROM stage_identity")
        ).scalar_one() != ("advance-screening"):
            raise ValueError("ASC_TRAINING_FOREIGN_LABEL_OWNER")
        source = """
            FROM stage_operator_decision d JOIN stage_job j ON j.job_id=d.job_id
            WHERE j.result->'operator_decision'->>'decision_id'=d.decision_id
              AND ((d.request->>'action'='ACCEPT'
                    AND d.request->>'reason'='SUBJECT_MATCH')
                OR (d.request->>'action'='REJECT'
                    AND d.request->>'reason'='SUBJECT_MISMATCH'))
        """
        rows = (
            connection.execute(
                text("""
            SELECT count(*) OVER() AS total,
                sum(octet_length((j.context->'features')::text) +
                    COALESCE(octet_length((j.result->'request'->'messages')::text),0))
                    OVER() AS bytes,
                d.decision_id,d.job_id,d.request,d.recorded_at,
                CASE WHEN count(*) OVER()<=:record_limit AND
                    sum(octet_length((j.context->'features')::text)+
                      COALESCE(octet_length((j.result->'request'->'messages')::text),0))
                      OVER()<=:byte_limit
                    AND octet_length((j.result->'request'->'messages')::text)<=65536
                    THEN j.result->'request'->'messages' ELSE NULL END AS messages,
                COALESCE(octet_length((j.result->'request'->'messages')::text)>65536,false)
                    AS messages_too_large,
                CASE WHEN count(*) OVER()<=:record_limit
                    AND sum(octet_length((j.context->'features')::text))
                        OVER()<=:byte_limit
                    AND octet_length((j.context->'features')::text)<=65536 THEN
                    jsonb_build_object('features',j.context->'features',
                        'material_digest',j.context->>'material_digest',
                        'url',j.context->>'url')
                    ELSE NULL END AS context
        """ + source + " ORDER BY d.recorded_at,d.decision_id LIMIT :limit"),
                {
                    "limit": MAX_TRAINING_RECORDS + 1,
                    "record_limit": MAX_TRAINING_RECORDS,
                    "byte_limit": MAX_CORPUS_BYTES,
                },
            )
            .mappings()
            .all()
        )
        total = rows[0]["total"] if rows else 0
        if total > MAX_TRAINING_RECORDS or (
            rows and (rows[0]["bytes"] or 0) > MAX_CORPUS_BYTES
        ):
            summary: dict[str, Any] = {
                "records": [],
                "operator_decisions_total": total,
                "eligible_count": None,
                "excluded_count": None,
                "positive_count": None,
                "negative_count": None,
                "blocker": "ASC_TRAINING_CORPUS_LIMIT",
            }
            return {**summary, "digest": digest(encode(summary))}
        records: list[dict[str, Any]] = []
        excluded = 0
        for row in rows:
            try:
                request = model_request(row["context"])
                if row["messages_too_large"]:
                    excluded += 1
                    continue
                messages = row["messages"]
                if messages is not None:
                    if not isinstance(messages, list):
                        excluded += 1
                        continue
                    items = cast(list[object], messages)
                    if len(items) != 2 or not all(
                        isinstance(item, dict) for item in items
                    ):
                        excluded += 1
                        continue
                    messages = cast(list[dict[str, Any]], items)
                    if messages[0].get("role") != "system" or messages[0].get(
                        "content"
                    ) not in {SYSTEM, BINARY_SYSTEM, CONFIDENCE_SYSTEM}:
                        excluded += 1
                        continue
                    source = json.loads(messages[1]["content"])
                    if (
                        messages[1]["role"] != "user"
                        or source["policy"] != request["profile"]
                        or source["unit"] != "SITE"
                    ):
                        excluded += 1
                        continue
                    request["document"]["text"] = "\n".join(
                        document["text"] for document in source["documents"]
                    )
                    messages = [
                        {"role": "system", "content": SYSTEM},
                        {"role": "user", "content": messages[1]["content"]},
                    ]
                languages = request["document"].get("languages", [])
                if (
                    len(languages) != 1
                    or len(normalize_search_text(request["document"]["text"])) < 120
                ):
                    excluded += 1
                    continue
                language = canonical_language(languages[0])
                site_id, site_url = site_identity(row["context"]["url"])
                records.append(
                    {
                        "label_owner": "advance-screening",
                        "decision_id": row["decision_id"],
                        "job_id": row["job_id"],
                        "site_id": site_id,
                        "site_url": site_url,
                        "label": row["request"]["reason"],
                        "profile_ref": request["profile"]["digest"],
                        "language": language,
                        "request": request,
                        "content_digest": row["context"]["material_digest"],
                        "recorded_at": row["recorded_at"].astimezone(UTC).isoformat(),
                        **(
                            {
                                "training_messages": messages,
                                "source_messages_digest": digest(
                                    encode(row["messages"])
                                ),
                            }
                            if messages is not None
                            else {}
                        ),
                    }
                )
            except (ValueError, KeyError, TypeError):
                excluded += 1
        summary = {
            "records": records,
            "operator_decisions_total": total,
            "eligible_count": len(records),
            "excluded_count": excluded,
            "positive_count": sum(row["label"] == "SUBJECT_MATCH" for row in records),
            "negative_count": sum(
                row["label"] == "SUBJECT_MISMATCH" for row in records
            ),
            "blocker": None,
        }
        if len(encode(summary)) > MAX_CORPUS_BYTES:
            summary.update(
                records=[],
                eligible_count=None,
                excluded_count=None,
                positive_count=None,
                negative_count=None,
                blocker="ASC_TRAINING_CORPUS_LIMIT",
            )
        return {**summary, "digest": digest(encode(summary))}

    @staticmethod
    def public_job(row: Any) -> dict[str, Any] | None:
        if row is None:
            return None
        return {
            key: row[key]
            for key in (
                "job_id",
                "forced",
                "state",
                "reason",
                "corpus_digest",
                "baseline_digest",
                "attempt",
                "result",
                "created_at",
                "finished_at",
            )
        }

    @staticmethod
    def model(connection: Connection) -> dict[str, Any]:
        workers = connection.execute(text("""
            SELECT blocker,model_info FROM stage_runtime_status WHERE role='worker'
              AND heartbeat_at>now()-interval '30 seconds' ORDER BY worker_id
        """)).mappings().all()
        if not workers:
            return {
                "status": "UNAVAILABLE",
                "blocker": "ASC_WORKER_UNAVAILABLE",
                "info": None,
            }
        infos = [row["model_info"] for row in workers if row["model_info"] is not None]
        consistent = (
            len(infos) == len(workers)
            and len({item["bundle_digest"] for item in infos}) == 1
        )
        if consistent and all(row["blocker"] is None for row in workers):
            if infos[0].get("admission_status") == "REVIEW_ONLY":
                return {
                    "status": "REVIEW_ONLY",
                    "info": infos[0],
                    "blocker": "ASC_QWEN_QUALITY_NOT_ADMITTED",
                }
            if infos[0].get("admission_status") == "STAND_HEURISTIC":
                return {"status": "STAND_HEURISTIC", "info": infos[0], "blocker": None}
            return {"status": "ADMITTED", "blocker": None, "info": infos[0]}
        blocker = next(
            (row["blocker"] for row in workers if row["blocker"]),
            "ASC_MODEL_VERSIONS_CONFLICT",
        )
        return {
            "status": "MISSING" if blocker == "ASC_MODEL_NOT_CONFIGURED" else "BLOCKED",
            "blocker": blocker,
            "info": infos[0] if consistent else None,
        }

    def status(self) -> dict[str, Any]:
        with self.engine.connect().execution_options(
            isolation_level="REPEATABLE READ"
        ) as connection:
            connection.execute(text("SET LOCAL statement_timeout='5s'"))
            corpus = self.corpus(connection)
            latest = (
                connection.execute(
                    text(
                        "SELECT * FROM stage_training_job "
                        "ORDER BY created_at DESC,job_id DESC LIMIT 1"
                    )
                )
                .mappings()
                .one_or_none()
            )
            trainer = connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM stage_runtime_status "
                    "WHERE role='trainer' AND heartbeat_at>now()-interval '30 seconds')"
                )
            ).scalar_one()
            cycle = (
                connection.execute(
                    text(
                        "SELECT job_id,phase,updated_at,"
                        "coalesce(checkpoint->>'coordinator_error',"
                        "checkpoint->>'reason') AS reason,"
                        "plan->'validation_confirmed' AS validation_confirmed "
                        "FROM stage_training_cycle "
                        "ORDER BY updated_at DESC LIMIT 1"
                    )
                )
                .mappings()
                .one_or_none()
            )
            return {
                "owner": "advance-screening",
                "model": self.model(connection),
                "labels": {
                    key: value for key, value in corpus.items() if key != "records"
                },
                "training": {
                    "validation_todo": (
                        None
                        if cycle and cycle["validation_confirmed"] is True
                        else "TODO_MVP_ASC_LORA_REAL_VALIDATION"
                    ),
                    "cycle": dict(cycle) if cycle else None,
                    "trainer_available": trainer,
                    "latest": self.public_job(latest),
                    "active": (
                        latest is not None and latest["state"] in {"PENDING", "RUNNING"}
                    )
                    or (
                        cycle is not None
                        and cycle["phase"] not in {"DONE", "ROLLED_BACK"}
                    ),
                },
            }

    def request(
        self,
        *,
        actor: str,
        idempotency_key: str,
        expected_corpus_digest: str,
        forced: bool = True,
    ) -> dict[str, Any]:
        request_digest = digest(
            encode(
                {
                    "actor": actor,
                    "expected_corpus_digest": expected_corpus_digest,
                    "forced": forced,
                }
            )
        )
        with self.engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout='5s'"))
            Queue.lock(connection, "advance-screening:training-request")
            previous = (
                connection.execute(
                    text("SELECT * FROM stage_training_job WHERE idempotency_key=:key"),
                    {"key": idempotency_key},
                )
                .mappings()
                .one_or_none()
            )
            if previous is not None:
                if previous["request_digest"] != request_digest:
                    raise TrainingConflict("ASC_TRAINING_IDEMPOTENCY_CONFLICT")
                return self.public_job(previous) or {}
            if connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM stage_training_job "
                    "WHERE state IN ('PENDING','RUNNING')) OR EXISTS("
                    "SELECT 1 FROM stage_training_cycle "
                    "WHERE phase NOT IN ('DONE','ROLLED_BACK'))"
                )
            ).scalar_one():
                raise TrainingConflict("ASC_TRAINING_ALREADY_ACTIVE")
            corpus = self.corpus(connection)
            if corpus["digest"] != expected_corpus_digest:
                raise TrainingConflict("ASC_TRAINING_CORPUS_CHANGED")
            baseline = connection.execute(
                text("SELECT digest FROM stage_model_selection WHERE slot=1")
            ).scalar_one_or_none()
            if baseline is None:
                baseline = connection.execute(
                    text(
                        "SELECT model_info->>'bundle_digest' FROM stage_runtime_status "
                        "WHERE role='worker' AND model_info IS NOT NULL "
                        "ORDER BY heartbeat_at DESC LIMIT 1"
                    )
                ).scalar_one_or_none()
            job_id = str(uuid.uuid4())
            row = (
                connection.execute(
                    text("""
                INSERT INTO stage_training_job(job_id,idempotency_key,
                    request_digest,actor,forced,
                    state,corpus_digest,corpus,baseline_digest)
                VALUES (:id,:key,:hash,:actor,:forced,'PENDING',:digest,
                    CAST(:corpus AS jsonb),:baseline)
                RETURNING *
            """),
                    {
                        "id": job_id,
                        "key": idempotency_key,
                        "hash": request_digest,
                        "actor": actor,
                        "forced": forced,
                        "digest": corpus["digest"],
                        "corpus": encode(corpus).decode(),
                        "baseline": baseline,
                    },
                )
                .mappings()
                .one()
            )
            return self.public_job(row) or {}

    def automatic_request(self) -> bool:
        """One attempt per immutable corpus after 500 new own decisions."""
        with self.engine.connect() as connection:
            connection.execute(text("SET LOCAL statement_timeout='5s'"))
            if connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM stage_training_job "
                    "WHERE state IN ('PENDING','RUNNING')) OR EXISTS(SELECT 1 "
                    "FROM stage_training_cycle "
                    "WHERE phase NOT IN ('DONE','ROLLED_BACK'))"
                )
            ).scalar_one():
                return False
            corpus = self.corpus(connection)
            latest = connection.execute(
                text(
                    "SELECT j.corpus FROM stage_training_job j "
                    "WHERE j.state='SUCCEEDED' OR EXISTS(SELECT 1 "
                    "FROM stage_training_cycle c WHERE c.job_id=j.job_id "
                    "AND c.checkpoint ? 'candidate_answers') "
                    "ORDER BY j.created_at DESC,j.job_id DESC LIMIT 1"
                )
            ).scalar_one_or_none()
            seen: set[str] = (
                {row["decision_id"] for row in latest["records"]} if latest else set()
            )
            fresh = [row for row in corpus["records"] if row["decision_id"] not in seen]
            if corpus["blocker"] or len(fresh) < 500:
                return False
            if connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM stage_training_job "
                    "WHERE NOT forced AND corpus_digest=:digest)"
                ),
                {"digest": corpus["digest"]},
            ).scalar_one():
                return False
        try:
            self.request(
                actor="advance-screening:automatic-trainer",
                forced=False,
                idempotency_key="auto:" + corpus["digest"],
                expected_corpus_digest=corpus["digest"],
            )
        except TrainingConflict:
            return False
        return True

    def job(self, job_id: str) -> dict[str, Any]:
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    text("SELECT * FROM stage_training_job WHERE job_id=:id"),
                    {"id": job_id},
                )
                .mappings()
                .one_or_none()
            )
            value = self.public_job(row)
            if value is None:
                raise KeyError(job_id)
            return value

    def claim(self, worker_id: str) -> dict[str, Any] | None:
        with self.engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout='5s'"))
            connection.execute(text("""
                UPDATE stage_training_job SET state='FAILED',
                    reason='ASC_TRAINING_RETRIES_EXHAUSTED',
                    worker_id=NULL,lease_until=NULL,finished_at=now()
                WHERE state='RUNNING' AND lease_until<now() AND attempt>=3
            """))
            row = (
                connection.execute(
                    text("""
                WITH next AS (SELECT job_id FROM stage_training_job
                    WHERE state='PENDING'
                    OR (state='RUNNING' AND lease_until<now() AND attempt<3)
                    ORDER BY created_at,job_id FOR UPDATE SKIP LOCKED LIMIT 1)
                UPDATE stage_training_job j SET state='RUNNING',attempt=attempt+1,
                    worker_id=:worker,lease_until=now()+interval '120 seconds'
                FROM next WHERE j.job_id=next.job_id RETURNING j.*
            """),
                    {"worker": worker_id},
                )
                .mappings()
                .one_or_none()
            )
            return dict(row) if row is not None else None

    @staticmethod
    def fence(connection: Connection, job: dict[str, Any]) -> bool:
        connection.execute(text("SET LOCAL statement_timeout='5s'"))
        return (
            connection.execute(
                text("""
            UPDATE stage_training_job
            SET lease_until=clock_timestamp()+interval '120 seconds'
            WHERE job_id=:job_id AND worker_id=:worker_id AND attempt=:attempt
              AND state='RUNNING' AND lease_until>=clock_timestamp()
            RETURNING job_id
        """),
                job,
            ).scalar_one_or_none()
            is not None
        )

    def heartbeat(self, job: dict[str, Any]) -> bool:
        with self.engine.begin() as connection:
            return self.fence(connection, job)

    def finish(
        self,
        job: dict[str, Any],
        *,
        state: str,
        reason: str | None,
        result: dict[str, Any] | None = None,
        artifact: bytes | None = None,
    ) -> bool:
        if state not in {"SUCCEEDED", "BLOCKED", "FAILED"} or (
            state == "SUCCEEDED"
        ) != (artifact is not None and result is not None):
            raise ValueError("ASC_TRAINING_RESULT_INVALID")
        if artifact is not None:
            package = json.loads(artifact)
            if (
                result is None
                or result.get("quality_admitted") is not False
                or result.get("artifact_digest") != digest(artifact)
                or package.get("status") != "TRAINED_CANDIDATE"
                or package.get("quality_admitted") is not False
                or package.get("training_job_id") != job["job_id"]
            ):
                raise ValueError("ASC_TRAINING_CANDIDATE_INVALID")
        with self.engine.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout='5s'"))
            row = connection.execute(
                text("""
                UPDATE stage_training_job SET state=:state,reason=:reason,
                    result=CAST(:result AS jsonb),
                    finished_at=now(),worker_id=NULL,lease_until=NULL
                WHERE job_id=:job_id AND worker_id=:worker_id AND attempt=:attempt
                    AND state='RUNNING' AND lease_until>=clock_timestamp()
                RETURNING job_id
            """),
                {
                    **job,
                    "state": state,
                    "reason": reason,
                    "result": encode(result).decode() if result is not None else None,
                },
            ).scalar_one_or_none()
            if row is None:
                return False
            if artifact is not None:
                connection.execute(
                    text(
                        "INSERT INTO stage_training_artifact(job_id,digest,payload) "
                        "VALUES (:id,:digest,:raw)"
                    ),
                    {"id": job["job_id"], "digest": digest(artifact), "raw": artifact},
                )
            return True
