"""Configure an approved same-owner SPIRE installation, without issuing a CA."""

from __future__ import annotations

import argparse
import ipaddress
import json
import logging
import os
import re
import stat
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .compute_transport import origin
from .events import encode
from .installation_client import reserve_root
from .installation_journal import reason
from .installation_material import existing
from .installation_pki import atomic
from .workload_identity import identity

if TYPE_CHECKING:
    from .installation_plan import Plan


def parameters(plan: Plan) -> dict[str, Any]:
    """Derive the existing workload plan from the one semantic installation plan."""
    value = {
        "owner": "advance-screening",
        "schema_version": 1,
        "identity_source": "spire-file-v1",
        "environment": plan.environment,
        "installation_id": plan.installation_id,
        "trust_domain": plan.spire.trust_domain,
        "compute_url": plan.compute.url,
        "operator_actor": plan.actor,
        "server_address": plan.spire.address.host,
        "server_port": plan.spire.address.port,
        "svid_ttl_seconds": plan.spire.ttl_seconds,
    }
    if plan.compute.node_id is not None:
        value["compute_node_id"] = plan.compute.node_id
    return value


def control_descriptor(plan: dict[str, Any]) -> dict[str, Any]:
    """One public client shape for publication and deployment verification."""
    source = json.loads(
        (Path(__file__).resolve().parents[2] / "model-lock.json").read_bytes()
    )
    return {
        "owner": "advance-screening",
        "transport": "https-mtls",
        "installation_id": plan["installation_id"],
        "identity_source": "spire-file-v1",
        "environment": plan["environment"],
        "trust_domain": plan["trust_domain"],
        "model_digest": source["models"][0]["sha256"],
        "url": plan["compute_url"],
    }


def configure(
    plan: dict[str, Any], root: Path, role: str, *, verify_only: bool = False
) -> None:
    if (
        plan.get("owner") != "advance-screening"
        or plan.get("schema_version") != 1
        or plan.get("identity_source") != "spire-file-v1"
        or plan.get("environment") not in {"local", "test", "production"}
        or role not in {"control", "compute"}
    ):
        raise ValueError("ASC_INSTALL_SPIRE_PLAN_INVALID")
    installation = plan["installation_id"]
    trust = plan["trust_domain"]
    for item in ("control", "compute"):
        identity(trust, item, installation)
    host, _ = origin({**plan, "url": plan["compute_url"]})
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("ASC_INSTALL_SPIRE_DNS_NAME_REQUIRED")
    root = reserve_root(
        root,
        "compute" if role == "compute" else "control-client",
        installation,
        read_only=verify_only,
    )
    if role == "compute":
        path = root / "installation.json"
        value = {
            key: plan[key]
            for key in (
                "owner",
                "identity_source",
                "environment",
                "trust_domain",
                "installation_id",
                "compute_url",
            )
        }
    else:
        path = root / "qwen/connection.json"
        value = control_descriptor(plan)
    present = path.exists() or path.is_symlink()
    if present:
        if json.loads(existing(path, 0o644)) != value:
            raise ValueError("ASC_INSTALL_EXISTING_IDENTITY_PRESERVED")
    elif verify_only:
        raise ValueError("ASC_INSTALL_SPIRE_CLIENT_CONFIGURATION_NOT_READY")
    if role == "control":
        placeholder = root / "qwen/svid"
        if any(p.is_symlink() for p in (placeholder, *placeholder.parents)):
            raise ValueError("ASC_INSTALL_SPIRE_CLIENT_PLACEHOLDER_INVALID")
        if not placeholder.parent.exists():
            if verify_only:
                raise ValueError("ASC_INSTALL_SPIRE_CLIENT_CONFIGURATION_NOT_READY")
            placeholder.parent.mkdir(mode=0o700)
        if not placeholder.exists():
            if verify_only:
                raise ValueError("ASC_INSTALL_SPIRE_CLIENT_CONFIGURATION_NOT_READY")
            placeholder.mkdir(parents=True, mode=0o700)
        for directory in (placeholder.parent, placeholder):
            info = directory.stat()
            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_gid != os.getgid()
                or stat.S_IMODE(info.st_mode) != 0o700
                or (directory == placeholder and any(directory.iterdir()))
            ):
                raise ValueError("ASC_INSTALL_SPIRE_CLIENT_PLACEHOLDER_INVALID")
    if verify_only or present:
        return
    atomic(path, encode(value), 0o644)


def prepare(plan: dict[str, Any], root: Path) -> None:
    """Compile only this owner's exact resources for the public SPIRE operator."""
    installation = plan["installation_id"]
    environment = plan["environment"]
    ttl = plan.get("svid_ttl_seconds", 300)
    if (
        plan.get("owner") != "advance-screening"
        or plan.get("schema_version") != 1
        or plan.get("identity_source") != "spire-file-v1"
        or environment not in {"local", "test", "production"}
        or type(ttl) is not int
        or not (20 if environment == "test" else 300) <= ttl <= 3600
        or re.fullmatch(r"[A-Za-z0-9_.:@-]{1,128}", plan["operator_actor"]) is None
        or re.fullmatch(r"[A-Za-z0-9.:-]{1,253}", plan["server_address"]) is None
        or type(plan.get("server_port", 8081)) is not int
        or not 1 <= plan.get("server_port", 8081) <= 65535
    ):
        raise ValueError("ASC_INSTALL_SPIRE_PLAN_INVALID")
    host, _ = origin({**plan, "url": plan["compute_url"]})
    identity(plan["trust_domain"], "control", installation)
    if any(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) is None
        for part in host.split(".")
    ):
        raise ValueError("ASC_INSTALL_SPIRE_DNS_NAME_REQUIRED")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("ASC_INSTALL_SPIRE_DNS_NAME_REQUIRED")
    root = reserve_root(root, "control-operator", installation)
    values: dict[Path, dict[str, Any]] = {root / "approved-spire-plan.json": plan}
    for role in ("control", "compute"):
        uri = identity(plan["trust_domain"], role, installation)
        resource = environment + ":" + uri
        node = plan.get("compute_node_id") if role == "compute" else None
        if node is not None:
            if (
                not isinstance(node, str)
                or str(uuid.UUID(node)) != node
                or not uuid.UUID(node).int
            ):
                raise ValueError("ASC_INSTALL_COMPUTE_NODE_INVALID")
            resource += ":" + node
        values[root / role / "request.json"] = {
            "owner": "infrastructure-spire",
            "schema_version": 1,
            "resource_owner": "advance-screening",
            "environment": environment,
            "trust_domain": plan["trust_domain"],
            "spiffe_id": uri,
            "operation_id": str(uuid.uuid5(uuid.NAMESPACE_URL, resource + ":entry")),
            "node_id": node or str(uuid.uuid5(uuid.NAMESPACE_URL, resource + ":node")),
            "svid_ttl_seconds": ttl,
            "actor": plan["operator_actor"],
            "server_address": plan["server_address"],
            "server_port": plan.get("server_port", 8081),
            "dns_names": [host] if role == "compute" else [],
        }
    for path, value in values.items():
        if path.exists() and (
            path.is_symlink() or json.loads(path.read_bytes()) != value
        ):
            raise ValueError("ASC_INSTALL_EXISTING_IDENTITY_PRESERVED")
    for path, value in values.items():
        atomic(path, encode(value))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument(
        "--role", choices=("control", "compute", "requests"), required=True
    )
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        if args.plan.is_symlink() or args.plan.stat().st_size > 32768:
            raise ValueError("ASC_INSTALL_SPIRE_PLAN_INVALID")
        plan = json.loads(args.plan.read_bytes())
        if args.role == "requests":
            if args.check:
                raise ValueError("ASC_INSTALL_SPIRE_PLAN_INVALID")
            prepare(plan, args.root)
        else:
            configure(plan, args.root, args.role, verify_only=args.check)
    except (OSError, ValueError, KeyError, TypeError) as error:
        logging.getLogger(__name__).error(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
