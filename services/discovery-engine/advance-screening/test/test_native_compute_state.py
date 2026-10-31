"""Native state preparation does not grant admission or permit two publishers."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from advance_screening.native_compute_state import NativeComputeState


def fixture(root: Path) -> tuple[NativeComputeState, dict[str, Any], str]:
    value = NativeComputeState(
        root,
        installation_id="test",
        node_id=str(uuid4()),
        model_digest="a" * 64,
        engine_digest="b" * 64,
        backend_port=18189,
    )
    value.bind(
        {
            key: value.expected[key]
            for key in (
                "owner",
                "node_id",
                "model_digest",
                "engine_digest",
                "backend_port",
                "backend",
                "host_system",
            )
        }
        | {"api_key": "z" * 64}
    )
    run = str(uuid4())
    status = {
        "owner": "advance-screening",
        "state": "READY",
        "updated_at": datetime.now(UTC).isoformat(),
        "run_id": run,
        "backend": "metal",
        "model_digest": "a" * 64,
        "engine_digest": "b" * 64,
        "admission": "NOT_GRANTED",
    }
    return (
        value,
        {
            "owner": "advance-screening",
            "node_id": value.expected["node_id"],
            "sequence": 1,
            "status": status,
        },
        run,
    )


def test_status_idempotence_keeps_original_observation(tmp_path: Path) -> None:
    value, packet, run = fixture(tmp_path)
    first = value.publish_status(packet, run)
    raw = (tmp_path / "native/status-head.json").read_bytes()
    assert value.publish_status(packet, run) == first
    assert (tmp_path / "native/status-head.json").read_bytes() == raw
    assert value.status()["updated_at"] == packet["status"]["updated_at"]
    assert len(list((tmp_path / "native/status-history").iterdir())) == 1
    assert value.backend() == ("host.docker.internal", 18189, "z" * 64)


def test_second_publisher_and_same_sequence_change_are_fenced(tmp_path: Path) -> None:
    value, packet, run = fixture(tmp_path)
    value.publish_status(packet, run)
    packet["status"]["state"] = "BLOCKED_MEMORY"
    with pytest.raises(ValueError, match="SEQUENCE_COLLISION"):
        value.publish_status(packet, run)
    other = str(uuid4())
    packet["status"]["run_id"] = other
    with pytest.raises(ValueError, match="PUBLISHER_ALREADY_ACTIVE"):
        value.publish_status(packet, other)


@pytest.mark.parametrize(
    "field,replacement,code",
    [
        ("admission", "GRANTED", "ADMISSION_FORBIDDEN"),
        ("model_digest", "f" * 64, "RELEASE_MISMATCH"),
        (
            "updated_at",
            (datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
            "STATUS_STALE",
        ),
    ],
)
def test_host_cannot_admit_or_substitute_release(
    tmp_path: Path, field: str, replacement: str, code: str
) -> None:
    value, packet, run = fixture(tmp_path)
    packet["status"][field] = replacement
    with pytest.raises(ValueError, match=code):
        value.publish_status(packet, run)


def test_lost_bridge_key_is_not_rotated_implicitly(tmp_path: Path) -> None:
    value, _, _ = fixture(tmp_path)
    (tmp_path / "native/bridge.key").unlink()
    with pytest.raises(ValueError, match="MISSING_TOKEN_PRESERVED"):
        NativeComputeState(
            tmp_path,
            installation_id="test",
            node_id=value.expected["node_id"],
            model_digest="a" * 64,
            engine_digest="b" * 64,
            backend_port=18189,
        )


def test_content_addressed_artifact_and_disabled_training(tmp_path: Path) -> None:
    value, packet, run = fixture(tmp_path)
    value.publish_status(packet, run)
    raw = b"GGUFimmutable fixture"
    digest = hashlib.sha256(raw).hexdigest()
    assert value.put_artifact(run, digest, raw)["artifact_digest"] == "sha256:" + digest
    assert value.artifact(run, digest) == raw
    assert value.pending(run) is None
    with pytest.raises(ValueError, match="REMOTE_EXECUTOR_NOT_CONFIGURED"):
        value.checkpoint(run, {})
