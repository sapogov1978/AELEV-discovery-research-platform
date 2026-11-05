"""Container entry point for two independent persistent installation identities."""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from typing import Any

from .compute_transport import origin
from .events import encode, object_value
from .installation_client import join, reserve_root
from .installation_enrollment import Enrollment
from .installation_pki import atomic, leaf
from .installation_server import EnrollmentServer

SERVICE = Path(__file__).resolve().parents[2]


def control(plan: dict[str, Any], operator_root: Path, client_root: Path) -> None:
    """Only public trust and a control leaf leave the operator's own volume."""
    if plan.get("owner") != "advance-screening" or plan.get("schema_version") != 1:
        raise ValueError("ASC_INSTALL_PLAN_OWNER_INVALID")
    if plan.get("environment") not in {"local", "test"}:
        raise ValueError("ASC_INSTALL_PRODUCTION_PKI_REQUIRED")
    for name in ("enrollment_url", "compute_url"):
        origin({**plan, "url": plan[name]})
    if operator_root.resolve() == client_root.resolve() or (
        operator_root.resolve() in client_root.resolve().parents
        or client_root.resolve() in operator_root.resolve().parents
    ):
        raise ValueError("ASC_INSTALL_OPERATOR_VOLUME_MUST_BE_SEPARATE")
    if (
        operator_root.exists()
        and client_root.exists()
        and operator_root.samefile(client_root)
    ):
        raise ValueError("ASC_INSTALL_OPERATOR_VOLUME_MUST_BE_SEPARATE")
    root = reserve_root(operator_root, "control-operator", plan["installation_id"])
    client = reserve_root(client_root, "control-client", plan["installation_id"])
    enrollment = Enrollment(root)
    enrollment.initialize(
        plan["installation_id"], plan["enrollment_url"], plan["compute_url"]
    )
    leaf(
        client / "qwen",
        root / "issuer",
        name="client",
        uri="spiffe://drp.local/advance-screening/control/" + plan["installation_id"],
    )
    atomic(client / "qwen/ca.crt", (root / "issuer/ca.crt").read_bytes(), 0o644)
    source = object_value(json.loads((SERVICE / "model-lock.json").read_bytes()))
    descriptor = {
        "owner": "advance-screening",
        "transport": "https-mtls",
        "installation_id": plan["installation_id"],
        "model_digest": source["models"][0]["sha256"],
        "url": plan["compute_url"],
    }
    path = client / "qwen/connection.json"
    if path.exists() and json.loads(path.read_bytes()) != descriptor:
        raise ValueError("ASC_INSTALL_EXISTING_CLIENT_PRESERVED")
    atomic(path, encode(descriptor), 0o644)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    initialize = commands.add_parser("control")
    initialize.add_argument("--plan", required=True, type=Path)
    initialize.add_argument("--operator-root", type=Path, required=True)
    initialize.add_argument("--client-root", type=Path, required=True)
    initialize.add_argument("--listen", default="0.0.0.0")
    initialize.add_argument("--port", type=int, default=18191)
    compute = commands.add_parser("compute")
    compute.add_argument("--invitation", required=True, type=Path)
    compute.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "control":
            if args.plan.is_symlink() or args.plan.stat().st_size > 32768:
                raise ValueError("ASC_INSTALL_PLAN_INVALID")
            plan = object_value(json.loads(args.plan.read_bytes()))
            control(plan, args.operator_root, args.client_root)
            with EnrollmentServer(
                (args.listen, args.port), args.operator_root
            ) as server:
                server.serve_forever(poll_interval=0.5)
        else:
            join(args.invitation, args.root)
            logging.getLogger(__name__).info("compute_installation_enrolled")
    except (OSError, ValueError, KeyError, TypeError):
        logging.getLogger(__name__).error("installation_pairing_failed")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
