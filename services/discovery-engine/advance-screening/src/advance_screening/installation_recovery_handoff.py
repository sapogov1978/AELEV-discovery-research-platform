"""Bridge a verified paused release to the existing public recovery operator."""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any

from . import installation_activation as activation
from . import installation_handover as handover
from . import installation_recovery as recovery
from .events import object_value
from .installation_docker import Docker
from .installation_journal import reason
from .installation_operator import operation
from .installation_scope import ROLES
from .json_codec import encode


def disabled() -> dict[str, Any]:
    return {"Name": "no", "MaximumRetryCount": 0}


def request(value: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    action = value.get("action")
    fields = {"owner", "schema_version", "action", "activation"}
    if action == "confirm":
        fields.add("receipt")
    if (
        set(value) != fields
        or value.get("owner") != "advance-screening"
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or action not in {"prepare", "confirm"}
    ):
        raise ValueError("ASC_INSTALL_RECOVERY_HANDOFF_REQUEST_INVALID")
    return action, object_value(value["activation"])


def replacement(
    source: dict[str, Any], report: dict[str, Any], docker: Docker
) -> dict[str, Any]:
    captured = {
        "schema_version": 1,
        "daemon_id": source["daemon_id"],
        "action": "status",
        "targets": [
            {"name": name, "expected": row["expected"]}
            for name, row in sorted(source["targets"].items())
        ],
    }
    replacements = {
        row["name"]: (source["targets"][row["name"]]["native_count"], row["image"])
        for row in report["roles"].values()
    }
    if (
        report["code"] != "ASC_INSTALL_RUNTIME_STARTED_HANDOVER_PENDING"
        or report["installation_id"] != docker.installation_id
        or set(report["roles"]) != ROLES
    ):
        raise ValueError("ASC_INSTALL_RECOVERY_HANDOFF_RELEASE_INVALID")
    return recovery.command(captured, "replace", replacements=replacements)


def pending_budgets(source: dict[str, Any]) -> dict[str, Any]:
    """Observation only: allow partial public replace, never grant attempts."""
    return {
        row["expected"]["service"].removeprefix("advance-screening-"): {
            "policies": [disabled()]
            + [
                {"Name": "on-failure", "MaximumRetryCount": limit}
                for limit in range(1, max(0, 3 - row["attempts"]) + 1)
                if not row.get("automatic_recovery", False)
            ],
            "native_count": None,
            "allow_restarted": True,
        }
        for row in source["targets"].values()
    }


def confirmed_policy(row: dict[str, Any], baseline: dict[str, Any]) -> int:
    """Preserve the public operator's selected mode without granting attempts."""
    automatic = baseline.get("automatic_recovery", False)
    if (
        type(automatic) is not bool
        or type(row.get("automatic_recovery", False)) is not bool
        or row.get("automatic_recovery", False) != automatic
    ):
        raise ValueError("ASC_INSTALL_RECOVERY_HANDOFF_BUDGET_UNCONFIRMED")
    if automatic:
        valid = (
            row["policy_limit"] == 0
            and row["blocked"] is False
            and row["code"] in {"AUTOMATIC_REPLACED", "AUTOMATIC_RESTARTED", "HEALTHY"}
        )
    else:
        valid = (
            row["policy_limit"] <= max(0, 3 - baseline["attempts"])
            and row["blocked"] == (row["attempts"] >= 3)
            and (
                row["code"] == "CIRCUIT_OPEN"
                if row["blocked"]
                else row["policy_limit"] >= 1
                and row["code"]
                in {
                    "REPLACED_BUDGET_PRESERVED",
                    "OBSERVING",
                    "NATIVE_RESTART_OBSERVED",
                }
            )
        )
    if not valid:
        raise ValueError("ASC_INSTALL_RECOVERY_HANDOFF_BUDGET_UNCONFIRMED")
    return 0 if row["blocked"] else int(row["policy_limit"])


def confirmed_budgets(
    receipt: dict[str, Any],
    source: dict[str, Any],
    report: dict[str, Any],
    context: Path,
    docker: Docker,
) -> dict[str, Any]:
    if (
        set(receipt) != {"schema_version", "daemon_id", "targets"}
        or type(receipt.get("schema_version")) is not int
        or receipt["schema_version"] != 1
        or receipt["daemon_id"] != source["daemon_id"]
        or set(object_value(receipt["targets"])) != set(source["targets"])
    ):
        raise ValueError("ASC_INSTALL_RECOVERY_HANDOFF_RECEIPT_INVALID")
    budgets: dict[str, Any] = {}
    for role, released in report["roles"].items():
        name = released["name"]
        baseline = source["targets"][name]
        row = object_value(receipt["targets"][name])
        created = activation.public(context / role / "replacement" / "created.json")
        expected = {
            "id": released["container_id"],
            "image": released["image"],
            "project": docker.project,
            "service": "advance-screening-" + role,
            "config_hash": created["config_hash"],
        }
        if (
            set(row) - {"automatic_recovery"}
            != {
                "expected",
                "attempts",
                "native_count",
                "policy_limit",
                "blocked",
                "code",
                "target_digest",
            }
            or row["expected"] != expected
            or any(
                type(row[key]) is not int or row[key] < 0
                for key in ("attempts", "native_count", "policy_limit")
            )
            or row["attempts"] < baseline["attempts"] + row["native_count"]
            or type(row["blocked"]) is not bool
            or not isinstance(row["target_digest"], str)
            or re.fullmatch(r"[a-f0-9]{64}", row["target_digest"]) is None
        ):
            raise ValueError("ASC_INSTALL_RECOVERY_HANDOFF_BUDGET_UNCONFIRMED")
        limit = confirmed_policy(row, baseline)
        budgets[role] = {
            "policies": [
                {"Name": "on-failure" if limit else "no", "MaximumRetryCount": limit}
            ],
            "native_count": row["native_count"],
            "allow_restarted": row["attempts"] > baseline["attempts"],
        }
    return budgets


def run(
    value: dict[str, Any], docker: Docker, daemon_id: str, root: Path
) -> dict[str, Any]:
    if value.get("action") == "compute-connect":
        from . import installation_compute_connect_operator

        return installation_compute_connect_operator.run(value, docker, daemon_id, root)
    if value.get("action") == "identity-import":
        from . import installation_identity_operator

        return installation_identity_operator.run(
            {**value, "action": "import-bootstrap"}, docker, daemon_id, root
        )
    if value.get("action") == "initial-sso-prepare":
        from . import installation_sso_operator

        return installation_sso_operator.run(value, docker, daemon_id, root)
    if value.get("action") == "compute-prepare":
        from . import installation_compute_operator

        return installation_compute_operator.run(value, docker, daemon_id, root)
    if value.get("action") == "deployment-egress-prepare":
        from . import installation_egress_binding

        return installation_egress_binding.from_deployment(
            value, docker, daemon_id, root
        )
    if value.get("action") == "egress-binding-prepare":
        from . import installation_egress_binding

        return installation_egress_binding.run(value, docker, daemon_id, root)
    if value.get("action") == "publication-prepare":
        from . import installation_publication

        return installation_publication.run(value, docker, daemon_id, root)
    if value.get("action") == "retire-predecessors":
        from . import installation_retirement

        return installation_retirement.run(value, docker, daemon_id, root)
    if value.get("action") in {
        "deployment-prepare",
        "deployment-quiesce",
        "deployment-bootstrap-configuration",
        "deployment-bootstrap-prepare",
        "deployment-bootstrap-writers",
    }:
        from . import installation_deployment

        return installation_deployment.run(value, docker, daemon_id, root)
    action, document = request(value)
    source_request = object_value(
        object_value(document.get("snapshot")).get("handover")
    )
    with operation(docker, daemon_id, root):
        _, source, _ = handover.validate(source_request, docker, daemon_id)
        context = root / "runtime-activation" / activation.digest(document)
        path = context / "recovery-request.json"
        exists = path.exists() or path.is_symlink()
        if action == "confirm" and not exists:
            raise ValueError("ASC_INSTALL_RECOVERY_HANDOFF_NOT_PREPARED")
        if exists:
            report = activation.public(context / "result.json")
        else:
            report = activation.run(document, docker, daemon_id, root)
        compiled: dict[str, Any] = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": docker.installation_id,
            "activation_sha256": activation.digest(report),
            "request": replacement(source, report, docker),
        }
        if exists and activation.public(path) != compiled:
            raise ValueError("ASC_INSTALL_RECOVERY_HANDOFF_SELECTION_CHANGED")
        budgets = (
            confirmed_budgets(
                object_value(value["receipt"]), source, report, context, docker
            )
            if action == "confirm"
            else pending_budgets(source)
        )
        checked = activation.run(document, docker, daemon_id, root, budgets=budgets)
        if checked != report:
            raise ValueError("ASC_INSTALL_RECOVERY_HANDOFF_RELEASE_CHANGED")
        handover.preserve(path, compiled)
        if action == "prepare":
            return {
                **compiled,
                "code": "ASC_INSTALL_RECOVERY_HANDOFF_PREPARED",
                "recovery_transferred": False,
                "installation_ready": False,
                "queue_resumed": False,
            }
        result: dict[str, Any] = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": docker.installation_id,
            "code": "ASC_INSTALL_RECOVERY_HANDOFF_VERIFIED",
            "activation_sha256": activation.digest(report),
            "request_sha256": activation.digest(compiled["request"]),
            "receipt_sha256": activation.digest(object_value(value["receipt"])),
            "recovery_transferred": True,
            "predecessors_retained": all(
                docker.inspect("container", released["previous_id"]) is not None
                for released in report["roles"].values()
            ),
            "installation_ready": False,
            "queue_resumed": False,
        }
        directory = context / "recovery-confirmations"
        directory.mkdir(mode=0o700, exist_ok=True)
        handover.preserve(directory / (activation.digest(result) + ".json"), result)
        return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--installation-id", required=True)
    parser.add_argument("--daemon-id", required=True)
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.readline(524289)
        if len(raw) > 524288:
            raise ValueError("ASC_INSTALL_RECOVERY_HANDOFF_REQUEST_INVALID")
        docker = Docker(args.project, args.installation_id, args.daemon_id)
        answer = run(
            object_value(json.loads(raw)),
            docker,
            args.daemon_id,
            Path("/var/lib/aelev-installation"),
        )
        sys.stdout.buffer.write(encode(answer) + b"\n")
    except (OSError, ValueError, KeyError, TypeError) as error:
        logging.getLogger(__name__).error("%s", json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
