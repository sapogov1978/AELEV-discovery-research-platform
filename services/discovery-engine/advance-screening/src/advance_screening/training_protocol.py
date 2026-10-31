"""Private bounded training-component messages; no inter-service contract."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any, NotRequired, TypedDict, cast

OWNER = "advance-screening"
NATIVE_STATES = frozenset(
    {
        "STARTED",
        "BASELINE",
        "TRAINING",
        "EXPORTED",
        "PREPARED",
        "RETRY",
        "WAITING_MEMORY",
        "COMMITTED",
        "ROLLED_BACK",
        "FAILED",
    }
)
LABELS = ("SUBJECT_MATCH", "SUBJECT_MISMATCH")
MAX_PLAN_BYTES = 32 * 1024**2


class TrainingProfile(TypedDict):
    version: str
    quantization_bits: int
    quantization_group_size: int
    rank: int
    scale: float
    last_layers: int
    modules: list[str]
    learning_rate: float
    max_sequence_tokens: int
    seed: int
    batch_size: int
    gradient_checkpointing: bool
    target: str
    selected_class_target: float
    opposite_class_target: float
    quantization_format: NotRequired[str]


PROFILE: TrainingProfile = {
    "version": "ASC_MLX_BINARY_V1",
    "quantization_bits": 4,
    "quantization_group_size": 64,
    "rank": 8,
    "scale": 2.0,
    "last_layers": 4,
    "modules": ["self_attn.q_proj", "self_attn.v_proj"],
    "learning_rate": 0.0001,
    "max_sequence_tokens": 4096,
    "seed": 42,
    "batch_size": 1,
    "gradient_checkpointing": True,
    "target": "SMOOTHED_BOOLEAN_LITERAL_ONLY",
    "selected_class_target": 0.9,
    "opposite_class_target": 0.1,
}

# NF4 and MLX group quantization are different executable profiles, not aliases.
CUDA_PROFILE: TrainingProfile = {
    **PROFILE,
    "version": "ASC_CUDA_NF4_BINARY_V1",
    "quantization_format": "NF4_DOUBLE_QUANT_BFLOAT16",
}


def encoded(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


def checksum(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


def identifier(value: object) -> str:
    if not isinstance(value, str) or str(uuid.UUID(value)) != value:
        raise ValueError("ASC_TRAINING_JOB_ID_INVALID")
    return value


def read(path: Path, *, limit: int = MAX_PLAN_BYTES) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise ValueError("ASC_TRAINING_COMPONENT_FILE_INVALID")
    raw = path.read_bytes()
    if len(raw) > limit:
        raise ValueError("ASC_TRAINING_COMPONENT_FILE_INVALID")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("ASC_TRAINING_COMPONENT_OBJECT_REQUIRED")
    return cast(dict[str, Any], value)


def write(path: Path, value: dict[str, Any], *, immutable: bool = False) -> None:
    raw = encoded(value)
    if len(raw) > MAX_PLAN_BYTES or path.is_symlink():
        raise ValueError("ASC_TRAINING_COMPONENT_FILE_INVALID")
    if immutable and path.exists():
        if path.read_bytes() != raw:
            raise ValueError("ASC_TRAINING_COMPONENT_COLLISION")
        return
    descriptor, temporary = tempfile.mkstemp(prefix=".training-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o640)
        if immutable:
            try:
                os.link(temporary, path)
            except FileExistsError:
                if path.read_bytes() != raw:
                    raise ValueError("ASC_TRAINING_COMPONENT_COLLISION") from None
        else:
            os.replace(temporary, path)
        if os.name != "nt":
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def validate_plan(
    value: dict[str, Any], *, profile: TrainingProfile = PROFILE
) -> dict[str, Any]:
    if (
        profile not in (PROFILE, CUDA_PROFILE)
        or value.get("owner") != OWNER
        or value.get("schema_version") != 1
        or value.get("profile") != profile
        or type(value.get("validation_confirmed")) is not bool
        or not isinstance(value.get("records"), list)
        or not 6 <= len(value["records"]) <= 2000
        or not isinstance(value.get("baseline_release"), dict)
    ):
        raise ValueError("ASC_TRAINING_PLAN_INVALID")
    identifier(value["job_id"])
    decisions: set[str] = set()
    sites: dict[str, str] = {}
    families: dict[str, str] = {}
    classes: set[tuple[str, str]] = set()
    for item in value["records"]:
        if not isinstance(item, dict):
            raise ValueError("ASC_TRAINING_PLAN_RECORD_INVALID")
        row = cast(dict[str, Any], item)
        if (
            row.get("label_owner") != OWNER
            or row.get("split") not in {"TRAIN", "VALIDATION", "HOLDOUT"}
            or row.get("label") not in {"SUBJECT_MATCH", "SUBJECT_MISMATCH"}
            or not isinstance(row.get("decision_id"), str)
            or not row["decision_id"]
            or row["decision_id"] in decisions
            or not isinstance(row.get("messages"), list)
            or len(row["messages"]) != 2
        ):
            raise ValueError("ASC_TRAINING_PLAN_RECORD_INVALID")
        decisions.add(row["decision_id"])
        for mapping, key in ((sites, "site_id"), (families, "source_family_id")):
            name = row.get(key)
            if (
                not isinstance(name, str)
                or not re.fullmatch(r"[0-9a-f]{64}", name)
                or mapping.get(name, row["split"]) != row["split"]
            ):
                raise ValueError("ASC_TRAINING_PLAN_LEAK")
            mapping[name] = row["split"]
        for item, role in zip(row["messages"], ("system", "user"), strict=True):
            if not isinstance(item, dict):
                raise ValueError("ASC_TRAINING_PLAN_MESSAGES_INVALID")
            message = cast(dict[str, Any], item)
            if (
                set(message) != {"role", "content"}
                or message["role"] != role
                or not isinstance(message["content"], str)
            ):
                raise ValueError("ASC_TRAINING_PLAN_MESSAGES_INVALID")
        classes.add((row["split"], row["label"]))
    if classes != {
        (s, label)
        for s in ("TRAIN", "VALIDATION", "HOLDOUT")
        for label in ("SUBJECT_MATCH", "SUBJECT_MISMATCH")
    }:
        raise ValueError("ASC_TRAINING_PLAN_CLASSES_MISSING")
    if len(encoded(value)) > MAX_PLAN_BYTES:
        raise ValueError("ASC_TRAINING_PLAN_TOO_LARGE")
    return value
