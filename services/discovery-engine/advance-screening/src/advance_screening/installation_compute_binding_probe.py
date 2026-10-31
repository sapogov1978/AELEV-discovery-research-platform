"""Verify an approved endpoint without changing a release or loading the model."""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .events import object_value
from .installation_journal import load, reason
from .installation_plan import Plan
from .installation_spire import control_descriptor, parameters
from .json_codec import encode
from .model_runtime import ModelUnavailable
from .qwen import ModelClient, verify_host_status, verify_release
from .qwen_failures import HOST_REASONS


def probe(
    plan: Plan, root: Path, release_raw: bytes, release_digest: str
) -> dict[str, Any]:
    """The exact immutable release remains authoritative, including engine/LoRA."""
    release = verify_release(release_raw, release_digest, environment=plan.environment)
    descriptor = control_descriptor(parameters(plan))
    client = ModelClient(root, release["model_sha256"], descriptor=descriptor)
    status = client.request("/v1/runtime/status")
    if status.get("installation_id") != plan.installation_id:
        raise ValueError("ASC_INSTALL_COMPUTE_BINDING_IDENTITY_MISMATCH")
    verify_host_status(
        root,
        release["model_sha256"],
        release["engine_sha256"],
        release.get("adapter_sha256"),
        observation=status,
        allow_unready=True,
    )
    try:
        run = status["run_id"]
        if (
            not isinstance(run, str)
            or str(uuid.UUID(run)) != run
            or not uuid.UUID(run).int
            or type(status.get("supervisor_pid")) is not int
            or not 0 < status["supervisor_pid"] < 2**31
            or status.get("state")
            not in {"READY", "STARTING", "BLOCKED_MEMORY", "FAILED"}
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ValueError("ASC_INSTALL_COMPUTE_BINDING_STATUS_INVALID") from None
    cause = status.get("reason")
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "code": "ASC_INSTALL_COMPUTE_BINDING_TRANSPORT_VERIFIED_NOT_APPLIED",
        "installation_id": plan.installation_id,
        "descriptor": descriptor,
        "release_digest": release_digest,
        "model_sha256": release["model_sha256"],
        "engine_sha256": release["engine_sha256"],
        "adapter_sha256": release.get("adapter_sha256"),
        "runtime_state": status["state"],
        "runtime_reason": (
            cause if isinstance(cause, str) and cause in HOST_REASONS else None
        ),
        "runtime_observed_at": status["updated_at"],
        "checked_at": datetime.now(UTC).isoformat(),
        "runtime_run_id": run,
        "model_ready": False,
        "binding_applied": False,
        "inference_requested": False,
        "queue_resumed": False,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--release-sha256", required=True)
    args = parser.parse_args()
    try:
        plan = Plan.model_validate(object_value(load(args.plan, 131072)))
        if args.release.is_symlink() or args.release.stat().st_size > 65536:
            raise ValueError("ASC_INSTALL_COMPUTE_BINDING_RELEASE_INVALID")
        with args.release.open("rb") as stream:
            release_raw = stream.read(65537)
        result = probe(plan, args.root, release_raw, args.release_sha256)
        sys.stdout.buffer.write(encode(result) + b"\n")
    except (OSError, ValueError, KeyError, TypeError, ModelUnavailable) as error:
        code = reason(error)
        if isinstance(error, ModelUnavailable):
            code = "ASC_INSTALL_COMPUTE_BINDING_NOT_READY"
        if re.fullmatch(r"ASC_INSTALL_[A-Z0-9_]{1,96}", code) is None:
            code = "ASC_INSTALL_COMPUTE_BINDING_NOT_READY"
        logging.getLogger(__name__).error(json.dumps({"code": code}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
