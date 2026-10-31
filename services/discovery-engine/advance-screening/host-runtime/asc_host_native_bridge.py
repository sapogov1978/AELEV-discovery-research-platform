"""Fixed loopback client for the owner's Docker-authoritative Metal state."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import platform
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import asc_host_artifacts as artifacts
from asc_host_learning import (
    OWNER,
    PROFILE,
    checksum,
    encoded,
    identifier,
    read,
    validate_plan,
    write,
)

from advance_screening.native_weights import CHUNK_BYTES, WRITEBACK_BYTES, projection


def require(condition: bool, code: str) -> None:
    if not condition:
        raise ValueError(code)


def capture(root: Path, value: dict[str, Any]) -> None:
    """Retain every native transition before an asynchronous network handoff."""
    job = identifier(value["job_id"])
    revision = value["bridge_revision"]
    require(
        type(revision) is int and revision >= 0,
        "ASC_NATIVE_CHECKPOINT_SEQUENCE_INVALID",
    )
    directory = root / "native-bridge/checkpoints" / job
    require(
        not any(p.is_symlink() for p in (directory, *directory.parents)),
        "ASC_NATIVE_CACHE_SCOPE_CHANGED",
    )
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    write(directory / (str(revision) + ".json"), value, immutable=True)


class Client:
    """No URLs, host commands or admission rights can arrive from a page."""

    def __init__(
        self,
        root: Path,
        config: dict[str, Any],
        run_id: str,
        *,
        invitation: dict[str, Any] | None = None,
    ) -> None:
        self.root, self.config, self.run_id = root, config, identifier(run_id)
        if invitation is None:
            path = root / "native-compute.json"
            require(
                not path.is_symlink() and path.stat().st_mode & 0o077 == 0,
                "ASC_NATIVE_INVITATION_PRIVATE_REQUIRED",
            )
            invitation = read(path, limit=65536)
        self.invitation = invitation
        value = self.invitation
        fields = {
            "owner",
            "schema_version",
            "installation_id",
            "node_id",
            "model_digest",
            "engine_digest",
            "backend_port",
            "backend",
            "host_system",
            "bridge_port",
            "token",
            "training_profile",
        }
        require(
            set(value) == fields
            and value["owner"] == OWNER
            and value["schema_version"] == 1
            and value["host_system"]
            == platform.system()
            == config["host"]["system"]
            == "Darwin"
            and value["backend"] == config["selection"]["backend"] == "metal"
            and value["model_digest"] == config["model_digest"]
            and value["engine_digest"] == config["binary_digest"]
            and value["backend_port"] == config["port"]
            and type(value["bridge_port"]) is int
            and 1024 <= value["bridge_port"] <= 65535
            and isinstance(value["token"], str)
            and re.fullmatch(r"[A-Za-z0-9_-]{43,128}", value["token"]) is not None
            and value["training_profile"] in (None, PROFILE),
            "ASC_NATIVE_INVITATION_SCOPE_MISMATCH",
        )
        identifier(value["node_id"])
        self.last_ok = 0.0
        self.failure_code = "ASC_NATIVE_BRIDGE_UNAVAILABLE"
        self.bound = False
        self.sequence = 0
        counter = root / "native-outbox.json"
        if counter.exists():
            previous = read(counter)
            require(
                previous.get("node_id") == value["node_id"],
                "ASC_NATIVE_CACHE_SCOPE_CHANGED",
            )
            if previous.get("status", {}).get("run_id") == self.run_id:
                self.sequence = previous["sequence"]

    def request(
        self, method: str, path: str, raw: bytes = b"", *, binary: bool = False
    ) -> Any:
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.invitation["bridge_port"], timeout=5
        )
        try:
            connection.request(
                method,
                path,
                raw or None,
                {
                    "Content-Type": (
                        "application/octet-stream" if binary else "application/json"
                    ),
                    "Authorization": "Bearer " + self.invitation["token"],
                    "X-Aelev-Native-Run": self.run_id,
                },
            )
            response = connection.getresponse()
            result = response.read(32 * 1024**2 + 1)
            require(len(result) <= 32 * 1024**2, "ASC_NATIVE_RESPONSE_TOO_LARGE")
            if response.status != 200:
                code = "ASC_NATIVE_BRIDGE_UNAVAILABLE"
                try:
                    candidate = json.loads(result).get("code")
                    if isinstance(candidate, str) and re.fullmatch(
                        r"ASC_[A-Z0-9_]{1,120}", candidate
                    ):
                        code = candidate
                except (ValueError, AttributeError):
                    pass
                raise ValueError(code)
            if binary and method == "GET":
                return result
            value: Any = json.loads(result)
            require(isinstance(value, dict), "ASC_NATIVE_RECEIPT_INVALID")
            value = cast(dict[str, Any], value)
            require(
                value.get("owner") == OWNER,
                "ASC_NATIVE_RECEIPT_INVALID",
            )
            return cast(dict[str, Any], value)
        except (OSError, http.client.HTTPException):
            raise ValueError("ASC_NATIVE_BRIDGE_UNAVAILABLE") from None
        finally:
            connection.close()

    def bind(self) -> None:
        if not self.bound:
            binding = {
                k: self.invitation[k]
                for k in (
                    "owner",
                    "node_id",
                    "model_digest",
                    "engine_digest",
                    "backend_port",
                    "backend",
                    "host_system",
                )
            }
            binding["api_key"] = Path(self.config["api_key"]).read_text().strip()
            result = self.request("POST", "/v1/native/binding", encoded(binding))
            require(
                result.get("node_id") == self.invitation["node_id"]
                and result.get("binding_digest") == checksum(encoded(binding)),
                "ASC_NATIVE_RECEIPT_INVALID",
            )
            self.bound = True

    def publish(self) -> None:
        self.bind()
        status = read(self.root / "status.json", limit=65536)
        require(status.get("run_id") == self.run_id, "ASC_NATIVE_PUBLISHER_FENCED")
        self.sequence += 1
        packet = {
            "owner": OWNER,
            "node_id": self.invitation["node_id"],
            "sequence": self.sequence,
            "status": status,
        }
        write(self.root / "native-outbox.json", packet)
        result = self.request("POST", "/v1/native/status", encoded(packet))
        require(
            result.get("sequence") == self.sequence
            and result.get("status_digest") == checksum(encoded(status)),
            "ASC_NATIVE_RECEIPT_INVALID",
        )

    def sync(self) -> None:
        self.publish()
        pending = self.request("GET", "/v1/native/pending").get("pending")
        if pending is not None:
            require(
                self.invitation["training_profile"] == PROFILE,
                "ASC_TRAINING_REMOTE_EXECUTOR_NOT_CONFIGURED",
            )
            self.training(pending)
        self.last_ok = time.monotonic()

    def artifact_path(self, value: dict[str, Any]) -> Path:
        candidate = value.get("candidate_config", {})
        path = Path(candidate.get("adapter", ""))
        allowed = (self.root.parent / "training-runtime").resolve()
        require(
            path.is_absolute()
            and path.is_relative_to(allowed)
            and not any(p.is_symlink() for p in (path, *path.parents))
            and candidate.get("model_digest") == self.config["model_digest"]
            and candidate.get("binary_digest") == self.config["binary_digest"]
            and candidate.get("adapter_digest") == value.get("adapter_sha256"),
            "ASC_NATIVE_CACHE_SCOPE_CHANGED",
        )
        return path

    def restore_artifact(self, checkpoint: dict[str, Any]) -> None:
        digest = checkpoint.get("adapter_sha256")
        if digest is None:
            return
        require(
            isinstance(digest, str)
            and re.fullmatch(r"[a-f0-9]{64}", digest) is not None,
            "ASC_NATIVE_ARTIFACT_INVALID",
        )
        path = self.artifact_path(checkpoint)
        if path.exists():
            require(artifacts.digest(path) == digest, "ASC_NATIVE_ARTIFACT_COLLISION")
            return
        raw = self.request("GET", "/v1/native/artifacts/" + digest, binary=True)
        require(
            raw[:4] == b"GGUF" and hashlib.sha256(raw).hexdigest() == digest,
            "ASC_NATIVE_ARTIFACT_DIGEST_INVALID",
        )
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            artifacts.private(Path(temporary))
            os.link(
                temporary, path
            )  # Never overwrite a concurrently restored artifact.
        except FileExistsError:
            require(artifacts.digest(path) == digest, "ASC_NATIVE_ARTIFACT_COLLISION")
        finally:
            Path(temporary).unlink(missing_ok=True)

    def training(self, pending: dict[str, Any]) -> None:
        job = identifier(pending["job_id"])
        plan = validate_plan(pending["plan"], profile=PROFILE)
        require(plan["job_id"] == job, "ASC_NATIVE_CHECKPOINT_PLAN_MISMATCH")
        digest = checksum(encoded(plan))
        request = self.root / "learning/requests" / (job + ".json")
        journal = self.root / "learning/journal" / (job + ".json")
        checkpoint = pending.get("checkpoint")
        if checkpoint is not None:
            require(
                checkpoint.get("plan_digest") == digest,
                "ASC_NATIVE_CHECKPOINT_PLAN_MISMATCH",
            )
            if not journal.exists():
                require(
                    self.config
                    in (
                        checkpoint.get("baseline_config"),
                        checkpoint.get("candidate_config"),
                    ),
                    "ASC_NATIVE_CACHE_SCOPE_CHANGED",
                )
                self.restore_artifact(checkpoint)
                write(journal, checkpoint, immutable=True)
                capture(self.root, checkpoint)
        for decision in pending.get("decisions", []):
            require(
                set(decision) == {"owner", "job_id", "plan_digest", "action"}
                and decision["owner"] == OWNER
                and decision["job_id"] == job
                and decision["plan_digest"] == digest
                and decision["action"] in {"COMMIT", "ROLLBACK"},
                "ASC_TRAINING_COMPONENT_DECISION_INVALID",
            )
            write(
                request.with_name(job + "." + decision["action"].lower() + ".json"),
                decision,
                immutable=True,
            )
        write(request, plan, immutable=True)  # Decisions/tombstones arrive before work.
        if journal.exists():
            current = read(journal)
            require(
                "bridge_revision" in current,
                "ASC_NATIVE_LEGACY_TRAINING_REQUIRES_REVIEW",
            )
            capture(self.root, current)  # Recover a crash between journal and outbox.
        previous = checkpoint["bridge_revision"] if checkpoint is not None else -1
        directory = self.root / "native-bridge/checkpoints" / job
        if directory.exists():
            for path in sorted(directory.glob("*.json"), key=lambda p: int(p.stem)):
                value = read(path)
                revision = value["bridge_revision"]
                if revision <= previous:
                    continue
                require(
                    revision == previous + 1, "ASC_NATIVE_CHECKPOINT_SEQUENCE_INVALID"
                )
                if value["state"] in {"EXPORTED", "PREPARED", "COMMITTED"}:
                    artifact = self.artifact_path(value)
                    require(
                        4 <= artifact.stat().st_size <= 32 * 1024**2,
                        "ASC_NATIVE_ARTIFACT_INVALID",
                    )
                    raw = artifact.read_bytes()
                    require(
                        checksum(raw) == "sha256:" + value["adapter_sha256"],
                        "ASC_NATIVE_ARTIFACT_DIGEST_INVALID",
                    )
                    result = self.request(
                        "PUT",
                        "/v1/native/artifacts/" + value["adapter_sha256"],
                        raw,
                        binary=True,
                    )
                    require(
                        result.get("artifact_digest")
                        == "sha256:" + value["adapter_sha256"],
                        "ASC_NATIVE_RECEIPT_INVALID",
                    )
                result = self.request("POST", "/v1/native/checkpoint", encoded(value))
                require(
                    result.get("job_id") == job
                    and result.get("bridge_revision") == revision
                    and result.get("checkpoint_digest") == checksum(encoded(value)),
                    "ASC_NATIVE_RECEIPT_INVALID",
                )
                previous = revision

    def healthy(self) -> bool:
        return self.last_ok > 0 and 0 <= time.monotonic() - self.last_ok <= 10

    def restore_model(
        self,
        *,
        pulse: Callable[[], None] | None = None,
        stop: threading.Event | None = None,
    ) -> Path:
        """Rebuild only the selected base cache, never overwrite unknown bytes."""
        self.bind()
        info = self.request("GET", "/v1/native/model")
        model = self.config["model_identity"]
        expected = projection(model)
        require(
            info.get("model") == expected
            and expected["sha256"] == self.config["model_digest"]
            and type(info.get("chunk_bytes")) is int
            and 0 < info["chunk_bytes"] <= CHUNK_BYTES,
            "ASC_NATIVE_MODEL_IDENTITY_INVALID",
        )
        target = Path(self.config["model"])
        require(
            target.is_absolute()
            and target.name == model["file"]
            and not any(p.is_symlink() for p in (target, *target.parents)),
            "ASC_NATIVE_MODEL_CACHE_SCOPE_CHANGED",
        )

        def valid(path: Path) -> bool:
            if (
                path.is_symlink()
                or not path.is_file()
                or path.stat().st_size != model["bytes"]
            ):
                return False
            return artifacts.digest(path) == model["sha256"]

        if target.exists():
            require(valid(target), "ASC_NATIVE_MODEL_CACHE_CHANGED")
            return target
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        marker = target.with_name(target.name + ".native-cache.json")
        partial = target.with_name(target.name + ".native-cache-partial")
        scope = {
            "owner": OWNER,
            "schema_version": 1,
            "node_id": self.invitation["node_id"],
            "model": expected,
        }
        if marker.exists():
            require(read(marker) == scope, "ASC_NATIVE_MODEL_CACHE_SCOPE_CHANGED")
        else:
            require(
                not partial.exists() and not partial.is_symlink(),
                "ASC_NATIVE_UNKNOWN_MODEL_PARTIAL_PRESERVED",
            )
            write(marker, scope, immutable=True)
        require(not partial.is_symlink(), "ASC_NATIVE_MODEL_CACHE_SCOPE_CHANGED")
        require(
            not partial.exists() or partial.is_file(),
            "ASC_NATIVE_MODEL_CACHE_SCOPE_CHANGED",
        )
        offset = partial.stat().st_size if partial.exists() else 0
        if offset >= model["bytes"] and not valid(partial):
            rejected = target.parent / ".asc-model-interrupted"
            require(not rejected.is_symlink(), "ASC_NATIVE_MODEL_CACHE_SCOPE_CHANGED")
            rejected.mkdir(mode=0o700, exist_ok=True)
            require(
                len(list(rejected.iterdir())) < 3,
                "ASC_NATIVE_MODEL_RECOVERY_ATTEMPTS_EXHAUSTED",
            )
            destination = rejected / (artifacts.digest(partial) + ".partial")
            require(
                not destination.exists() and not destination.is_symlink(),
                "ASC_NATIVE_MODEL_REJECTED_PRESERVED",
            )
            partial.replace(destination)
            offset = 0
        require(
            shutil.disk_usage(target.parent).free
            >= model["bytes"] - offset + 64 * 1024**2,
            "ASC_NATIVE_MODEL_DISK_UNAVAILABLE",
        )
        deadline = time.monotonic() + 900
        synced = offset
        with partial.open("ab" if partial.exists() else "xb") as output:
            artifacts.private(partial)
            while offset < model["bytes"]:
                require(
                    time.monotonic() < deadline, "ASC_NATIVE_MODEL_RESTORE_DEADLINE"
                )
                require(
                    stop is None or not stop.is_set(),
                    "ASC_NATIVE_MODEL_CACHE_INTERRUPTED",
                )
                if pulse is not None:
                    pulse()
                raw: bytes = self.request(
                    "GET", "/v1/native/model/chunks/" + str(offset), binary=True
                )
                require(
                    len(raw) == min(info["chunk_bytes"], model["bytes"] - offset),
                    "ASC_NATIVE_MODEL_CHUNK_INVALID",
                )
                output.write(raw)
                output.flush()
                offset += len(raw)
                if offset - synced >= WRITEBACK_BYTES:
                    os.fsync(output.fileno())
                    synced = offset
            os.fsync(output.fileno())
        require(valid(partial), "ASC_NATIVE_MODEL_DIGEST_INVALID")
        try:
            os.link(partial, target)
        except FileExistsError:
            require(valid(target), "ASC_NATIVE_MODEL_CACHE_CHANGED")
        descriptor = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
            partial.unlink()
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return target

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.sync()
            except (OSError, ValueError, KeyError, TypeError) as error:
                self.last_ok = 0
                code = str(error)
                if re.fullmatch(r"ASC_[A-Z0-9_]{1,120}", code) is None:
                    code = "ASC_NATIVE_BRIDGE_UNAVAILABLE"
                self.failure_code = code
                artifacts.save(
                    self.root / "native-bridge-error.json",
                    {"owner": OWNER, "run_id": self.run_id, "code": code},
                )
            stop.wait(2)
