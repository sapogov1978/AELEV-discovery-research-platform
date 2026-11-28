"""Owner-local research cursors and fenced, immutable dispatch checkpoints."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import SQLAlchemyError

from . import compute_journal
from .contracts import SHA256, digest, encode, validate_model_output
from .policy_projection import validate_subject_snapshot
from .publication_review import bind_result as bind_publication_review
from .research import Document, ResearchResult, verify_evidence
from .research_batches import CachedResource, ResearchCursor, cached_robots_fresh
from .storage import Lease, save_document_snapshot
from .user_policy_binding import USER_SOURCES, read_user_policy_binding

CONTEXT_FIELDS = frozenset(
    {
        "subject_snapshot",
        "quality_feedback",
        "operator_selection",
        "semantic_profile",
        "instruction_digest",
        "release_digest",
        "provider_image_digest",
    }
)


@dataclass(frozen=True)
class ResearchSession:
    context: dict[str, object]
    cursor: ResearchCursor


def _decoded(value: object) -> dict[str, Any]:
    result = json.loads(bytes(cast(bytes, value)))
    if not isinstance(result, dict):
        raise ValueError("DSS_RESEARCH_STATE_INVALID")
    return cast(dict[str, Any], result)


def _session_id(lease: Lease) -> str:
    return digest(
        encode(
            {
                "job_id": lease.job_id,
                "selection_source": lease.selection_source,
                "selection_id": lease.selection_id,
            }
        )
    )


def _parameters(lease: Lease) -> dict[str, object]:
    return {
        "session": _session_id(lease),
        "job": lease.job_id,
        "attempt": lease.attempt,
        "worker": lease.worker_id,
    }


def _document(row: dict[str, Any]) -> Document:
    projection = cast(dict[str, Any], row["projection"])
    body = bytes(cast(bytes, row["body"]))
    if digest(body) != row["body_digest"]:
        raise ValueError("DSS_RESEARCH_CACHED_SOURCE_INVALID")
    return Document(
        url=row["url"],
        status=row["status"],
        headers=row["headers"],
        body=body,
        content_type=row["content_type"],
        content_digest=row["body_digest"],
        text=projection["text"],
        links=tuple(projection["links"]),
        depth=projection["depth"],
        truncated=projection["truncated"],
        projection_limited=projection["projection_limited"],
        blocker=projection["blocker"],
        snapshot_id=row["snapshot_id"],
    )


class ResearchState:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def _authority(self, connection: Connection, lease: Lease) -> dict[str, object]:
        """Keep existing job-row ordering; never add an acceptance/Scope lock."""
        row = (
            connection.execute(
                text(
                    "SELECT j.*,a.target_url,a.policy_ref source_scope_ref,"
                    "a.admission_source,a.override_previous_stages "
                    "FROM deep_job j JOIN deep_acceptance a USING(acceptance_id) "
                    "WHERE j.job_id=:job AND j.attempt=:attempt "
                    "AND j.worker_id=:worker AND j.state='RUNNING' "
                    "AND j.lease_until>=now() AND a.active FOR UPDATE OF j"
                ),
                _parameters(lease),
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise ValueError("DSS_WORK_LEASE_LOST")
        if any(
            row[field] != value
            for field, value in {
                "acceptance_id": lease.acceptance_id,
                "target_id": lease.target_id,
                "target_url": lease.target_url,
                "source_scope_ref": lease.policy_ref,
                "admission_source": lease.admission_source,
            }.items()
        ):
            raise ValueError("DSS_RESEARCH_SOURCE_BINDING_CONFLICT")
        guidance = (
            connection.execute(
                text(
                    "SELECT decision_id,payload FROM deep_operator_guidance "
                    "WHERE job_id=:job ORDER BY guidance_version DESC LIMIT 1"
                ),
                {"job": lease.job_id},
            )
            .mappings()
            .one_or_none()
        )
        if (
            guidance is None
            and (
                lease.selection_source != "MODEL"
                or lease.selection_id is not None
                or lease.operator_guidance is not None
            )
        ) or (
            guidance is not None
            and (
                lease.selection_source != "OPERATOR"
                or guidance["decision_id"] != lease.selection_id
                or guidance["payload"] != lease.operator_guidance
            )
        ):
            raise ValueError("DSS_RESEARCH_SELECTION_CONFLICT")
        policy_ref = lease.effective_policy_ref or lease.policy_ref
        if lease.admission_source not in USER_SOURCES and lease.effective_policy_ref:
            raise ValueError("DSS_RESEARCH_SOURCE_BINDING_CONFLICT")
        snapshot = connection.execute(
            text("SELECT snapshot FROM deep_policy_context WHERE policy_ref=:policy"),
            {"policy": policy_ref},
        ).scalar_one_or_none()
        conflict = connection.execute(
            text(
                "SELECT EXISTS(SELECT 1 FROM deep_policy_context_conflict "
                "WHERE policy_ref=:policy)"
            ),
            {"policy": policy_ref},
        ).scalar_one()
        if snapshot is None or conflict:
            raise ValueError("DSS_POLICY_CONTEXT_CONFLICT")
        subject = validate_subject_snapshot(snapshot)
        review_required = False
        request_id: str | None = None
        if lease.worker_id.startswith("single-step:"):
            request_id = str(UUID(lease.worker_id.removeprefix("single-step:")))
            step = connection.execute(
                text(
                    "SELECT request_digest FROM deep_single_step WHERE "
                    "request_id=:request AND job_id=:job AND state='RUNNING'"
                ),
                {"request": request_id, "job": lease.job_id},
            ).scalar_one_or_none()
            if step is None:
                raise ValueError("DSS_RESEARCH_STEP_NOT_AUTHORIZED")
            review = connection.execute(
                text(
                    "SELECT state FROM deep_publication_review WHERE "
                    "step_request_id=:request AND job_id=:job FOR UPDATE"
                ),
                {"request": request_id, "job": lease.job_id},
            ).scalar_one_or_none()
            if review is not None and review != "AWAITING_RESULT":
                raise ValueError("DSS_RESEARCH_PUBLICATION_HOLD_LOST")
            review_required = review == "AWAITING_RESULT"
        if lease.admission_source in USER_SOURCES:
            binding = read_user_policy_binding(connection, lease.job_id)
            if binding is None or request_id is None or not review_required:
                raise ValueError("DSS_USER_POLICY_STEP_NOT_AUTHORIZED")
            scope = (
                connection.execute(
                    text(
                        "SELECT mode,list_digest FROM deep_scope_state "
                        "WHERE scope_id='discovery'"
                    )
                )
                .mappings()
                .one()
            )
            authorized = connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM deep_user_policy_step u "
                    "JOIN deep_single_step s ON s.request_id=u.request_id "
                    "AND s.request_digest=u.request_digest AND s.job_id=u.job_id "
                    "WHERE u.request_id=:request AND u.job_id=:job "
                    "AND u.binding_digest=:binding AND s.state='RUNNING')"
                ),
                {
                    "request": request_id,
                    "job": lease.job_id,
                    "binding": binding["binding_digest"],
                },
            ).scalar_one()
            if (
                not authorized
                or binding["policy_ref"] != policy_ref
                or scope["mode"] not in {"USER_LIST", "INTERNET_AND_USER_LIST"}
                or scope["list_digest"] != lease.policy_ref
            ):
                raise ValueError("DSS_USER_POLICY_STEP_NOT_AUTHORIZED")
        return {
            "job_id": lease.job_id,
            "acceptance_id": lease.acceptance_id,
            "target_id": lease.target_id,
            "target_url": lease.target_url,
            "source_scope_ref": lease.policy_ref,
            "policy_ref": policy_ref,
            "subject_snapshot": subject,
            "selection_source": lease.selection_source,
            "selection_id": lease.selection_id,
            "review_required": review_required,
        }

    def _session(
        self, connection: Connection, lease: Lease
    ) -> tuple[dict[str, Any], dict[str, Any], ResearchCursor]:
        authority = self._authority(connection, lease)
        row = (
            connection.execute(
                text(
                    "SELECT * FROM deep_research_session "
                    "WHERE session_id=:session FOR UPDATE"
                ),
                _parameters(lease),
            )
            .mappings()
            .one_or_none()
        )
        if row is None or row["state"] != "ACTIVE":
            raise ValueError("DSS_RESEARCH_SESSION_NOT_ACTIVE")
        value = dict(row)
        frozen = _decoded(value["context_body"])
        source = cast(dict[str, object], frozen["source"])
        if any(
            authority[key] != val
            for key, val in source.items()
            if key != "review_required"
        ):
            raise ValueError("DSS_RESEARCH_SOURCE_BINDING_CONFLICT")
        if source["review_required"] and not authority["review_required"]:
            raise ValueError("DSS_RESEARCH_PUBLICATION_HOLD_LOST")
        return value, frozen, ResearchCursor.from_value(_decoded(value["cursor_body"]))

    def _no_pending(self, connection: Connection, lease: Lease) -> None:
        if connection.execute(
            text(
                "SELECT EXISTS(SELECT 1 FROM deep_compute_submission WHERE job_id=:job "
                "AND state IN ('SENDING','RECEIVED','UNKNOWN'))"
            ),
            {"job": lease.job_id},
        ).scalar_one():
            raise ValueError(compute_journal.BLOCKER)

    def open(
        self, lease: Lease, context: dict[str, object], cursor: ResearchCursor
    ) -> ResearchSession:
        cursor = ResearchCursor.from_value(cursor.to_value())
        if (
            frozenset(context) != CONTEXT_FIELDS
            or cursor.target_url != lease.target_url
        ):
            raise ValueError("DSS_RESEARCH_CONTEXT_INVALID")
        for key in ("instruction_digest", "release_digest", "provider_image_digest"):
            if not isinstance(context[key], str) or not SHA256.fullmatch(
                cast(str, context[key])
            ):
                raise ValueError("DSS_RESEARCH_CONTEXT_INVALID")
        with self.engine.begin() as connection:
            authority = self._authority(connection, lease)
            self._no_pending(connection, lease)
            if context["subject_snapshot"] != authority["subject_snapshot"]:
                raise ValueError("DSS_RESEARCH_POLICY_BINDING_CONFLICT")
            row = (
                connection.execute(
                    text(
                        "SELECT * FROM deep_research_session "
                        "WHERE session_id=:session FOR UPDATE"
                    ),
                    _parameters(lease),
                )
                .mappings()
                .one_or_none()
            )
            if row is not None:
                _, frozen, saved = self._session(connection, lease)
                model = cast(dict[str, object], frozen["model"])
                if any(
                    model[key] != context[key]
                    for key in CONTEXT_FIELDS - {"quality_feedback"}
                ):
                    raise ValueError("DSS_RESEARCH_CONTEXT_CONFLICT")
                return ResearchSession(model, saved)
            connection.execute(
                text(
                    "UPDATE deep_research_session SET state='SUPERSEDED',"
                    "updated_at=now() "
                    "WHERE job_id=:job AND state='ACTIVE'"
                ),
                {"job": lease.job_id},
            )
            body = encode(
                {
                    "source": authority,
                    "model": context,
                    "observed_at": cursor.observed_at,
                }
            )
            cursor_body = encode(cursor.to_value())
            connection.execute(
                text(
                    "INSERT INTO deep_research_session(session_id,job_id,"
                    "selection_source,selection_id,context_body,context_digest,"
                    "cursor_body,cursor_digest,batch_ordinal) "
                    "VALUES(:session,:job,:source,:selection,:body,:digest,"
                    ":cursor,:cursor_digest,:ordinal)"
                ),
                {
                    **_parameters(lease),
                    "source": lease.selection_source,
                    "selection": lease.selection_id,
                    "body": body,
                    "digest": digest(body),
                    "cursor": cursor_body,
                    "cursor_digest": digest(cursor_body),
                    "ordinal": cursor.batch_ordinal,
                },
            )
            return ResearchSession(
                cast(dict[str, object], _decoded(encode(context))), cursor
            )

    def renew_lease(self, lease: Lease) -> bool:
        try:
            with self.engine.begin() as connection:
                connection.execute(text("SET LOCAL statement_timeout='5s'"))
                self._session(connection, lease)
                updated = connection.execute(
                    text(
                        "UPDATE deep_job SET lease_until=now()+interval '300 seconds' "
                        "WHERE job_id=:job AND attempt=:attempt AND worker_id=:worker "
                        "AND state='RUNNING' AND lease_until>=now() RETURNING job_id"
                    ),
                    _parameters(lease),
                ).scalar_one_or_none()
                return updated is not None
        except ValueError:
            return False

    def suspend(self, lease: Lease, reason: str) -> None:
        """Yield at a saved boundary without consuming a technical failure."""
        if not reason.strip() or len(reason) > 120:
            raise ValueError("DSS_RESEARCH_SUSPEND_REASON_INVALID")
        with self.engine.begin() as connection:
            self._session(connection, lease)
            self._no_pending(connection, lease)
            connection.execute(
                text(
                    "UPDATE deep_job SET state='PENDING',worker_id=NULL,"
                    "lease_until=NULL,"
                    "error_code=:reason,revision=revision+1 WHERE job_id=:job "
                    "AND attempt=:attempt AND worker_id=:worker AND state='RUNNING'"
                ),
                {**_parameters(lease), "reason": reason},
            )

    def _resource(
        self, connection: Connection, lease: Lease, kind: str, url: str
    ) -> dict[str, Any] | None:
        row = (
            connection.execute(
                text(
                    "SELECT d.*,r.fetched_at FROM deep_research_resource r "
                    "JOIN deep_document_snapshot d USING(snapshot_id) "
                    "WHERE r.session_id=:session AND r.kind=:kind AND r.url=:url "
                    "AND d.job_id=:job AND d.target_id=:target AND d.kind=:kind"
                ),
                {
                    **_parameters(lease),
                    "target": lease.target_id,
                    "kind": kind,
                    "url": url,
                },
            )
            .mappings()
            .one_or_none()
        )
        return dict(row) if row is not None else None

    def load_resource(self, lease: Lease, kind: str, url: str) -> CachedResource | None:
        with self.engine.begin() as connection:
            self._session(connection, lease)
            row = self._resource(connection, lease, kind, url)
            if row is None:
                return None
            return CachedResource(
                _document(row), cast(datetime, row["fetched_at"]).isoformat()
            )

    def _save_cursor(
        self, connection: Connection, lease: Lease, cursor: ResearchCursor
    ) -> None:
        cursor = ResearchCursor.from_value(cursor.to_value())
        _, _, previous = self._session(connection, lease)
        if (cursor.target_url, cursor.observed_at, cursor.batch_ordinal) != (
            previous.target_url,
            previous.observed_at,
            previous.batch_ordinal,
        ):
            raise ValueError("DSS_RESEARCH_CURSOR_CONFLICT")
        if (
            cursor.total_requests < previous.total_requests
            or cursor.maximum_depth_reached < previous.maximum_depth_reached
            or cursor.batch_start_omissions != previous.batch_start_omissions
            or cursor.omissions[: len(previous.omissions)] != previous.omissions
            or not set(previous.seen_urls).issubset(cursor.seen_urls)
            or not set(previous.completed_urls).issubset(cursor.completed_urls)
            or not set(previous.source_identities).issubset(cursor.source_identities)
        ):
            raise ValueError("DSS_RESEARCH_CURSOR_CONFLICT")
        raw = encode(cursor.to_value())
        connection.execute(
            text(
                "UPDATE deep_research_session SET cursor_body=:body,"
                "cursor_digest=:digest,"
                "updated_at=now() WHERE session_id=:session AND state='ACTIVE'"
            ),
            {**_parameters(lease), "body": raw, "digest": digest(raw)},
        )

    def save_cursor(self, lease: Lease, cursor: ResearchCursor) -> None:
        with self.engine.begin() as connection:
            self._session(connection, lease)
            self._no_pending(connection, lease)
            self._save_cursor(connection, lease, cursor)

    def record_resource(
        self,
        lease: Lease,
        kind: str,
        document: Document,
        fetched_at: str,
        cursor: ResearchCursor,
    ) -> Document:
        observed = datetime.fromisoformat(fetched_at)
        if observed.tzinfo is None or observed > datetime.now(UTC):
            raise ValueError("DSS_RESEARCH_FETCH_TIME_INVALID")
        with self.engine.begin() as connection:
            self._session(connection, lease)
            self._no_pending(connection, lease)
            previous = self._resource(connection, lease, kind, document.url)
            if previous is not None and kind == "DOCUMENT":
                cached = _document(previous)
                if (
                    cached.content_digest,
                    cached.content_type,
                    cached.status,
                    cached.projection(),
                ) != (
                    document.content_digest,
                    document.content_type,
                    document.status,
                    document.projection(),
                ):
                    raise ValueError("DSS_SOURCE_CHANGED_DURING_RESEARCH")
                self._save_cursor(connection, lease, cursor)
                return cached
            if previous is not None and cached_robots_fresh(
                CachedResource(
                    _document(previous),
                    cast(datetime, previous["fetched_at"]).isoformat(),
                ),
                observed,
            ):
                cached = _document(previous)
                if (
                    cached.content_digest != document.content_digest
                    or cached.projection() != document.projection()
                ):
                    raise ValueError("DSS_RESEARCH_ROBOTS_REFRESH_TOO_EARLY")
                self._save_cursor(connection, lease, cursor)
                return cached
            if previous is not None and observed < cast(
                datetime, previous["fetched_at"]
            ):
                raise ValueError("DSS_RESEARCH_FETCH_TIME_CONFLICT")
            identifier = save_document_snapshot(connection, lease, document, kind)
            connection.execute(
                text(
                    "INSERT INTO deep_research_resource(session_id,kind,url,"
                    "snapshot_id,fetched_at) VALUES(:session,:kind,:url,:snapshot,"
                    ":stamp) ON CONFLICT(session_id,kind,url) DO UPDATE "
                    "SET snapshot_id=EXCLUDED.snapshot_id,"
                    "fetched_at=EXCLUDED.fetched_at"
                ),
                {
                    **_parameters(lease),
                    "kind": kind,
                    "url": document.url,
                    "snapshot": identifier,
                    "stamp": observed,
                },
            )
            self._save_cursor(connection, lease, cursor)
            return replace(document, snapshot_id=identifier)

    def _input(
        self,
        connection: Connection,
        lease: Lease,
        frozen: dict[str, Any],
        cursor: ResearchCursor,
        task_input: dict[str, object],
    ) -> tuple[Document, ...]:
        model = cast(dict[str, object], frozen["model"])
        expected = {
            "target_url": lease.target_url,
            "observed_at": cursor.observed_at,
            **{
                key: model[key]
                for key in (
                    "subject_snapshot",
                    "quality_feedback",
                    "operator_selection",
                    "semantic_profile",
                    "instruction_digest",
                )
            },
        }
        if any(task_input.get(key) != value for key, value in expected.items()):
            raise ValueError("DSS_RESEARCH_MODEL_INPUT_CONFLICT")
        documents: list[Document] = []
        for url in cursor.batch_urls:
            row = self._resource(connection, lease, "DOCUMENT", url)
            if row is None:
                raise ValueError("DSS_RESEARCH_BATCH_RESOURCE_MISSING")
            document = _document(row)
            if document.usable:
                documents.append(document)
        if task_input.get("documents") != [
            document.model_value() for document in documents
        ]:
            raise ValueError("DSS_RESEARCH_MODEL_DOCUMENT_CONFLICT")
        if len(encode(task_input)) > 1048576:
            raise ValueError("DSS_RESEARCH_MODEL_INPUT_TOO_LARGE")
        return tuple(documents)

    def stage_batch(
        self, lease: Lease, cursor: ResearchCursor, task_input: dict[str, object]
    ) -> int:
        with self.engine.begin() as connection:
            _, frozen, saved = self._session(connection, lease)
            self._no_pending(connection, lease)
            if saved.to_value() != cursor.to_value():
                raise ValueError("DSS_RESEARCH_CURSOR_CONFLICT")
            self._input(connection, lease, frozen, cursor, task_input)
            raw = encode(task_input)
            previous = (
                connection.execute(
                    text(
                        "SELECT * FROM deep_research_batch "
                        "WHERE job_id=:job AND attempt=:attempt"
                    ),
                    _parameters(lease),
                )
                .mappings()
                .one_or_none()
            )
            if previous is not None:
                if (
                    previous["session_id"] != _session_id(lease)
                    or previous["batch_ordinal"] != cursor.batch_ordinal
                    or previous["input_digest"] != digest(raw)
                    or bytes(previous["input_body"]) != raw
                    or previous["state"] != "PREPARED"
                ):
                    raise ValueError("DSS_RESEARCH_BATCH_CONFLICT")
                return cursor.batch_ordinal
            connection.execute(
                text(
                    "INSERT INTO deep_research_batch(session_id,job_id,batch_ordinal,"
                    "attempt,input_body,input_digest) VALUES(:session,:job,:ordinal,"
                    ":attempt,:body,:digest)"
                ),
                {
                    **_parameters(lease),
                    "ordinal": cursor.batch_ordinal,
                    "body": raw,
                    "digest": digest(raw),
                },
            )
            return cursor.batch_ordinal

    def _received(
        self,
        connection: Connection,
        lease: Lease,
        batch_ordinal: int,
        task_input: dict[str, object],
        response: dict[str, object],
        result: dict[str, object],
    ) -> tuple[dict[str, Any], ResearchCursor]:
        _, frozen, cursor = self._session(connection, lease)
        batch = (
            connection.execute(
                text(
                    "SELECT * FROM deep_research_batch WHERE session_id=:session "
                    "AND batch_ordinal=:ordinal AND attempt=:attempt FOR UPDATE"
                ),
                {**_parameters(lease), "ordinal": batch_ordinal},
            )
            .mappings()
            .one_or_none()
        )
        if (
            batch is None
            or batch["state"] != "PREPARED"
            or batch_ordinal != cursor.batch_ordinal
            or bytes(batch["input_body"]) != encode(task_input)
        ):
            raise ValueError("DSS_RESEARCH_BATCH_CONFLICT")
        submission = (
            connection.execute(
                text(
                    "SELECT * FROM deep_compute_submission WHERE job_id=:job AND "
                    "attempt=:attempt AND worker_id=:worker FOR UPDATE"
                ),
                _parameters(lease),
            )
            .mappings()
            .one_or_none()
        )
        if (
            submission is None
            or submission["state"] != "RECEIVED"
            or submission["response_body"] is None
            or bytes(submission["response_body"]) != encode(response)
            or submission["response_digest"] != digest(encode(response))
        ):
            raise ValueError(compute_journal.BLOCKER)
        if connection.execute(
            text(
                "SELECT EXISTS(SELECT 1 FROM deep_compute_submission "
                "WHERE job_id=:job AND attempt<>:attempt "
                "AND state IN ('SENDING','RECEIVED','UNKNOWN'))"
            ),
            _parameters(lease),
        ).scalar_one():
            raise ValueError(compute_journal.BLOCKER)
        envelope = _decoded(submission["request_body"])
        model = cast(dict[str, object], frozen["model"])
        if (
            envelope.get("input") != task_input
            or envelope.get("release_digest") != model["release_digest"]
            or response.get("release_digest") != model["release_digest"]
            or response.get("request_id") != envelope.get("request_id")
        ):
            raise ValueError("DSS_RESEARCH_SUBMISSION_CONFLICT")
        documents = self._input(connection, lease, frozen, cursor, task_input)
        validated = validate_model_output(
            response.get("output"),
            site_url=lease.target_url,
            semantic_profile=cast(str, model["semantic_profile"]),
        )
        if validated != result:
            raise ValueError("DSS_RESEARCH_RESULT_CONFLICT")
        verify_evidence(
            result,
            ResearchResult(
                documents,
                len(cursor.seen_urls),
                False,
                semantic_profile=cast(str, model["semantic_profile"]),
            ),
        )
        return dict(batch), cursor

    def _apply_batch(
        self,
        connection: Connection,
        lease: Lease,
        ordinal: int,
        response: dict[str, object],
        result: dict[str, object],
        *,
        final: bool,
    ) -> None:
        raw = encode(result)
        connection.execute(
            text(
                "UPDATE deep_research_batch SET state=:state,response_digest=:response,"
                "result_body=:body,result_digest=:digest,next_attempt=:next,"
                "applied_at=now() WHERE session_id=:session "
                "AND batch_ordinal=:ordinal AND attempt=:attempt "
                "AND state='PREPARED'"
            ),
            {
                **_parameters(lease),
                "ordinal": ordinal,
                "state": "FINAL" if final else "APPLIED",
                "response": digest(encode(response)),
                "body": raw,
                "digest": digest(raw),
                "next": None if final else lease.attempt + 1,
            },
        )

    def _already_checkpointed(
        self,
        connection: Connection,
        lease: Lease,
        ordinal: int,
        task_input: dict[str, object],
        response: dict[str, object],
        result: dict[str, object],
    ) -> Lease | None:
        # Lock the current job before looking at the checkpoint, including replay.
        row = connection.execute(
            text("SELECT attempt FROM deep_job WHERE job_id=:job FOR UPDATE"),
            {"job": lease.job_id},
        ).scalar_one_or_none()
        if row == lease.attempt:
            return None
        if row != lease.attempt + 1:
            raise ValueError("DSS_WORK_LEASE_LOST")
        current = replace(lease, attempt=lease.attempt + 1)
        _, _, cursor = self._session(connection, current)
        self._no_pending(connection, current)
        batch = (
            connection.execute(
                text(
                    "SELECT * FROM deep_research_batch WHERE session_id=:session AND "
                    "batch_ordinal=:ordinal AND attempt=:attempt FOR UPDATE"
                ),
                {**_parameters(lease), "ordinal": ordinal},
            )
            .mappings()
            .one_or_none()
        )
        if (
            batch is None
            or batch["state"] != "APPLIED"
            or batch["next_attempt"] != current.attempt
            or cursor.batch_ordinal != ordinal + 1
            or bytes(batch["input_body"]) != encode(task_input)
            or batch["response_digest"] != digest(encode(response))
            or bytes(batch["result_body"]) != encode(result)
        ):
            raise ValueError("DSS_RESEARCH_CHECKPOINT_CONFLICT")
        return current

    def checkpoint_nonfinal(
        self,
        lease: Lease,
        *,
        batch_ordinal: int,
        task_input: dict[str, object],
        response: dict[str, object],
        result: dict[str, object],
    ) -> Lease:
        def checkpoint(connection: Connection) -> Lease:
            repeated = self._already_checkpointed(
                connection, lease, batch_ordinal, task_input, response, result
            )
            if repeated is not None:
                return repeated
            _, cursor = self._received(
                connection, lease, batch_ordinal, task_input, response, result
            )
            if result["decision"] == "SUITABLE" or not cursor.frontier:
                raise ValueError("DSS_RESEARCH_FINAL_BATCH_REQUIRES_COMPLETION")
            compute_journal.completed(connection, lease.job_id, lease.attempt)
            next_cursor = cursor.after_batch()
            raw = encode(next_cursor.to_value())
            self._apply_batch(
                connection, lease, batch_ordinal, response, result, final=False
            )
            connection.execute(
                text(
                    "UPDATE deep_research_session SET cursor_body=:body,"
                    "cursor_digest=:digest,"
                    "batch_ordinal=:ordinal,updated_at=now() WHERE session_id=:session"
                ),
                {
                    **_parameters(lease),
                    "body": raw,
                    "digest": digest(raw),
                    "ordinal": next_cursor.batch_ordinal,
                },
            )
            changed = connection.execute(
                text(
                    "UPDATE deep_job SET attempt=attempt+1,revision=revision+1,"
                    "lease_until=now()+interval '300 seconds' WHERE job_id=:job "
                    "AND attempt=:attempt AND worker_id=:worker AND state='RUNNING' "
                    "AND lease_until>=now() RETURNING attempt"
                ),
                _parameters(lease),
            ).scalar_one_or_none()
            if changed != lease.attempt + 1:
                raise ValueError("DSS_WORK_LEASE_LOST")
            return replace(lease, attempt=lease.attempt + 1)

        try:
            with self.engine.begin() as connection:
                return checkpoint(connection)
        except SQLAlchemyError:
            # A lost commit acknowledgement must never cause a second dispatch.
            with self.engine.begin() as connection:
                recovered = self._already_checkpointed(
                    connection, lease, batch_ordinal, task_input, response, result
                )
                if recovered is not None:
                    return recovered
            raise

    def finalize(
        self,
        connection: Connection,
        lease: Lease,
        *,
        batch_ordinal: int,
        task_input: dict[str, object],
        response: dict[str, object],
        result: dict[str, object],
    ) -> None:
        self._received(connection, lease, batch_ordinal, task_input, response, result)
        if result["decision"] != "SUITABLE":
            raise ValueError("DSS_RESEARCH_QUALIFIED_COMPLETION_REQUIRED")
        self._apply_batch(
            connection, lease, batch_ordinal, response, result, final=True
        )
        connection.execute(
            text(
                "UPDATE deep_research_session SET state='COMPLETED',"
                "updated_at=now() WHERE session_id=:session"
            ),
            _parameters(lease),
        )

    def finish_exhausted_review(
        self,
        lease: Lease,
        *,
        batch_ordinal: int | None = None,
        task_input: dict[str, object] | None = None,
        response: dict[str, object] | None = None,
        result: dict[str, object] | None = None,
        coverage: dict[str, object],
    ) -> None:
        with self.engine.begin() as connection:
            _, _, cursor = self._session(connection, lease)
            if cursor.frontier:
                raise ValueError("DSS_RESEARCH_FRONTIER_NOT_EXHAUSTED")
            supplied = (batch_ordinal, task_input, response, result)
            if any(item is not None for item in supplied):
                if any(item is None for item in supplied):
                    raise ValueError("DSS_RESEARCH_FINAL_EVIDENCE_REQUIRED")
                ordinal = cast(int, batch_ordinal)
                task = cast(dict[str, object], task_input)
                returned = cast(dict[str, object], response)
                output = cast(dict[str, object], result)
                self._received(connection, lease, ordinal, task, returned, output)
                if output["decision"] == "SUITABLE":
                    raise ValueError("DSS_RESEARCH_QUALIFIED_COMPLETION_REQUIRED")
                compute_journal.completed(connection, lease.job_id, lease.attempt)
                self._apply_batch(
                    connection, lease, ordinal, returned, output, final=True
                )
            else:
                self._no_pending(connection, lease)
                if cursor.batch_urls:
                    rows = [
                        self._resource(connection, lease, "DOCUMENT", url)
                        for url in cursor.batch_urls
                    ]
                    if any(row is not None and _document(row).usable for row in rows):
                        raise ValueError("DSS_RESEARCH_UNASSESSED_MATERIAL")
            reason = "DSS_RESEARCH_EXHAUSTED_WITHOUT_QUALIFIED_RESULT"
            selection: dict[str, object] | None = None
            if lease.selection_source == "OPERATOR":
                if lease.selection_id is None or lease.operator_guidance is None:
                    raise ValueError("DSS_OPERATOR_GUIDANCE_MISSING")
                selection = {
                    "source": "OPERATOR",
                    "decision_id": lease.selection_id,
                    "verdict": "SUITABLE",
                    "guidance_id": lease.operator_guidance["guidance_id"],
                    "guidance_version": lease.operator_guidance["guidance_version"],
                    "guidance_digest": lease.operator_guidance["guidance_digest"],
                }
            owner_result: dict[str, object] = {
                "research": {
                    "source": "OWNER",
                    "state": "EXHAUSTED",
                    "reason_code": reason,
                    "coverage": coverage,
                },
                "unknown_scope": coverage.get("unknown_scope", reason),
                "candidates": [],
                "enrichment": {
                    "source": "OWNER",
                    "state": "REVIEW",
                    "reason_code": reason,
                },
            }
            if selection is not None:
                owner_result["selection"] = selection
            connection.execute(
                text(
                    "UPDATE deep_job SET state='REVIEW',decision=:decision,"
                    "result=CAST(:result AS jsonb),error_code=:reason,worker_id=NULL,"
                    "lease_until=NULL,revision=revision+1 WHERE job_id=:job"
                ),
                {
                    "job": lease.job_id,
                    "decision": "SUITABLE" if selection else None,
                    "result": encode(owner_result).decode(),
                    "reason": reason,
                },
            )
            connection.execute(
                text(
                    "UPDATE deep_research_session SET state='EXHAUSTED',"
                    "updated_at=now() WHERE session_id=:session"
                ),
                _parameters(lease),
            )
            bind_publication_review(connection, lease.worker_id, lease.job_id)
