"""Trusted disposable fixture process: no model, Docker access or external URLs."""

from __future__ import annotations

import base64
import json
import os
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from advance_screening.compute_runtime import ComputeServer
from advance_screening.installation_files import atomic
from advance_screening.json_codec import encode


def seed(value: dict[str, Any]) -> None:
    root = Path("/fixture")
    # The fresh public tmpfs starts at UID 10001/mode 0700. Only this trusted
    # initializer has CHOWN/FOWNER, on the exact newly created test volume.
    os.chown(root, os.getuid(), os.getgid())
    os.chmod(root, 0o700)
    if any(root.iterdir()):
        raise ValueError("FIXTURE_NONEMPTY_VOLUME_REFUSED")
    uid = value["uid"]
    if uid not in {999, 10001}:
        raise ValueError("FIXTURE_UID_INVALID")
    for name, member in value["files"].items():
        path = Path(name)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("FIXTURE_PATH_INVALID")
        destination = root / path
        atomic(
            destination, base64.b64decode(member["raw"], validate=True), member["mode"]
        )
    for path in sorted(root.rglob("*"), reverse=True):
        os.chown(path, uid, uid)
        if path.is_dir():
            os.chmod(path, 0o700)
    os.chown(root, uid, uid)
    os.chmod(root, 0o700)
    sys.stdout.write(encode({"fixture_seeded": True}).decode() + "\n")


def serve(value: dict[str, Any]) -> None:
    root = Path("/fixture")
    server = ComputeServer(
        ("0.0.0.0", 18190),
        root=root / "runtime",
        installation_id=value["installation_id"],
        backend_port=1,
        credentials=root / "server-svid",
        spire_environment="test",
        trust_domain=value["trust_domain"],
    )
    run = str(uuid.uuid4())

    def refresh() -> None:
        while True:
            now = datetime.now(UTC).isoformat()
            for path in (
                root / "server-svid/current.json",
                Path("/client-svid/current.json"),
            ):
                current = json.loads(path.read_bytes())
                atomic(path, encode({**current, "updated_at": now}))
            atomic(
                root / "runtime/status.json",
                encode(
                    {
                        "owner": "advance-screening",
                        "installation_id": value["installation_id"],
                        "model_digest": value["model_digest"],
                        "engine_digest": "fixture-engine",
                        "state": "BLOCKED_MEMORY",
                        "reason": "HOST_MEMORY_BUDGET_UNAVAILABLE",
                        "run_id": run,
                        "supervisor_pid": os.getpid(),
                        "updated_at": now,
                    }
                ),
            )
            time.sleep(1)

    thread = threading.Thread(target=refresh, daemon=True)
    thread.start()
    server.serve_forever()


def bootstrap_connect(value: dict[str, Any]) -> dict[str, Any]:
    """Compose the real HTTPS completion loop and connector, not a real issuer."""
    from advance_screening.installation_bootstrap_channel import Exchange
    from advance_screening.installation_bootstrap_https import Server, fetch
    from advance_screening.installation_bootstrap_https import serve as complete
    from advance_screening.installation_compute_connect_operator import run
    from advance_screening.installation_docker import Docker
    from advance_screening.installation_plan import Plan

    document = value["document"]
    plan = Plan.model_validate(document["plan"])
    docker = Docker(plan.control.project, plan.installation_id, value["daemon_id"])
    root = Path("/tmp/asc-bootstrap-proof")
    if root.exists():
        raise ValueError("FIXTURE_BOOTSTRAP_ROOT_EXISTS")
    for name in ("ca.crt", "server.crt", "server.key"):
        atomic(root / name, base64.b64decode(value["tls"][name], validate=True))
    exchange = Exchange(root / "channel", plan.installation_id, value["request"])
    exchange.initialize("https://localhost:18443", (root / "ca.crt").read_text())
    delivered = threading.Event()
    calls: list[bool] = []

    def provider(initial: bool) -> dict[str, Any]:
        calls.append(initial)
        return value["package"]

    with Server(
        ("127.0.0.1", 0),
        exchange,
        provider,
        root / "server.crt",
        root / "server.key",
    ) as server:
        invitation = {
            **exchange.invitation(),
            "url": f"https://localhost:{server.server_port}",
        }

        def receive() -> None:
            try:
                first = fetch(invitation, plan.installation_id, value["request"])
                if fetch(invitation, plan.installation_id, value["request"]) != first:
                    raise ValueError("FIXTURE_BOOTSTRAP_REPEAT_CHANGED")
            except Exception:
                exchange.revoke()
                raise
            finally:
                delivered.set()

        with ThreadPoolExecutor(max_workers=1) as pool:
            delivery = pool.submit(receive)

            def connect() -> dict[str, Any]:
                try:
                    if not delivered.wait(30):
                        raise ValueError("FIXTURE_BOOTSTRAP_DELIVERY_STALLED")
                    delivery.result()
                    return run(
                        {**document, "operation_id": invitation["claim_id"]},
                        docker,
                        value["daemon_id"],
                        Path("/var/lib/aelev-installation"),
                    )
                finally:
                    # Close this disposable listener after observing the exact
                    # connector result; never alter the working provider grant.
                    exchange.revoke()

            result = complete(server, connect)
            delivery.result()
    if calls != [True, False]:
        raise ValueError("FIXTURE_BOOTSTRAP_PROVIDER_CALLS_INVALID")
    return result


def main() -> None:
    if sys.argv[1:] == ["seed"]:
        seed(json.loads(sys.stdin.buffer.read(2 * 1024 * 1024)))
    elif sys.argv[1:] == ["serve"]:
        serve(json.loads(Path("/fixture/configuration.json").read_bytes()))
    elif sys.argv[1:] == ["bootstrap-connect"]:
        result = bootstrap_connect(json.loads(sys.stdin.buffer.read(512 * 1024)))
        sys.stdout.write(encode(result).decode() + "\n")
    else:
        raise ValueError("FIXTURE_ACTION_INVALID")


if __name__ == "__main__":
    main()
