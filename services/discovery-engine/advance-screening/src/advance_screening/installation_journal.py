"""Durable installation intents; never retry an ambiguous grant blindly."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from .installation_files import atomic
from .json_codec import encode

OWNER = "advance-screening"
LIMIT = 4 * 1024 * 1024
PHASES = (
    "identities",
    "database",
    "topics",
    "egress",
    "observability",
    "configuration",
    "model",
    "migrate",
    "runtime",
    "verify",
    "sso-role",
    "sso-ui-client",
    "sso-swagger-client",
    "sso-ui-scope",
    "sso-swagger-scope",
    "sso-operator-grant",
)
Result = Literal["INTENT", "COMPLETE", "UNCONFIRMED", "DRIFT"]


def load(path: Path, limit: int = LIMIT) -> Any:
    """Read bounded regular JSON without following a final symlink."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("ASC_INSTALL_DOCUMENT_INVALID")
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("ASC_INSTALL_DOCUMENT_INVALID")
    return json.loads(raw)


def reason(error: Exception) -> str:
    """Only safe structured codes may cross the operator output boundary."""
    value = str(error)
    if re.fullmatch(r"ASC_INSTALL_[A-Z0-9_]{1,96}", value):
        return value
    return "ASC_INSTALL_OPERATION_UNCONFIRMED"


class Journal:
    """One installation's append-only, fsynced and hash-linked intent log."""

    def __init__(
        self,
        root: Path,
        *,
        installation_id: str,
        role: Literal["control", "compute"],
        project: str,
        daemon_id: str,
        public_plan: dict[str, Any],
        read_only: bool = False,
    ) -> None:
        from .installation_client import reserve_root

        if (
            str(uuid.UUID(installation_id)) != installation_id
            or uuid.UUID(installation_id).int == 0
            or role not in {"control", "compute"}
            or re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", project) is None
            or not daemon_id
            or len(daemon_id) > 256
        ):
            raise ValueError("ASC_INSTALL_IDENTITY_INVALID")
        if public_plan.get("owner") != OWNER or public_plan.get("schema_version") != 1:
            raise ValueError("ASC_INSTALL_PLAN_OWNER_INVALID")
        raw = encode(public_plan)
        if len(raw) > 65536:
            raise ValueError("ASC_INSTALL_PLAN_TOO_LARGE")
        self.read_only = read_only
        self.root = reserve_root(
            root, "installer-" + role, installation_id, read_only=read_only
        )
        self.binding: dict[str, Any] = {
            "owner": OWNER,
            "schema_version": 1,
            "installation_id": installation_id,
            "role": role,
            "project": project,
            "daemon_id": daemon_id,
            "plan_digest": hashlib.sha256(raw).hexdigest(),
        }
        self.path = self.root / "installation-history.jsonl"
        self.records: list[dict[str, Any]] = []
        self.locked = False

    @contextmanager
    def exclusive(self) -> Generator[None]:
        """Bind the exact plan under an exclusive local operator lease."""
        if self.read_only:
            raise ValueError("ASC_INSTALL_JOURNAL_READ_ONLY")
        descriptor = os.open(
            self.root / "installation.lock",
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
        )
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("ASC_INSTALL_ALREADY_RUNNING") from None
            binding = self.root / "deployment-binding.json"
            if binding.exists():
                if load(binding) != self.binding:
                    raise ValueError("ASC_INSTALL_EXISTING_DEPLOYMENT_PRESERVED")
            else:
                if self.path.exists() or self.path.is_symlink():
                    raise ValueError("ASC_INSTALL_HISTORY_WITHOUT_BINDING")
                atomic(binding, encode(self.binding))
            self.records = self.replay()
            self.locked = True
            yield
        finally:
            self.locked = False
            os.close(descriptor)

    def replay(self) -> list[dict[str, Any]]:
        """A torn or changed history blocks mutation, never erases old intent."""
        if not self.path.exists() and not self.path.is_symlink():
            return []
        descriptor = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("ASC_INSTALL_HISTORY_INVALID")
            raw = stream.read(LIMIT + 1)
        if len(raw) > LIMIT or (raw and not raw.endswith(b"\n")):
            raise ValueError("ASC_INSTALL_HISTORY_INVALID")
        previous = "0" * 64
        values: list[dict[str, Any]] = []
        for index, line in enumerate(raw.splitlines(), 1):
            try:
                value = json.loads(line)
                digest = value.pop("digest")
                if (
                    value["binding"] != self.binding
                    or value["sequence"] != index
                    or value["previous"] != previous
                    or value["phase"] not in PHASES
                    or value["result"]
                    not in {"INTENT", "COMPLETE", "UNCONFIRMED", "DRIFT"}
                    or digest != hashlib.sha256(encode(value)).hexdigest()
                ):
                    raise ValueError("ASC_INSTALL_HISTORY_INVALID")
            except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
                raise ValueError("ASC_INSTALL_HISTORY_INVALID") from None
            value["digest"] = digest
            values.append(value)
            previous = digest
        return values

    def append(self, phase: str, result: Result, code: str) -> None:
        if (
            self.read_only
            or not self.locked
            or phase not in PHASES
            or re.fullmatch(r"ASC_INSTALL_[A-Z0-9_]{1,96}", code) is None
        ):
            raise ValueError("ASC_INSTALL_JOURNAL_OPERATION_INVALID")
        event = {
            "binding": self.binding,
            "sequence": len(self.records) + 1,
            "previous": self.records[-1]["digest"] if self.records else "0" * 64,
            "phase": phase,
            "result": result,
            "code": code,
            "operation_id": str(
                uuid.uuid5(
                    uuid.UUID(self.binding["installation_id"]),
                    self.binding["plan_digest"] + ":" + phase,
                )
            ),
            "recorded_at": datetime.now(UTC).isoformat(),
        }
        event["digest"] = hashlib.sha256(encode(event)).hexdigest()
        raw = encode(event) + b"\n"
        descriptor = os.open(
            self.path,
            os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW,
            0o600,
        )
        try:
            if os.fstat(descriptor).st_size + len(raw) > LIMIT:
                raise ValueError("ASC_INSTALL_HISTORY_CAPACITY_EXHAUSTED")
            with os.fdopen(descriptor, "ab", closefd=False) as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            os.close(descriptor)
        self.records.append(event)

    def perform(
        self,
        phase: str,
        *,
        apply: Callable[[str], None],
        verify: Callable[[], bool],
        repeat_safe: bool,
    ) -> None:
        """Reconcile before action; a completed but lost grant is never recreated."""
        if not self.locked or phase not in PHASES:
            raise ValueError("ASC_INSTALL_JOURNAL_OPERATION_INVALID")
        old = next((v for v in reversed(self.records) if v["phase"] == phase), None)
        if old is not None and old["result"] == "DRIFT":
            raise ValueError("ASC_INSTALL_RESOURCE_CHANGED")
        if verify():
            if old is None or old["result"] != "COMPLETE":
                self.append(phase, "COMPLETE", "ASC_INSTALL_PHASE_VERIFIED")
            return
        if old is not None and old["result"] in {"COMPLETE", "DRIFT"}:
            if old["result"] != "DRIFT":
                self.append(phase, "DRIFT", "ASC_INSTALL_RESOURCE_CHANGED")
            raise ValueError("ASC_INSTALL_RESOURCE_CHANGED")
        if old is not None and not repeat_safe:
            raise ValueError("ASC_INSTALL_AMBIGUOUS_OPERATION_REQUIRES_REVIEW")
        self.append(phase, "INTENT", "ASC_INSTALL_OPERATION_STARTED")
        operation = self.records[-1]["operation_id"]
        try:
            apply(operation)
            if not verify():
                raise ValueError("ASC_INSTALL_PHASE_NOT_READY")
        except Exception as error:
            self.append(phase, "UNCONFIRMED", reason(error))
            raise ValueError(reason(error)) from None
        self.append(phase, "COMPLETE", "ASC_INSTALL_PHASE_VERIFIED")
