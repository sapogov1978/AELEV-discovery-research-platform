"""Install the same owner's local Metal binding into its compute volume."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .compute_bootstrap import SERVICE, configure_native, validate_native_plan
from .events import object_value
from .installation_client import reserve_root
from .installation_material import existing
from .native_compute_state import KEY
from .native_weights import NativeWeights
from .training_protocol import encoded, read, write


def configure(plan_path: Path, root: Path) -> None:
    plan = read(plan_path, limit=65536)
    configure_value(plan, root)


def configure_value(plan: dict[str, Any], root: Path) -> None:
    """The operator may deliver the same public plan over bounded stdin."""
    root = reserve_root(root, "compute", plan["installation_id"])
    validate_native_plan(
        plan, read(root / "installation.json"), read(SERVICE / "model-lock.json")
    )
    write(root / "native-plan.json", plan, immutable=True)
    _, _, state = configure_native(root)
    # The native installer copies this private file through its own operator
    # channel. It is never logged, printed or mounted into control workers.
    write(
        root / "native-invitation.json",
        {
            **plan,
            "bridge_port": 18192,
            "token": (state.directory / "bridge.key").read_text(),
        },
        immutable=True,
    )


def invitation(root: Path, expected: dict[str, Any]) -> dict[str, Any]:
    """Private operator transport only; never put this result in public receipts."""
    root = reserve_root(root, "compute", expected["installation_id"], read_only=True)
    plan = object_value(json.loads(existing(root / "native-plan.json", 0o640)))
    if plan != expected:
        raise ValueError("ASC_NATIVE_INSTALLATION_PLAN_INVALID")
    lock = object_value(json.loads((SERVICE / "model-lock.json").read_bytes()))
    validate_native_plan(plan, read(root / "installation.json"), lock)
    directory = root / "runtime/native"
    owner = object_value(json.loads(existing(directory / "owner.json", 0o640)))
    if owner != {k: v for k, v in plan.items() if k != "training_profile"}:
        raise ValueError("ASC_NATIVE_EXISTING_SCOPE_CHANGED")
    token = existing(directory / "bridge.key", 0o600).decode()
    value = object_value(json.loads(existing(root / "native-invitation.json", 0o640)))
    if not KEY.fullmatch(token) or value != {
        **plan,
        "bridge_port": 18192,
        "token": token,
    }:
        raise ValueError("ASC_NATIVE_EXISTING_SCOPE_CHANGED")
    # Export is allowed only after durable canonical weights were prepared.
    NativeWeights(
        root / "weights", directory / "base-model.json", lock["models"][0]
    ).info()
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path)
    transport = parser.add_mutually_exclusive_group()
    transport.add_argument("--stdin", action="store_true")
    transport.add_argument("--export", action="store_true")
    parser.add_argument("--root", type=Path, default=Path("/var/lib/aelev-compute"))
    args = parser.parse_args()
    try:
        if args.stdin or args.export:
            if args.plan is not None:
                raise ValueError("ASC_NATIVE_INSTALLATION_PLAN_INVALID")
            raw = sys.stdin.buffer.read(65537)
            if len(raw) > 65536:
                raise ValueError("ASC_NATIVE_INSTALLATION_PLAN_INVALID")
            plan = object_value(json.loads(raw))
            if args.export:
                # The native caller captures this private pipe and persists it
                # with owner-only permissions. It must never log these bytes.
                sys.stdout.buffer.write(encoded(invitation(args.root, plan)))
            else:
                configure_value(plan, args.root)
        elif args.plan is not None:
            configure(args.plan, args.root)
        else:
            raise ValueError("ASC_NATIVE_INSTALLATION_PLAN_INVALID")
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit("ASC_NATIVE_INSTALLATION_UNCONFIRMED") from None


if __name__ == "__main__":
    main()
