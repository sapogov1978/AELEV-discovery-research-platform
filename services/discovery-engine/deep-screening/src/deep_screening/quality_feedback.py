"""Append-only owner quality corrections; examples never override the current job."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Engine

from .user_policy_binding import USER_SOURCES, read_user_policy_binding

OWNER = "deep-screening"
PREFIX = "deep"
JOB_TABLE = "deep_job"
TASK = "SENSOR_SURFACE"
MAX_URL_CHARS = 4096
LABELS = frozenset({"SUITABLE", "UNSUITABLE", "REVIEW"})
MAX_EXAMPLES = 4
MAX_CONTEXT_BYTES = 32768
SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")


def encoded(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


def fingerprint(value: object) -> str:
    import hashlib

    return "sha256:" + hashlib.sha256(encoded(value)).hexdigest()


def clean_record(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("QUALITY_FEEDBACK_RECORD_INVALID")
    raw_record = cast(dict[str, Any], value)
    if set(raw_record) != {
        "case_id",
        "policy_ref",
        "job_id",
        "input",
        "correct_labels",
        "reason",
    }:
        raise ValueError("QUALITY_FEEDBACK_RECORD_INVALID")
    record = dict(raw_record)
    record["case_id"] = str(UUID(str(record["case_id"])))
    if not isinstance(record["policy_ref"], str) or not SHA256.fullmatch(
        record["policy_ref"]
    ):
        raise ValueError("QUALITY_FEEDBACK_POLICY_INVALID")
    if not isinstance(record["job_id"], str) or not 1 <= len(record["job_id"]) <= 160:
        raise ValueError("QUALITY_FEEDBACK_JOB_INVALID")
    raw_material = record["input"]
    if not isinstance(raw_material, dict):
        raise ValueError("QUALITY_FEEDBACK_MATERIAL_INVALID")
    material = cast(dict[str, Any], raw_material)
    if set(material) != {
        "url",
        "material_digest",
        "excerpt",
    }:
        raise ValueError("QUALITY_FEEDBACK_MATERIAL_INVALID")
    url = material["url"]
    if not isinstance(url, str) or len(url) > MAX_URL_CHARS:
        raise ValueError("QUALITY_FEEDBACK_MATERIAL_INVALID")
    try:
        parsed = urlsplit(url)
    except ValueError:
        raise ValueError("QUALITY_FEEDBACK_MATERIAL_INVALID") from None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.fragment
    ):
        raise ValueError("QUALITY_FEEDBACK_MATERIAL_INVALID")
    if not isinstance(material["material_digest"], str) or not SHA256.fullmatch(
        material["material_digest"]
    ):
        raise ValueError("QUALITY_FEEDBACK_MATERIAL_INVALID")
    excerpt = material["excerpt"]
    if (
        not isinstance(excerpt, str)
        or not excerpt.strip()
        or len(excerpt.encode()) > 6000
    ):
        raise ValueError("QUALITY_FEEDBACK_EXCERPT_INVALID")
    raw_labels = record["correct_labels"]
    if not isinstance(raw_labels, list):
        raise ValueError("QUALITY_FEEDBACK_LABELS_INVALID")
    labels = cast(list[object], raw_labels)
    if (
        not 1 <= len(labels) <= 3
        or any(not isinstance(label, str) or label not in LABELS for label in labels)
        or len(set(cast(list[str], labels))) != len(labels)
    ):
        raise ValueError("QUALITY_FEEDBACK_LABELS_INVALID")
    reason = record["reason"]
    if (
        not isinstance(reason, str)
        or not reason.strip()
        or len(reason) > 2000
        or len(reason.encode()) > 4000
    ):
        raise ValueError("QUALITY_FEEDBACK_REASON_INVALID")
    return record


def validate_saved_source(connection: Any, record: dict[str, Any]) -> None:
    """Bind every correction to an immutable completed own inference input."""
    rows = connection.execute(
        text(
            f"SELECT request_body FROM {PREFIX}_compute_submission "
            "WHERE job_id=:job AND state='COMPLETED'"
        ),
        {"job": record["job_id"]},
    ).scalars()
    material = record["input"]
    for raw in rows:
        envelope = json.loads(bytes(raw))
        if envelope.get("owner") != OWNER or envelope.get("task") != TASK:
            continue
        raw_input = envelope.get("input")
        if not isinstance(raw_input, dict):
            continue
        model_input = cast(dict[str, Any], raw_input)
        if fingerprint(model_input) != material["material_digest"]:
            continue
        # Historical inputs need not carry the new policy field, but any
        # explicit policy identity must agree with the immutable own job.
        snapshot = model_input.get("subject_snapshot")
        policy_sources: list[dict[str, Any]] = [model_input]
        if isinstance(snapshot, dict):
            policy_sources.append(cast(dict[str, Any], snapshot))
        if any(
            "policy_ref" in source and source["policy_ref"] != record["policy_ref"]
            for source in policy_sources
        ):
            continue
        raw_documents = model_input.get("documents", [])
        if not isinstance(raw_documents, list):
            continue
        documents = cast(list[object], raw_documents)
        matching: list[dict[str, Any]] = []
        for raw_document in documents:
            if isinstance(raw_document, dict):
                document = cast(dict[str, Any], raw_document)
                if document.get("url") == material["url"]:
                    matching.append(document)
        for document in matching:
            observed = document.get("text", "")
            if not isinstance(observed, str):
                continue
            if " ".join(material["excerpt"].split()) in " ".join(observed.split()):
                return
        # A human transcription of a supplied binary document cannot be
        # independently text-matched. Its URL and exact whole-input digest
        # still bind it to the actual immutable bytes, never a foreign case.
        if matching and any(
            d.get("content_base64")
            and isinstance(d.get("text", ""), str)
            and not d.get("text", "").strip()
            for d in matching
        ):
            return
    raise ValueError("QUALITY_FEEDBACK_SOURCE_NOT_OBSERVED")


def record_feedback(
    engine: Engine,
    value: object,
    *,
    action: str,
    command_id: str,
    actor: str,
    expected_revision: int,
) -> dict[str, object]:
    record = clean_record(value)
    command_id = str(UUID(command_id))
    if (
        action not in {"APPROVE", "REVOKE"}
        or not actor.strip()
        or len(actor) > 240
        or type(expected_revision) is not int
        or expected_revision < 0
    ):
        raise ValueError("QUALITY_FEEDBACK_COMMAND_INVALID")
    request_digest = fingerprint(
        {
            "record": record,
            "action": action,
            "actor": actor,
            "expected_revision": expected_revision,
        }
    )
    with engine.begin() as connection:
        # Commands are globally unique, including requests for different cases.
        # Serialize that identity before the per-case revision lock.
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
            {"key": OWNER + ":quality:command:" + command_id},
        )
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
            {"key": OWNER + ":quality:" + record["case_id"]},
        )
        previous_command = (
            connection.execute(
                text(
                    f"SELECT request_digest,response FROM {PREFIX}_quality_feedback "
                    "WHERE command_id=:command"
                ),
                {"command": command_id},
            )
            .mappings()
            .one_or_none()
        )
        if previous_command is not None:
            if previous_command["request_digest"] != request_digest:
                raise ValueError("QUALITY_FEEDBACK_IDEMPOTENCY_CONFLICT")
            return dict(previous_command["response"])
        previous = (
            connection.execute(
                text(
                    f"SELECT revision,action,record FROM {PREFIX}_quality_feedback "
                    "WHERE case_id=:case ORDER BY revision DESC LIMIT 1"
                ),
                {"case": record["case_id"]},
            )
            .mappings()
            .one_or_none()
        )
        revision = int(previous["revision"]) if previous else 0
        if revision != expected_revision:
            raise ValueError("QUALITY_FEEDBACK_REVISION_CONFLICT")
        if action == "REVOKE" and (previous is None or previous["action"] == "REVOKE"):
            raise ValueError("QUALITY_FEEDBACK_NOT_EFFECTIVE")
        if previous is not None:
            original = previous["record"]
            if any(
                original[key] != record[key]
                for key in ("case_id", "policy_ref", "job_id", "input")
            ):
                raise ValueError("QUALITY_FEEDBACK_SOURCE_IMMUTABLE")
        own_source = (
            connection.execute(
                text(
                    "SELECT a.policy_ref,a.admission_source FROM deep_job j "
                    "JOIN deep_acceptance a USING(acceptance_id) WHERE j.job_id=:job"
                ),
                {"job": record["job_id"]},
            )
            .mappings()
            .one_or_none()
        )
        if own_source is None:
            raise ValueError("QUALITY_FEEDBACK_OWN_JOB_REQUIRED")
        own_policy = own_source["policy_ref"]
        if own_source["admission_source"] in USER_SOURCES:
            binding = read_user_policy_binding(connection, record["job_id"])
            if binding is not None:
                own_policy = binding["policy_ref"]
        if own_policy != record["policy_ref"]:
            raise ValueError("QUALITY_FEEDBACK_OWN_POLICY_MISMATCH")
        validate_saved_source(connection, record)
        identifier = str(uuid4())
        response: dict[str, object] = {
            "feedback_id": identifier,
            "case_id": record["case_id"],
            "revision": revision + 1,
            "action": action,
            "owner": OWNER,
        }
        connection.execute(
            text(
                f"INSERT INTO {PREFIX}_quality_feedback("
                "feedback_id,case_id,revision,policy_ref,job_id,action,record,"
                "command_id,request_digest,response,actor_id) "
                "VALUES(:id,:case,:revision,:policy,:job,:action,"
                "CAST(:record AS jsonb),:command,:digest,"
                "CAST(:response AS jsonb),:actor)"
            ),
            {
                "id": identifier,
                "case": record["case_id"],
                "revision": revision + 1,
                "policy": record["policy_ref"],
                "job": record["job_id"],
                "action": action,
                "record": encoded(record).decode(),
                "command": command_id,
                "digest": request_digest,
                "response": encoded(response).decode(),
                "actor": actor,
            },
        )
        return response


def select_feedback(
    engine: Engine, policy_ref: str, material_hint: str
) -> dict[str, object] | None:
    if not SHA256.fullmatch(policy_ref):
        raise ValueError("QUALITY_FEEDBACK_POLICY_INVALID")
    with engine.connect() as connection:
        rows = (
            connection.execute(
                text(
                    "SELECT feedback_id,record,action FROM ("
                    "SELECT DISTINCT ON(case_id) feedback_id,case_id,"
                    f"revision,record,action FROM {PREFIX}_quality_feedback "
                    "WHERE policy_ref=:policy ORDER BY case_id,revision DESC) "
                    "effective WHERE action='APPROVE'"
                ),
                {"policy": policy_ref},
            )
            .mappings()
            .all()
        )
    records: list[dict[str, Any]] = []
    for row in rows:
        record = clean_record(row["record"])
        # A changed correction has a new immutable identity in every request.
        record["case_id"] = str(row["feedback_id"])
        records.append(record)
    return build_feedback_context(policy_ref, material_hint, records)


def build_feedback_context(
    policy_ref: str, material_hint: str, records: list[dict[str, Any]]
) -> dict[str, object] | None:
    """Reserve fitting guidance classes, never labels for the current decision."""
    hint = set(re.findall(r"\w{3,}", material_hint.casefold()))
    ranked = sorted(
        records,
        key=lambda row: (
            -len(
                hint
                & set(
                    re.findall(
                        r"\w{3,}",
                        (row["reason"] + " " + row["input"]["excerpt"]).casefold(),
                    )
                )
            ),
            row["case_id"],
        ),
    )
    examples: list[dict[str, object]] = []
    context: dict[str, object] = {
        "schema_version": 1,
        "policy_ref": policy_ref,
        "examples": examples,
    }
    selected: set[str] = set()

    def add(row: dict[str, Any]) -> bool:
        identifier = str(row["case_id"])
        if identifier in selected:
            return False
        candidate = {
            key: row[key] for key in ("case_id", "input", "correct_labels", "reason")
        }
        examples.append(candidate)
        if len(encoded(context)) > MAX_CONTEXT_BYTES:
            examples.pop()
            return False
        selected.add(identifier)
        return True

    positives = [row for row in ranked if row["correct_labels"] == ["SUITABLE"]]
    nonpositives = [row for row in ranked if "SUITABLE" not in row["correct_labels"]]
    if positives and nonpositives:
        # Byte capacity wins over coverage. Reserve the best fitting positive
        # first, then the best nonpositive that fits alongside it.
        for group in (positives, nonpositives):
            for row in group:
                if add(row):
                    break
    for row in ranked:
        add(row)
        if len(examples) == MAX_EXAMPLES:
            break
    positions = {str(row["case_id"]): index for index, row in enumerate(ranked)}
    examples.sort(key=lambda row: positions[str(row["case_id"])])
    return context if examples else None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["record", "revoke", "list"])
    parser.add_argument("--record-file", default="-")
    parser.add_argument("--command-id")
    parser.add_argument("--actor")
    parser.add_argument("--expected-revision", type=int, default=0)
    parser.add_argument("--policy-ref")
    args = parser.parse_args()
    from .storage import Repository, database_url

    repository = Repository(database_url())
    repository.verify_schema()
    if args.action == "list":
        if not args.policy_ref:
            parser.error("--policy-ref is required")
        result = select_feedback(repository.engine, args.policy_ref, "")
    else:
        if not args.command_id or not args.actor:
            parser.error("--command-id and --actor are required")
        raw = (
            sys.stdin.buffer.read(32769)
            if args.record_file == "-"
            else Path(args.record_file).read_bytes()
        )
        if len(raw) > 32768:
            raise ValueError("QUALITY_FEEDBACK_RECORD_TOO_LARGE")
        result = record_feedback(
            repository.engine,
            json.loads(raw),
            action="APPROVE" if args.action == "record" else "REVOKE",
            command_id=args.command_id,
            actor=args.actor,
            expected_revision=args.expected_revision,
        )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
