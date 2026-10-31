"""Atomically connect the exact selected release, without model admission or start."""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import re
import stat
import sys
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from .events import digest, object_value
from .installation_client import reserve_root
from .installation_compute_binding_probe import probe
from .installation_files import atomic
from .installation_handover import preserve
from .installation_journal import Journal, reason
from .installation_material import verified_files
from .installation_plan import Plan
from .installation_spire import control_descriptor, parameters
from .installation_training_guard import training_guard
from .json_codec import encode
from .model_connection import raw as connection_raw
from .model_runtime import ModelUnavailable
from .qwen import ModelClient, verify_release
from .qwen_failures import safe_code
from .repository import Repository


def validate_operation(value: Any) -> str:
    try:
        if (
            not isinstance(value, str)
            or str(uuid.UUID(value)) != value
            or not uuid.UUID(value).int
        ):
            raise ValueError
    except ValueError:
        raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_OPERATION_INVALID") from None
    return value


def failure_code(error: Exception) -> str:
    """Keep known model/TLS causes without exposing an exception or certificate."""
    if isinstance(error, ModelUnavailable):
        code = safe_code(error).removeprefix("ASC_QWEN_").removeprefix("ASC_MODEL_")
        return "ASC_INSTALL_COMPUTE_" + code
    return reason(error)


def saved(path: Path) -> bytes:
    """An interrupted or special local artifact must not block reconciliation."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or not 0 < info.st_size <= 131072
        ):
            raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_SOURCE_CHANGED")
        raw = stream.read(131073)
    if len(raw) > 131072:
        raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_SOURCE_CHANGED")
    return raw


def apply(
    plan: Plan,
    root: Path,
    *,
    daemon_id: str,
    release_source: Callable[[], tuple[bytes, str]],
    quiescence: AbstractContextManager[Callable[[], None]],
    operation_id: str | None = None,
) -> dict[str, Any]:
    """Persist/reconcile the same file intent; never fall back or replay a rollback."""
    if operation_id is not None:
        validate_operation(operation_id)
    root = reserve_root(root, "control-client", plan.installation_id, read_only=True)
    client_root = root / "qwen"
    if client_root.is_symlink() or not client_root.is_dir():
        raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_ROOT_INVALID")
    descriptor = os.open(
        client_root / ".connection-update.lock",
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
        0o600,
    )
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_LOCK_INVALID")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_BUSY") from None
        with quiescence as check:
            release_raw, release_digest = release_source()
            release = verify_release(
                release_raw, release_digest, environment=plan.environment
            )
            target = control_descriptor(parameters(plan))
            if target["model_digest"] != release["model_sha256"]:
                raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_MODEL_CHANGED")
            binding = {
                "owner": "advance-screening",
                "schema_version": 1,
                "descriptor": target,
                "release_digest": release_digest,
                **({"operation_id": operation_id} if operation_id is not None else {}),
            }
            generation = (
                uuid.UUID(operation_id).hex
                if operation_id is not None
                else digest(encode(binding)).removeprefix("sha256:")
            )
            journal = Journal(
                client_root / ".connection-updates" / generation,
                installation_id=plan.installation_id,
                role="control",
                project=plan.control.project,
                daemon_id=daemon_id,
                public_plan=binding,
            )
            with journal.exclusive():

                def confirm() -> None:
                    check()
                    if release_source() != (release_raw, release_digest):
                        raise ValueError(
                            "ASC_INSTALL_COMPUTE_CONNECTION_RELEASE_CHANGED"
                        )

                confirm()
                source_path = journal.root / "source.json"
                current = connection_raw(client_root)
                source: dict[str, Any] = {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "descriptor": object_value(json.loads(current)),
                    "connection_sha256": digest(current),
                }
                if source_path.exists() or source_path.is_symlink():
                    source = object_value(json.loads(saved(source_path)))
                    if (
                        set(source)
                        != {
                            "owner",
                            "schema_version",
                            "descriptor",
                            "connection_sha256",
                        }
                        or source["owner"] != "advance-screening"
                        or source["schema_version"] != 1
                    ):
                        raise ValueError(
                            "ASC_INSTALL_COMPUTE_CONNECTION_SOURCE_CHANGED"
                        )
                else:
                    # A fresh operation may adopt only the same owner's approved model.
                    ModelClient(
                        client_root,
                        release["model_sha256"],
                        descriptor=source["descriptor"],
                    )
                    old = source["descriptor"]
                    if old.get("transport") == "https-mtls" and any(
                        old.get(key) != target[key]
                        for key in (
                            "installation_id",
                            "environment",
                            "trust_domain",
                            "identity_source",
                        )
                    ):
                        raise ValueError(
                            "ASC_INSTALL_COMPUTE_CONNECTION_IDENTITY_CHANGED"
                        )
                    preserve(source_path, source)
                snapshot = journal.root / "source-connection.json"
                if not snapshot.exists():
                    if digest(current) != source["connection_sha256"]:
                        raise ValueError(
                            "ASC_INSTALL_COMPUTE_CONNECTION_SOURCE_CHANGED"
                        )
                    atomic(snapshot, current, 0o600)
                if (
                    snapshot.is_symlink()
                    or digest(saved(snapshot)) != source["connection_sha256"]
                    or object_value(json.loads(saved(snapshot))) != source["descriptor"]
                ):
                    raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_SOURCE_CHANGED")

                def verified() -> bool:
                    confirm()
                    value = connection_raw(client_root)
                    if value == encode(target):
                        return True
                    if journal.records and journal.records[-1]["result"] == "COMPLETE":
                        return False
                    if digest(value) != source["connection_sha256"]:
                        raise ValueError(
                            "ASC_INSTALL_COMPUTE_CONNECTION_SOURCE_CHANGED"
                        )
                    return False

                def write(_: str) -> None:
                    confirm()
                    if not verified():
                        atomic(client_root / "connection.json", encode(target), 0o644)

                complete = (
                    bool(journal.records)
                    and journal.records[-1]["result"] == "COMPLETE"
                )
                reconciled = bool(journal.records) and current == encode(target)
                if not complete and not reconciled:
                    # BLOCKED_MEMORY still requires fresh exact mTLS proof.
                    proof = probe(plan, client_root, release_raw, release_digest)
                    preserve(
                        journal.root
                        / "proofs"
                        / (digest(encode(proof)).removeprefix("sha256:") + ".json"),
                        proof,
                    )
                journal.perform(
                    "configuration", apply=write, verify=verified, repeat_safe=True
                )
                confirm()
                result = {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "installation_id": plan.installation_id,
                    "code": "ASC_INSTALL_COMPUTE_CONNECTION_APPLIED",
                    "connection_sha256": digest(encode(target)),
                    "release_digest": release_digest,
                    **(
                        {"operation_id": operation_id}
                        if operation_id is not None
                        else {}
                    ),
                    "binding_applied": True,
                    "model_ready": False,
                    "inference_requested": False,
                    "queue_resumed": False,
                }
                preserve(journal.root / "result.json", result)
                return result
    finally:
        os.close(descriptor)


def selected_release(database: Path, fallback: tuple[bytes, str]) -> tuple[bytes, str]:
    """Read only our canonical selection; the caller already holds training_guard."""
    url = make_url((database / "url").read_text().strip())
    if url.password is None:
        url = url.set(password=(database / "password").read_text().strip())
    repository = Repository(url.render_as_string(hide_password=False), mode="SERVICE")
    try:
        repository.verify_schema()
        with repository.engine.connect() as active:
            active.execute(text("SET TRANSACTION READ ONLY"))
            active.execute(text("SET LOCAL statement_timeout='3s'"))
            if active.execute(
                text("SELECT EXISTS(SELECT 1 FROM stage_job WHERE state='RUNNING')")
            ).scalar_one():
                raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_JOB_ACTIVE")
            row = (
                active.execute(
                    text(
                        "SELECT release,digest FROM stage_model_selection WHERE slot=1"
                    )
                )
                .mappings()
                .one_or_none()
            )
            return (
                fallback
                if row is None
                else (encode(object_value(row["release"])), str(row["digest"]))
            )
    finally:
        repository.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent-project", required=True)
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(131073)
        value = object_value(json.loads(raw))
        if (
            len(raw) > 131072
            or set(value) - {"operation_id"}
            != {"owner", "schema_version", "plan", "daemon_id", "release_digest"}
            or value["owner"] != "advance-screening"
            or type(value["schema_version"]) is not int
            or value["schema_version"] != 1
            or not isinstance(value["release_digest"], str)
            or re.fullmatch(r"sha256:[a-f0-9]{64}", value["release_digest"]) is None
        ):
            raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_REQUEST_INVALID")
        plan = Plan.model_validate(value["plan"])
        if args.agent_project != plan.agent_project("control"):
            raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_AGENT_CHANGED")
        fallback_raw = verified_files(
            Path("/var/lib/aelev-model-release"), "model-release", plan.installation_id
        )["qwen-review.json"]
        if digest(fallback_raw) != value["release_digest"]:
            raise ValueError("ASC_INSTALL_COMPUTE_CONNECTION_FALLBACK_CHANGED")
        database = Path("/run/secrets/database")
        result = apply(
            plan,
            Path("/var/lib/aelev-asc-client"),
            daemon_id=value["daemon_id"],
            release_source=lambda: selected_release(
                database, (fallback_raw, value["release_digest"])
            ),
            quiescence=training_guard(database),
            operation_id=(
                validate_operation(value["operation_id"])
                if "operation_id" in value
                else None
            ),
        )
        sys.stdout.buffer.write(encode(result) + b"\n")
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        ModelUnavailable,
        SQLAlchemyError,
    ) as error:
        logging.getLogger(__name__).error(json.dumps({"code": failure_code(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
