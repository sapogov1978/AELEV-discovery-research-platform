"""Bounded native learning jobs; invoked only by the owner's locked supervisor."""

from __future__ import annotations

import contextlib
import copy
import http.client
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any, cast

import asc_host_artifacts as artifacts
import asc_host_hardware as hardware
import asc_host_training as training

HERE = Path(__file__).resolve().parent
sys.path.insert(
    0, str(HERE / "src" if (HERE / "src").is_dir() else HERE.parent / "src")
)
from advance_screening import relevance_profile  # noqa: E402
from advance_screening.training_protocol import (  # noqa: E402
    CUDA_PROFILE,
    NATIVE_STATES,
    OWNER,
    PROFILE,
    checksum,
    encoded,
    identifier,
    read,
    validate_plan,
    write,
)


def prepare(config: dict[str, Any], root: Path) -> None:
    """Expose only bounded request/result directories, never native credentials."""
    from asc_host_client_export import client_mode

    spool = root / "learning"
    spool.mkdir(exist_ok=True, mode=0o700)
    for name in ("requests", "results"):
        directory = spool / name
        directory.mkdir(exist_ok=True, mode=0o700)
        marker = directory / "owner.json"
        if marker.exists():
            if read(marker) not in (
                {"owner": OWNER},
                {"owner": OWNER, "schema_version": 1},
            ):
                raise ValueError("ASC_TRAINING_BRIDGE_OWNER_INVALID")
        else:
            write(marker, {"owner": OWNER}, immutable=True)
        client_mode(marker, config)
        client_mode(directory, config, directory=True)
        if name == "requests" and os.name != "nt":
            directory.chmod(0o2770)
    (spool / "journal").mkdir(exist_ok=True, mode=0o700)


def pending(root: Path) -> Path | None:
    spool = root / "learning"
    if not spool.is_dir():
        return None
    paths = sorted((spool / "requests").glob("*.json"))
    for path in paths:
        try:
            job_id = identifier(path.stem)
        except ValueError:
            continue
        result = spool / "results" / (job_id + ".json")
        if not result.exists():
            return path
        state = read(result).get("state")
        if (
            state == "COMMITTED"
            and (spool / "requests" / (job_id + ".rollback.json")).exists()
        ):
            return path
        if state not in {"FAILED", "ROLLED_BACK", "COMMITTED"}:
            return path
    return None


class ComputationStop(threading.Event):
    """Cancel only this owned computation when compensation arrives."""

    def __init__(self, parent: threading.Event, rollback: Path) -> None:
        super().__init__()
        self.done = threading.Event()

        def watch() -> None:
            while not self.done.wait(0.5):
                if parent.is_set() or rollback.exists():
                    self.set()
                    return

        self.watcher = threading.Thread(target=watch, daemon=True)
        self.watcher.start()

    def close(self) -> None:
        self.done.set()
        self.watcher.join(timeout=2)


def request(config: dict[str, Any], path: str, value: dict[str, Any]) -> dict[str, Any]:
    connection = http.client.HTTPConnection("127.0.0.1", config["port"], timeout=900)
    try:
        connection.request(
            "POST",
            path,
            body=encoded(value),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer "
                + Path(config["api_key"]).read_text().strip(),
            },
        )
        response = connection.getresponse()
        raw = response.read(1048577)
        if response.status != 200 or len(raw) > 1048576:
            raise ValueError("ASC_TRAINING_INFERENCE_FAILED")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("ASC_TRAINING_INFERENCE_INVALID")
        return cast(dict[str, Any], result)
    except TimeoutError:
        raise ValueError("ASC_TRAINING_INFERENCE_TIMEOUT") from None
    except (ConnectionError, http.client.HTTPException):
        raise ValueError("ASC_TRAINING_INFERENCE_INTERRUPTED") from None
    finally:
        connection.close()


@contextlib.contextmanager
def engine(
    root: Path, config: dict[str, Any], stop: threading.Event
) -> Generator[None]:
    from asc_host_runtime import command, full_offload, ready, rss_bytes

    required = (
        2 * 1024**3 if config["selection"]["backend"] == "cuda" else int(6.5 * 1024**3)
    )
    if not hardware.memory_safe(config["host"], required):
        raise ValueError("ASC_MLX_BLOCKED_MEMORY")
    log_path = root / "learning" / "evaluation.log"
    if log_path.is_symlink():
        raise ValueError("ASC_TRAINING_LOG_INVALID")
    environment = artifacts.child_environment()
    environment["GGML_CACHE_DIR"] = str(root / "shader-cache")
    environment["CUDA_VISIBLE_DEVICES"] = ",".join(config["selection"]["devices"])
    with log_path.open("ab") as log:
        artifacts.private(log_path)
        offset = log.tell()
        child = subprocess.Popen(
            command(config), env=environment, stdout=log, stderr=log
        )
        watchdog_stop = threading.Event()
        failed: list[str] = []

        def watch() -> None:
            started = time.monotonic()
            while not watchdog_stop.wait(2):
                try:
                    gpu_exceeded = (
                        config["selection"]["backend"] == "cuda"
                        and config["host"].get("container") is True
                        and hardware.cuda_device_bytes(config["selection"]["devices"])
                        > config["memory_gib"] * 1024**3
                    )
                except (OSError, ValueError):
                    gpu_exceeded = True
                if (
                    stop.is_set()
                    or not hardware.memory_safe(config["host"], 512 * 1024**2)
                    or rss_bytes(child.pid, config["host"]["system"])
                    > config["memory_gib"] * 1024**3
                    or time.monotonic() - started > 6 * 3600
                    or gpu_exceeded
                ):
                    failed.append("ASC_TRAINING_INFERENCE_INTERRUPTED")
                    child.terminate()
                    return

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            started = time.monotonic()
            while child.poll() is None and not ready(config):
                if stop.wait(2) or time.monotonic() - started > 900:
                    raise ValueError("ASC_TRAINING_INFERENCE_START_TIMEOUT")
            if child.poll() is not None:
                raise ValueError("ASC_TRAINING_INFERENCE_EXITED")
            with log_path.open("rb") as source:
                source.seek(offset)
                offload = source.read().decode(errors="replace")
            if not full_offload(offload, config["selection"]["backend"]):
                raise ValueError("ASC_TRAINING_GPU_OFFLOAD_NOT_CONFIRMED")
            yield
            if failed or child.poll() is not None:
                raise ValueError("ASC_TRAINING_INFERENCE_INTERRUPTED")
        finally:
            watchdog_stop.set()
            watcher.join(timeout=3)
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=15)


def evaluate(
    root: Path, config: dict[str, Any], plan: dict[str, Any], stop: threading.Event
) -> list[dict[str, Any]]:
    answers: list[dict[str, Any]] = []
    with engine(root, config, stop):
        for row in plan["records"]:
            if row["split"] != "HOLDOUT":
                continue
            payload = {
                "messages": row["messages"],
                **plan["baseline_release"]["sampling"],
                "chat_template_kwargs": {"enable_thinking": False},
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "site_screening",
                        "strict": True,
                        "schema": relevance_profile.SCHEMA,
                    },
                },
            }
            prompt = request(config, "/apply-template", payload)["prompt"]
            tokens = request(
                config, "/tokenize", {"content": prompt, "add_special": False}
            )["tokens"]
            if len(tokens) + 32 > 4096:
                raise ValueError("ASC_TRAINING_HOLDOUT_CONTEXT_EXCEEDED")
            started = time.monotonic()
            envelope = request(config, "/v1/chat/completions", payload)
            choice = envelope["choices"][0]
            content = choice["message"]["content"]
            if not isinstance(content, str) or len(content) > 4096:
                raise ValueError("ASC_TRAINING_HOLDOUT_ANSWER_INVALID")
            answer = json.loads(content)
            _, errors = relevance_profile.validate(answer)
            if errors or choice.get("finish_reason") != "stop":
                raise ValueError("ASC_TRAINING_HOLDOUT_ANSWER_INVALID")
            answers.append(
                {
                    "decision_id": row["decision_id"],
                    **answer,
                    "response": content,
                    "request_digest": checksum(encoded(payload)),
                    "model_seconds": time.monotonic() - started,
                    "input_tokens": len(tokens),
                }
            )
    return answers


def execute(
    root: Path, path: Path, stop: threading.Event, *, runtime_lock_fd: int | None = None
) -> None:
    """Resume checkpoints or preserve interrupted artifacts and restore baseline."""
    from asc_host_client_export import client_mode

    job_id = identifier(path.stem)
    config = read(root / "config.json")
    profile = PROFILE
    if config.get("selection", {}).get("backend") == "cuda":
        import asc_host_cuda_learning as cuda_learning

        if cuda_learning.available():
            profile = CUDA_PROFILE
    plan = validate_plan(read(path), profile=profile)
    if plan["job_id"] != job_id:
        raise ValueError("ASC_TRAINING_JOB_PATH_MISMATCH")
    spool = root / "learning"
    journal = spool / "journal" / (job_id + ".json")
    result_path = spool / "results" / (job_id + ".json")
    state: dict[str, Any] = (
        read(journal)
        if journal.exists()
        else {
            "owner": OWNER,
            "job_id": job_id,
            "plan_digest": checksum(encoded(plan)),
            "state": "STARTED",
            "baseline_config": config,
        }
    )
    if state["plan_digest"] != checksum(encoded(plan)):
        raise ValueError("ASC_TRAINING_COMPONENT_COLLISION")

    def save(phase: str, **fields: Any) -> None:
        if phase not in NATIVE_STATES:
            raise ValueError("ASC_TRAINING_COMPONENT_STATE_INVALID")
        state.update(state=phase, **fields)
        if config.get("native_compute"):
            state["bridge_revision"] = state.get("bridge_revision", -1) + 1
        write(journal, state)
        if config.get("native_compute"):
            from asc_host_native_bridge import capture

            capture(root, state)
        public = {
            key: value
            for key, value in state.items()
            if key not in {"baseline_config", "candidate_config"}
        }
        write(result_path, public)
        client_mode(result_path, config)

    baseline = state["baseline_config"]
    if state["state"] in {"RETRY", "WAITING_MEMORY"}:
        if state.get("retry_at", 0) > time.time():
            return
        state["state"] = state["resume_phase"]
    rollback = spool / "requests" / (job_id + ".rollback.json")
    computation_stop = ComputationStop(stop, rollback)
    try:
        if rollback.exists():
            if read(rollback) != {
                "owner": OWNER,
                "job_id": job_id,
                "plan_digest": state["plan_digest"],
                "action": "ROLLBACK",
            }:
                raise ValueError("ASC_TRAINING_COMPONENT_DECISION_INVALID")
            artifacts.save(root / "config.json", baseline)
            save(
                "ROLLED_BACK",
                baseline_restored=True,
                reason=(
                    "ASC_LORA_REAL_VALIDATION_PENDING"
                    if not plan["validation_confirmed"]
                    else "ASC_TRAINING_ROLLED_BACK"
                ),
            )
            return
        expected = plan["baseline_release"]
        if any(
            expected.get(release_key) != baseline.get(config_key)
            for release_key, config_key in (
                ("model_sha256", "model_digest"),
                ("engine_sha256", "binary_digest"),
                ("adapter_sha256", "adapter_digest"),
            )
        ) or not all(
            isinstance(expected.get(key), str)
            and re.fullmatch(r"[0-9a-f]{64}", expected[key])
            for key in ("model_sha256", "engine_sha256")
        ):
            raise ValueError("ASC_TRAINING_BASELINE_IDENTITY_MISMATCH")
        if state["state"] == "STARTED":
            if config.get("native_compute") and "bridge_revision" not in state:
                save("STARTED")
            else:
                write(journal, state)
            save(
                "BASELINE",
                baseline_answers=evaluate(root, baseline, plan, computation_stop),
            )
        if state["state"] == "BASELINE":
            save("TRAINING")
        if state["state"] == "TRAINING":
            capsule = {
                "owner": OWNER,
                "schema_version": 1,
                "profile": plan["profile"],
                "quality_admitted": False,
                "records": [
                    row for row in plan["records"] if row["split"] != "HOLDOUT"
                ],
            }
            capsule_path = spool / "journal" / (job_id + ".capsule.json")
            write(capsule_path, capsule, immutable=True)
            if plan["profile"] == CUDA_PROFILE:
                import asc_host_cuda_learning as cuda_learning

                adapter_path = cuda_learning.candidate(
                    root, plan, capsule_path, computation_stop, runtime_lock_fd
                )
            else:
                training_root = artifacts.owner_root(root.parent / "training-runtime")
                if not (training_root / "installation.json").is_file():
                    training.install(training_root)
                if not (training_root / "source-inventory.json").is_file():
                    training.fetch(training_root, stop=computation_stop)
                quantized = training.quantized_base(training_root)
                if not (quantized / "asc-inventory.json").is_file():
                    training.computation(
                        training_root,
                        "prepare",
                        None,
                        None,
                        root,
                        runtime_held=True,
                        stop=computation_stop,
                    )
                sha = artifacts.digest(capsule_path)
                adapter = training_root / "jobs" / sha
                if not (adapter / "result.json").is_file():
                    training.computation(
                        training_root,
                        "train",
                        capsule_path,
                        sha,
                        root,
                        runtime_held=True,
                        stop=computation_stop,
                    )
                result_sha = artifacts.digest(adapter / "result.json")
                exported = training_root / "exports" / result_sha
                if not (exported / "export.json").exists():
                    training.export(training_root, root, adapter, result_sha)
                adapter_path = exported / "adapter.gguf"
            candidate = copy.deepcopy(baseline)
            candidate.update(
                adapter=str(adapter_path), adapter_digest=artifacts.digest(adapter_path)
            )
            save(
                "EXPORTED",
                candidate_config=candidate,
                adapter_sha256=candidate["adapter_digest"],
            )
        if state["state"] == "EXPORTED":
            save(
                "PREPARED",
                candidate_answers=evaluate(
                    root, state["candidate_config"], plan, computation_stop
                ),
                engine_inference_verified=True,
                holdout_evaluated=True,
            )
        if state["state"] == "PREPARED":
            # ROLLBACK always wins if both records exist. An immutable commit
            # cannot erase a subsequent explicit compensation.
            rollback = spool / "requests" / (job_id + ".rollback.json")
            commit = spool / "requests" / (job_id + ".commit.json")
            action = (
                rollback if rollback.exists() else commit if commit.exists() else None
            )
            if action is not None:
                decision = read(action)
                if decision != {
                    "owner": OWNER,
                    "job_id": job_id,
                    "plan_digest": state["plan_digest"],
                    "action": "ROLLBACK" if action == rollback else "COMMIT",
                }:
                    raise ValueError("ASC_TRAINING_COMPONENT_DECISION_INVALID")
                if action == commit and not plan["validation_confirmed"]:
                    raise ValueError("ASC_TRAINING_VALIDATION_NOT_CONFIRMED")
                selected = state["candidate_config"] if action == commit else baseline
                artifacts.save(root / "config.json", selected)
                save(
                    "COMMITTED" if action == commit else "ROLLED_BACK",
                    baseline_restored=action == rollback,
                    reason=(
                        None
                        if action == commit
                        else (
                            "ASC_LORA_REAL_VALIDATION_PENDING"
                            if not plan["validation_confirmed"]
                            else "ASC_TRAINING_QUALITY_NOT_IMPROVED"
                        )
                    ),
                )
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        IndexError,
        subprocess.SubprocessError,
    ) as error:
        artifacts.save(root / "config.json", baseline)
        code = str(error)
        if not re.fullmatch(r"ASC_[A-Z0-9_]{1,120}", code):
            code = "ASC_TRAINING_NATIVE_EXECUTOR_FAILED"
        attempt = state.get("failure_count", 0) + 1
        if (
            code in {"ASC_MLX_BLOCKED_MEMORY", "ASC_CUDA_TRAINING_MEMORY_UNAVAILABLE"}
            and not computation_stop.is_set()
        ):
            save(
                "WAITING_MEMORY",
                reason=code,
                resume_phase=state["state"],
                retry_at=time.time() + 30,
            )
            return
        retryable = code in {
            "ASC_MLX_BLOCKED_MEMORY",
            "ASC_TRAINING_INFERENCE_START_TIMEOUT",
            "ASC_TRAINING_INFERENCE_EXITED",
            "ASC_TRAINING_INFERENCE_INTERRUPTED",
            "ASC_TRAINING_INFERENCE_TIMEOUT",
            "ASC_CUDA_SOURCE_FETCH_FAILED",
            "ASC_CUDA_TRAINING_OUT_OF_MEMORY",
        }
        if retryable and attempt < 3 and not computation_stop.is_set():
            save(
                "RETRY",
                reason=code,
                resume_phase=state["state"],
                failure_count=attempt,
                retry_at=time.time() + (30 if attempt == 1 else 120),
            )
        else:
            save("FAILED", reason=code, baseline_restored=True, failure_count=attempt)
    finally:
        computation_stop.close()
