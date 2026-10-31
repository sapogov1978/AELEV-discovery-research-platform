"""Compute-volume authority for the owner's native Metal execution cache."""

from __future__ import annotations

import contextlib
import fcntl
import hmac
import re
import secrets
import time
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from .compute_learning import TrainingInbox
from .installation_files import atomic
from .native_weights import NativeWeights
from .training_protocol import (
    MAX_PLAN_BYTES,
    NATIVE_STATES,
    OWNER,
    TrainingProfile,
    checksum,
    encoded,
    identifier,
    read,
    write,
)

SHA = re.compile(r"[0-9a-f]{64}")
KEY = re.compile(r"[A-Za-z0-9_-]{43,128}")
STATUS_FIELDS = {
    "owner",
    "state",
    "reason",
    "updated_at",
    "run_id",
    "supervisor_pid",
    "backend",
    "model_digest",
    "engine_digest",
    "adapter_digest",
    "admission",
    "last_error",
    "exit_code",
}
HOST_STATES = {
    "STARTING",
    "READY",
    "BLOCKED_MEMORY",
    "TRAINING",
    "FAILED",
    "STOPPED",
    "WAITING_NATIVE_BRIDGE",
}


def require(condition: bool, code: str) -> None:
    if not condition:
        raise ValueError(code)


class NativeComputeState:
    """The host cache cannot grant admission or substitute another publisher."""

    def __init__(
        self,
        root: Path,
        *,
        installation_id: str,
        node_id: str,
        model_digest: str,
        engine_digest: str,
        backend_port: int,
        training_profile: TrainingProfile | None = None,
        weights: NativeWeights | None = None,
    ) -> None:
        require(
            bool(re.fullmatch(r"[A-Za-z0-9._-]{1,128}", installation_id)),
            "ASC_NATIVE_INSTALLATION_INVALID",
        )
        identifier(node_id)
        require(
            bool(SHA.fullmatch(model_digest) and SHA.fullmatch(engine_digest)),
            "ASC_NATIVE_RELEASE_INVALID",
        )
        require(
            type(backend_port) is int and 1024 <= backend_port <= 65535,
            "ASC_NATIVE_PORT_INVALID",
        )
        require(
            not any(p.is_symlink() for p in (root, *root.parents)),
            "ASC_NATIVE_ROOT_INVALID",
        )
        require(root.is_dir(), "ASC_NATIVE_ROOT_INVALID")
        self.root, self.directory = root, root / "native"
        self.profile = training_profile
        self.weights = weights
        self.expected: dict[str, Any] = {
            "owner": OWNER,
            "schema_version": 1,
            "installation_id": installation_id,
            "node_id": node_id,
            "model_digest": model_digest,
            "engine_digest": engine_digest,
            "backend_port": backend_port,
            "backend": "metal",
            "host_system": "Darwin",
        }
        if not self.directory.exists():
            self.directory.mkdir(mode=0o700)
        require(not self.directory.is_symlink(), "ASC_NATIVE_ROOT_INVALID")
        marker = self.directory / "owner.json"
        existing_scope = marker.exists()
        if marker.exists():
            require(read(marker) == self.expected, "ASC_NATIVE_EXISTING_SCOPE_CHANGED")
        else:
            require(
                not any(self.directory.iterdir()), "ASC_NATIVE_UNKNOWN_DATA_PRESERVED"
            )
            write(marker, self.expected, immutable=True)
        token_path = self.directory / "bridge.key"
        if not token_path.exists():
            require(not existing_scope, "ASC_NATIVE_MISSING_TOKEN_PRESERVED")
            require(not token_path.is_symlink(), "ASC_NATIVE_TOKEN_INVALID")
            atomic(token_path, secrets.token_urlsafe(48).encode())
        require(
            not token_path.is_symlink() and token_path.stat().st_size <= 128,
            "ASC_NATIVE_TOKEN_INVALID",
        )
        token = token_path.read_text()
        require(bool(KEY.fullmatch(token)), "ASC_NATIVE_TOKEN_INVALID")
        self._token = token
        for name in ("status-history", "checkpoints", "artifacts"):
            path = self.directory / name
            require(not path.is_symlink(), "ASC_NATIVE_ROOT_INVALID")
            path.mkdir(mode=0o700, exist_ok=True)

    def authorized(self, supplied: str) -> bool:
        return len(supplied) <= 256 and hmac.compare_digest(
            supplied, "Bearer " + self._token
        )

    def model_info(self) -> dict[str, Any]:
        require(
            (self.directory / "binding.json").is_file(), "ASC_NATIVE_BINDING_REQUIRED"
        )
        require(self.weights is not None, "ASC_NATIVE_BASE_WEIGHTS_UNAVAILABLE")
        assert self.weights is not None
        require(
            self.weights.model["sha256"] == self.expected["model_digest"],
            "ASC_NATIVE_STATUS_RELEASE_MISMATCH",
        )
        return self.weights.info()

    def model_chunk(self, offset: int) -> bytes:
        self.model_info()
        assert self.weights is not None
        return self.weights.chunk(offset)

    @contextlib.contextmanager
    def lock(self) -> Generator[None]:
        path = self.directory / "state.lock"
        require(not path.is_symlink(), "ASC_NATIVE_LOCK_INVALID")
        with path.open("a+b") as stream:
            deadline = time.monotonic() + 5
            while True:
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    require(time.monotonic() < deadline, "ASC_NATIVE_STORAGE_BUSY")
                    time.sleep(0.02)
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)

    def bind(self, value: dict[str, Any]) -> dict[str, Any]:
        require(
            set(value)
            == {
                "owner",
                "node_id",
                "model_digest",
                "engine_digest",
                "backend_port",
                "backend",
                "host_system",
                "api_key",
            },
            "ASC_NATIVE_BINDING_INVALID",
        )
        require(
            all(value.get(k) == self.expected[k] for k in value if k != "api_key"),
            "ASC_NATIVE_BINDING_SCOPE_MISMATCH",
        )
        require(
            isinstance(value["api_key"], str) and bool(KEY.fullmatch(value["api_key"])),
            "ASC_NATIVE_BINDING_INVALID",
        )
        with self.lock():
            path = self.directory / "binding.json"
            write(path, value, immutable=True)
        return {
            "owner": OWNER,
            "node_id": self.expected["node_id"],
            "binding_digest": checksum(encoded(value)),
        }

    def validate_status(self, value: dict[str, Any]) -> datetime:
        require(not set(value) - STATUS_FIELDS, "ASC_NATIVE_STATUS_INVALID")
        require(
            value.get("owner") == OWNER and value.get("backend") == "metal",
            "ASC_NATIVE_STATUS_INVALID",
        )
        require(
            value.get("model_digest") == self.expected["model_digest"]
            and value.get("engine_digest") == self.expected["engine_digest"],
            "ASC_NATIVE_STATUS_RELEASE_MISMATCH",
        )
        require(value.get("state") in HOST_STATES, "ASC_NATIVE_STATUS_INVALID")
        require(
            value.get("admission", "NOT_GRANTED") == "NOT_GRANTED",
            "ASC_NATIVE_ADMISSION_FORBIDDEN",
        )
        identifier(value.get("run_id"))
        require(isinstance(value.get("updated_at"), str), "ASC_NATIVE_STATUS_INVALID")
        stamp = datetime.fromisoformat(value["updated_at"])
        require(
            stamp.tzinfo is not None
            and -5 <= (datetime.now(UTC) - stamp).total_seconds() <= 30,
            "ASC_NATIVE_STATUS_STALE",
        )
        require(
            value.get("adapter_digest") is None
            or isinstance(value["adapter_digest"], str)
            and bool(SHA.fullmatch(value["adapter_digest"])),
            "ASC_NATIVE_STATUS_INVALID",
        )
        return stamp

    def status(self) -> dict[str, Any]:
        head = read(self.directory / "status-head.json", limit=131072)
        value = head["status"]
        require(isinstance(value, dict), "ASC_NATIVE_STATUS_INVALID")
        value = cast(dict[str, Any], value)
        self.validate_status(value)
        return dict(value)

    def active(self, run_id: str) -> dict[str, Any]:
        identifier(run_id)
        status = self.status()
        require(status["run_id"] == run_id, "ASC_NATIVE_PUBLISHER_FENCED")
        return status

    def publish_status(self, packet: dict[str, Any], run_id: str) -> dict[str, Any]:
        require(
            set(packet) == {"owner", "node_id", "sequence", "status"},
            "ASC_NATIVE_STATUS_INVALID",
        )
        require(
            packet.get("owner") == OWNER
            and packet.get("node_id") == self.expected["node_id"],
            "ASC_NATIVE_STATUS_SCOPE_MISMATCH",
        )
        value, sequence = packet["status"], packet["sequence"]
        require(
            isinstance(value, dict) and len(encoded(packet)) <= 65536,
            "ASC_NATIVE_STATUS_INVALID",
        )
        value = cast(dict[str, Any], value)
        stamp = self.validate_status(value)
        require(value["run_id"] == identifier(run_id), "ASC_NATIVE_PUBLISHER_FENCED")
        require(
            type(sequence) is int and 1 <= sequence < 2**63,
            "ASC_NATIVE_SEQUENCE_INVALID",
        )
        with self.lock():
            require(
                (self.directory / "binding.json").is_file(),
                "ASC_NATIVE_BINDING_REQUIRED",
            )
            path = self.directory / "status-head.json"
            previous = read(path, limit=131072) if path.exists() else None
            if previous is not None:
                old = previous["status"]
                old_time = datetime.fromisoformat(old["updated_at"])
                require(stamp >= old_time, "ASC_NATIVE_STATUS_TIME_REGRESSED")
                if old["run_id"] != run_id:
                    require(
                        (datetime.now(UTC) - old_time).total_seconds() > 30,
                        "ASC_NATIVE_PUBLISHER_ALREADY_ACTIVE",
                    )
                else:
                    require(
                        sequence >= previous["sequence"],
                        "ASC_NATIVE_SEQUENCE_REGRESSED",
                    )
                    if sequence == previous["sequence"]:
                        require(packet == previous, "ASC_NATIVE_SEQUENCE_COLLISION")
                        return {
                            "owner": OWNER,
                            "sequence": sequence,
                            "status_digest": checksum(encoded(value)),
                        }
            keys = ("state", "reason", "run_id")
            if previous is None or any(
                previous["status"].get(k) != value.get(k) for k in keys
            ):
                event = (
                    self.directory
                    / "status-history"
                    / (checksum(encoded(packet))[7:] + ".json")
                )
                write(event, packet, immutable=True)
            write(path, packet)
        return {
            "owner": OWNER,
            "sequence": sequence,
            "status_digest": checksum(encoded(value)),
        }

    def backend(self) -> tuple[str, int, str]:
        state = self.status()
        require(state["state"] == "READY", "ASC_NATIVE_BACKEND_NOT_READY")
        binding = read(self.directory / "binding.json")
        return "host.docker.internal", self.expected["backend_port"], binding["api_key"]

    def pending(self, run_id: str) -> dict[str, Any] | None:
        if self.profile is None:
            with self.lock():
                self.active(run_id)
            return None
        inbox = TrainingInbox(self.root, self.profile)
        with inbox.lock(), self.lock():
            self.active(run_id)
            pending: list[dict[str, Any]] = []
            for path in sorted((self.root / "learning/requests").glob("*.json")):
                try:
                    job_id = identifier(path.stem)
                except ValueError:
                    continue
                result = inbox.result(job_id)
                if result is not None and (
                    result.get("state") in {"ROLLED_BACK", "FAILED"}
                    or result.get("state") == "COMMITTED"
                    and not path.with_name(job_id + ".rollback.json").exists()
                ):
                    continue
                request = read(path)
                decisions: list[dict[str, Any]] = []
                for action in ("commit", "rollback"):
                    decision = path.with_name(job_id + "." + action + ".json")
                    if decision.exists():
                        decisions.append(read(decision))
                checkpoint = self.directory / "checkpoints" / job_id / "head.json"
                pending.append(
                    {
                        "owner": OWNER,
                        "job_id": job_id,
                        "plan": request,
                        "decisions": decisions,
                        "checkpoint": read(checkpoint) if checkpoint.exists() else None,
                    }
                )
            require(len(pending) <= 1, "ASC_NATIVE_MULTIPLE_ACTIVE_JOBS")
            return pending[0] if pending else None

    def put_artifact(self, run_id: str, digest: str, raw: bytes) -> dict[str, Any]:
        require(
            bool(SHA.fullmatch(digest))
            and 4 <= len(raw) <= MAX_PLAN_BYTES
            and raw[:4] == b"GGUF",
            "ASC_NATIVE_ARTIFACT_INVALID",
        )
        require(
            checksum(raw) == "sha256:" + digest, "ASC_NATIVE_ARTIFACT_DIGEST_INVALID"
        )
        with self.lock():
            self.active(run_id)
            path = self.directory / "artifacts" / (digest + ".gguf")
            require(not path.is_symlink(), "ASC_NATIVE_ARTIFACT_INVALID")
            if path.exists():
                require(path.read_bytes() == raw, "ASC_NATIVE_ARTIFACT_COLLISION")
            else:
                atomic(path, raw)
        return {
            "owner": OWNER,
            "artifact_digest": "sha256:" + digest,
            "bytes": len(raw),
        }

    def artifact(self, run_id: str, digest: str) -> bytes:
        with self.lock():
            self.active(run_id)
            return self.read_artifact(digest)

    def read_artifact(self, digest: str) -> bytes:
        """Caller holds the native lock; checkpoint must not reacquire it."""
        require(bool(SHA.fullmatch(digest)), "ASC_NATIVE_ARTIFACT_INVALID")
        path = self.directory / "artifacts" / (digest + ".gguf")
        require(
            not path.is_symlink() and 4 <= path.stat().st_size <= MAX_PLAN_BYTES,
            "ASC_NATIVE_ARTIFACT_INVALID",
        )
        raw = path.read_bytes()
        require(
            checksum(raw) == "sha256:" + digest, "ASC_NATIVE_ARTIFACT_DIGEST_INVALID"
        )
        return raw

    def checkpoint(self, run_id: str, value: dict[str, Any]) -> dict[str, Any]:
        require(self.profile is not None, "ASC_TRAINING_REMOTE_EXECUTOR_NOT_CONFIGURED")
        assert self.profile is not None
        job_id = identifier(value.get("job_id"))
        require(
            value.get("owner") == OWNER and value.get("state") in NATIVE_STATES,
            "ASC_NATIVE_CHECKPOINT_INVALID",
        )
        sequence = value.get("bridge_revision")
        require(
            type(sequence) is int
            and 0 <= sequence < 2**63
            and len(encoded(value)) <= MAX_PLAN_BYTES,
            "ASC_NATIVE_CHECKPOINT_INVALID",
        )
        inbox = TrainingInbox(self.root, self.profile)
        with inbox.lock(), self.lock():
            self.active(run_id)
            request = read(self.root / "learning/requests" / (job_id + ".json"))
            digest = checksum(encoded(request))
            require(
                value.get("plan_digest") == digest,
                "ASC_NATIVE_CHECKPOINT_PLAN_MISMATCH",
            )
            phase = value["state"]
            if phase == "COMMITTED":
                decision = read(
                    self.root / "learning/requests" / (job_id + ".commit.json")
                )
                require(
                    request.get("validation_confirmed") is True
                    and decision.get("plan_digest") == digest,
                    "ASC_TRAINING_VALIDATION_NOT_CONFIRMED",
                )
                require(
                    not (
                        self.root / "learning/requests" / (job_id + ".rollback.json")
                    ).exists(),
                    "ASC_NATIVE_ROLLBACK_WINS",
                )
            if phase in {"EXPORTED", "PREPARED", "COMMITTED"}:
                artifact = value.get("adapter_sha256")
                require(
                    isinstance(artifact, str) and bool(SHA.fullmatch(artifact)),
                    "ASC_NATIVE_ARTIFACT_REQUIRED",
                )
                assert isinstance(artifact, str)
                self.read_artifact(artifact)
            directory = self.directory / "checkpoints" / job_id
            require(not directory.is_symlink(), "ASC_NATIVE_CHECKPOINT_INVALID")
            directory.mkdir(mode=0o700, exist_ok=True)
            head = directory / "head.json"
            if head.exists():
                prior = read(head)
                require(
                    sequence
                    in {prior["bridge_revision"], prior["bridge_revision"] + 1},
                    "ASC_NATIVE_CHECKPOINT_SEQUENCE_INVALID",
                )
                if sequence == prior["bridge_revision"]:
                    require(value == prior, "ASC_NATIVE_CHECKPOINT_COLLISION")
            else:
                require(
                    sequence == 0 and phase == "STARTED",
                    "ASC_NATIVE_CHECKPOINT_SEQUENCE_INVALID",
                )
            write(directory / (str(sequence) + ".json"), value, immutable=True)
            write(head, value)
            public = {
                k: v
                for k, v in value.items()
                if k not in {"baseline_config", "candidate_config"}
            }
            write(self.root / "learning/results" / (job_id + ".json"), public)
        return {
            "owner": OWNER,
            "job_id": job_id,
            "checkpoint_digest": checksum(encoded(value)),
            "bridge_revision": sequence,
        }
