"""Quiesce exact suspended predecessors and archive their full technical journals."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from .events import object_value
from .installation_docker import Docker
from .installation_files import atomic
from .installation_inventory import container
from .installation_journal import Journal, load, reason
from .installation_material import existing
from .installation_operator import operation
from .installation_scope import ROLES
from .installation_state import capture as capture_volumes
from .installation_state_backup import backup
from .json_codec import encode

ORDER = (
    "ui",
    "api",
    "consumer",
    "worker",
    "trainer",
    "durable-delivery",
    "outbox",
    "status-publisher",
    "telemetry-sender",
)
DISABLED = {"Name": "no", "MaximumRetryCount": 0}
TRAINING_WRITERS = ("api", "trainer")


def preserve(path: Path, value: dict[str, Any]) -> None:
    if path.exists() or path.is_symlink():
        if existing(path, 0o600) != encode(value):
            raise ValueError("ASC_INSTALL_HANDOVER_RECEIPT_CHANGED")
    else:
        atomic(path, encode(value))


def validate(
    document: dict[str, Any], docker: Docker, daemon_id: str
) -> tuple[dict[str, Any], dict[str, Any], str]:
    """The public recovery receipt is evidence, not an alternate budget owner."""
    if (
        set(document)
        != {"owner", "schema_version", "inventory", "recovery", "image_id"}
        or document["owner"] != "advance-screening"
        or type(document["schema_version"]) is not int
        or document["schema_version"] != 1
        or not isinstance(document["inventory"], dict)
        or not isinstance(document["recovery"], dict)
        or not isinstance(document["image_id"], str)
        or re.fullmatch(r"sha256:[a-f0-9]{64}", document["image_id"]) is None
    ):
        raise ValueError("ASC_INSTALL_HANDOVER_REQUEST_INVALID")
    inventory = cast(dict[str, Any], document["inventory"])
    recovery = cast(dict[str, Any], document["recovery"])
    raw_rows: Any = inventory.get("containers", [])
    if not isinstance(raw_rows, list):
        raise ValueError("ASC_INSTALL_HANDOVER_SCOPE_INVALID")
    rows = [object_value(row) for row in cast(list[Any], raw_rows)]
    targets = object_value(recovery.get("targets"))
    if (
        inventory.get("owner") != "advance-screening"
        or type(inventory.get("schema_version")) is not int
        or inventory["schema_version"] != 1
        or inventory.get("installation_id") != docker.installation_id
        or inventory.get("source_project") != docker.project
        or len(rows) != len(ROLES)
        or {row.get("role") for row in rows} != ROLES
        or len({row.get("container_id") for row in rows}) != len(ROLES)
        or len({row.get("name") for row in rows}) != len(ROLES)
        or set(recovery) != {"schema_version", "daemon_id", "targets"}
        or type(recovery["schema_version"]) is not int
        or recovery["schema_version"] != 1
        or recovery["daemon_id"] != daemon_id
        or set(targets) != {row["name"].removeprefix("/") for row in rows}
    ):
        raise ValueError("ASC_INSTALL_HANDOVER_SCOPE_INVALID")
    for row in rows:
        value = object_value(targets[row["name"].removeprefix("/")])
        expected = object_value(value.get("expected"))
        if (
            set(value) - {"automatic_recovery"}
            != {
                "expected",
                "attempts",
                "native_count",
                "policy_limit",
                "blocked",
                "code",
                "target_digest",
            }
            or value["blocked"] is not True
            or value["code"] != "OPERATOR_SUSPENDED"
            or type(value.get("automatic_recovery", False)) is not bool
            or set(expected) != {"id", "image", "project", "service", "config_hash"}
            or any(
                type(value.get(key)) is not int or value[key] < 0
                for key in ("attempts", "native_count", "policy_limit")
            )
            or value["native_count"] != row["restart_count"]
            or any(
                not isinstance(value.get(key), str)
                or re.fullmatch(r"[a-f0-9]{64}", value[key]) is None
                for key in ("target_digest",)
            )
            or expected["id"] != row["container_id"]
            or expected["image"] != row["image_id"]
            or expected["project"] != docker.project
            or expected["service"] != "advance-screening-" + row["role"]
            or not isinstance(expected["config_hash"], str)
            or re.fullmatch(r"[a-f0-9]{64}", expected["config_hash"]) is None
        ):
            raise ValueError("ASC_INSTALL_HANDOVER_RECOVERY_NOT_SUSPENDED")
    image = docker.inspect("image", document["image_id"])
    if (
        image is None
        or image.get("Id") != document["image_id"]
        or image.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.asc.state-archive-helper")
        != "1"
    ):
        raise ValueError("ASC_INSTALL_HELPER_PROTOCOL_MISMATCH")
    return inventory, recovery, document["image_id"]


class Predecessor:
    """One journal owns one stop intent; unknown outcomes cannot issue it twice."""

    def __init__(
        self,
        docker: Docker,
        row: dict[str, Any],
        proof: dict[str, Any],
        journal: Journal,
    ) -> None:
        self.docker, self.row, self.proof, self.journal = docker, row, proof, journal
        self.target = {key: row[key] for key in ("role", "container_id", "image_id")}
        self.expected = {**row, "restart_policy": DISABLED}

    def policy(self) -> bool:
        raw = self.docker.inspect("container", self.row["container_id"])
        if raw is None:
            raise ValueError("ASC_INSTALL_HANDOVER_PREDECESSOR_MISSING")
        running = raw["State"].get("Running")
        if type(running) is not bool:
            raise ValueError("ASC_INSTALL_HANDOVER_PREDECESSOR_CHANGED")
        current = container(raw, self.target, self.docker.project, stopped=not running)
        if (
            current not in (self.row, self.expected)
            or raw["Config"]["Labels"].get("com.docker.compose.config-hash")
            != self.proof["expected"]["config_hash"]
        ):
            raise ValueError("ASC_INSTALL_HANDOVER_PREDECESSOR_CHANGED")
        if not running and not any(
            record["phase"] == "runtime" and record["result"] == "INTENT"
            for record in self.journal.records
        ):
            raise ValueError("ASC_INSTALL_HANDOVER_UNOWNED_STOP_PRESERVED")
        return current["restart_policy"] == DISABLED

    def disable(self, _: str) -> None:
        self.docker.disable_predecessor(self.row)

    def disable_native(self) -> None:
        with self.journal.exclusive():
            if any(
                r["phase"] == "runtime" and r["result"] == "COMPLETE"
                for r in self.journal.records
            ):
                if not self.policy():
                    raise ValueError("ASC_INSTALL_HANDOVER_PREDECESSOR_CHANGED")
                return
            attempts = sum(
                r["phase"] == "configuration" and r["result"] == "INTENT"
                for r in self.journal.records
            )
            if attempts >= 3 and not self.policy():
                raise ValueError("ASC_INSTALL_HANDOVER_POLICY_ATTEMPTS_EXHAUSTED")
            self.journal.perform(
                "configuration",
                apply=self.disable,
                verify=self.policy,
                repeat_safe=True,
            )

    def inspect(self) -> tuple[dict[str, Any], bool]:
        raw = self.docker.inspect("container", self.row["container_id"])
        if raw is None:
            raise ValueError("ASC_INSTALL_HANDOVER_PREDECESSOR_MISSING")
        running = raw["State"].get("Running")
        if type(running) is not bool:
            raise ValueError("ASC_INSTALL_HANDOVER_PREDECESSOR_CHANGED")
        current = container(raw, self.target, self.docker.project, stopped=not running)
        if (
            current != self.expected
            or raw["Config"]["Labels"].get("com.docker.compose.config-hash")
            != self.proof["expected"]["config_hash"]
        ):
            raise ValueError("ASC_INSTALL_HANDOVER_PREDECESSOR_CHANGED")
        return raw, running

    def verify(self) -> bool:
        raw, running = self.inspect()
        if running:
            return False
        if not any(
            record["phase"] == "runtime" and record["result"] == "INTENT"
            for record in self.journal.records
        ):
            raise ValueError("ASC_INSTALL_HANDOVER_UNOWNED_STOP_PRESERVED")
        finished = raw["State"].get("FinishedAt")
        try:
            stop = datetime.fromisoformat(finished)
            start = datetime.fromisoformat(self.row["started_at"])
            valid = (
                stop.tzinfo is not None and start.tzinfo is not None and stop > start
            )
        except (TypeError, ValueError):
            valid = False
        if not valid:
            raise ValueError("ASC_INSTALL_HANDOVER_STOP_UNCONFIRMED")
        preserve(
            self.journal.root / "stopped.json",
            {**self.expected, "finished_at": finished},
        )
        return True

    def stop(self, _: str) -> None:
        self.docker.stop_predecessor(self.expected)


def bound_predecessor(
    docker: Docker,
    row: dict[str, Any],
    proof: dict[str, Any],
    volumes: dict[str, Any],
    context: Path,
    identity: str,
    daemon_id: str,
    *,
    read_only: bool = False,
) -> Predecessor:
    journal = Journal(
        context / row["role"],
        installation_id=docker.installation_id,
        role="control",
        project=docker.project,
        daemon_id=daemon_id,
        read_only=read_only,
        public_plan={
            "owner": "advance-screening",
            "schema_version": 1,
            "operation": "quiesce-existing",
            "request_digest": identity,
            "predecessor": row,
            "recovery": proof,
            "state_volumes": volumes,
        },
    )
    return Predecessor(docker, row, proof, journal)


def completed(
    document: dict[str, Any], docker: Docker, daemon_id: str, root: Path
) -> dict[str, Any]:
    """Read-only gate under the owner lease; never stop a missing predecessor."""
    inventory, recovery, _ = validate(document, docker, daemon_id)
    if docker.json("info", "--format", "{{json .}}").get("ID") != daemon_id:
        raise ValueError("ASC_INSTALL_HANDOVER_DAEMON_CHANGED")
    identity = hashlib.sha256(encode(document)).hexdigest()
    context = root / "existing-handover" / identity
    path = context / "result.json"
    if not path.exists() or path.is_symlink():
        raise ValueError("ASC_INSTALL_HANDOVER_NOT_COMPLETE")
    result = object_value(json.loads(existing(path, 0o600)))
    if (
        set(result)
        != {
            "owner",
            "schema_version",
            "installation_id",
            "code",
            "request_sha256",
            "stopped",
            "state_archives",
            "runtime_switched",
            "queue_resumed",
        }
        or result["owner"] != "advance-screening"
        or type(result["schema_version"]) is not int
        or result["schema_version"] != 1
        or result["installation_id"] != docker.installation_id
        or result["request_sha256"] != identity
        or result["code"] != "ASC_INSTALL_HANDOVER_QUIESCED_NOT_DEPLOYED"
        or result["runtime_switched"] is not False
        or result["queue_resumed"] is not False
        or set(object_value(result["stopped"])) != ROLES
    ):
        raise ValueError("ASC_INSTALL_HANDOVER_RECEIPT_CHANGED")
    volumes = capture_volumes(docker, inventory)
    for row in inventory["containers"]:
        predecessor = bound_predecessor(
            docker,
            row,
            recovery["targets"][row["name"].removeprefix("/")],
            volumes,
            context,
            identity,
            daemon_id,
            read_only=True,
        )
        journal = predecessor.journal
        if load(journal.root / "deployment-binding.json") != journal.binding:
            raise ValueError("ASC_INSTALL_HANDOVER_RECEIPT_CHANGED")
        journal.records = journal.replay()
        if (
            not journal.records
            or journal.records[-1]["phase"] != "runtime"
            or journal.records[-1]["result"] != "COMPLETE"
        ):
            raise ValueError("ASC_INSTALL_HANDOVER_NOT_COMPLETE")
        if (
            hashlib.sha256(existing(journal.root / "stopped.json", 0o600)).hexdigest()
            != result["stopped"][row["role"]]
        ):
            raise ValueError("ASC_INSTALL_HANDOVER_RECEIPT_CHANGED")
        if not predecessor.verify():
            raise ValueError("ASC_INSTALL_HANDOVER_PREDECESSOR_RESTARTED")
    return result


def training_writers_completed(
    document: dict[str, Any], docker: Docker, daemon_id: str, root: Path
) -> dict[str, Any]:
    """Prove only the exact old request writers stopped, not full quiescence."""
    inventory, recovery, _ = validate(document, docker, daemon_id)
    if docker.json("info", "--format", "{{json .}}").get("ID") != daemon_id:
        raise ValueError("ASC_INSTALL_HANDOVER_DAEMON_CHANGED")
    identity = hashlib.sha256(encode(document)).hexdigest()
    context = root / "existing-handover" / identity
    result = object_value(
        json.loads(existing(context / "training-writers.json", 0o600))
    )
    if (
        set(result)
        != {
            "owner",
            "schema_version",
            "installation_id",
            "code",
            "request_sha256",
            "stopped",
            "runtime_switched",
            "queue_resumed",
        }
        or result["owner"] != "advance-screening"
        or type(result["schema_version"]) is not int
        or result["schema_version"] != 1
        or result["installation_id"] != docker.installation_id
        or result["request_sha256"] != identity
        or result["code"] != "ASC_INSTALL_TRAINING_WRITERS_STOPPED_NOT_DEPLOYED"
        or result["runtime_switched"] is not False
        or result["queue_resumed"] is not False
        or set(object_value(result["stopped"])) != set(TRAINING_WRITERS)
    ):
        raise ValueError("ASC_INSTALL_HANDOVER_RECEIPT_CHANGED")
    volumes = capture_volumes(docker, inventory)
    for row in inventory["containers"]:
        predecessor = bound_predecessor(
            docker,
            row,
            recovery["targets"][row["name"].removeprefix("/")],
            volumes,
            context,
            identity,
            daemon_id,
            read_only=True,
        )
        journal = predecessor.journal
        if load(journal.root / "deployment-binding.json") != journal.binding:
            raise ValueError("ASC_INSTALL_HANDOVER_RECEIPT_CHANGED")
        journal.records = journal.replay()
        if row["role"] not in TRAINING_WRITERS:
            predecessor.policy()
            continue
        if (
            not journal.records
            or journal.records[-1]["phase"] != "runtime"
            or journal.records[-1]["result"] != "COMPLETE"
        ):
            raise ValueError("ASC_INSTALL_HANDOVER_NOT_COMPLETE")
        if (
            hashlib.sha256(existing(journal.root / "stopped.json", 0o600)).hexdigest()
            != result["stopped"][row["role"]]
        ):
            raise ValueError("ASC_INSTALL_HANDOVER_RECEIPT_CHANGED")
        if not predecessor.verify():
            raise ValueError("ASC_INSTALL_HANDOVER_PREDECESSOR_RESTARTED")
    return result


def stop_training_writers(
    document: dict[str, Any],
    docker: Docker,
    daemon_id: str,
    root: Path,
    *,
    quiescence: AbstractContextManager[Callable[[], None]],
) -> dict[str, Any]:
    """Use the same all-role binding/journals; never authorize model replacement."""
    inventory, recovery, _ = validate(document, docker, daemon_id)
    if docker.json("info", "--format", "{{json .}}").get("ID") != daemon_id:
        raise ValueError("ASC_INSTALL_HANDOVER_DAEMON_CHANGED")
    with operation(docker, daemon_id, root):
        docker.wait_idle()
        volumes = capture_volumes(docker, inventory)
        identity = hashlib.sha256(encode(document)).hexdigest()
        context = root / "existing-handover" / identity
        predecessors: dict[str, Predecessor] = {}
        for row in inventory["containers"]:
            predecessor = bound_predecessor(
                docker,
                row,
                recovery["targets"][row["name"].removeprefix("/")],
                volumes,
                context,
                identity,
                daemon_id,
            )
            with predecessor.journal.exclusive():
                predecessor.policy()
            predecessors[row["role"]] = predecessor
        with quiescence as check:
            check()
            for role in TRAINING_WRITERS:
                check()
                predecessors[role].disable_native()
            for role in TRAINING_WRITERS:
                check()
                if docker.json("info", "--format", "{{json .}}").get("ID") != daemon_id:
                    raise ValueError("ASC_INSTALL_HANDOVER_DAEMON_CHANGED")
                if capture_volumes(docker, inventory) != volumes:
                    raise ValueError("ASC_INSTALL_STATE_VOLUME_CHANGED")
                for previous in predecessors.values():
                    with previous.journal.exclusive():
                        previous.policy()
                        if previous.row["role"] in TRAINING_WRITERS:
                            previous.verify()
                predecessor = predecessors[role]
                with predecessor.journal.exclusive():
                    predecessor.journal.perform(
                        "runtime",
                        apply=predecessor.stop,
                        verify=predecessor.verify,
                        repeat_safe=False,
                    )
            check()
        result = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": docker.installation_id,
            "code": "ASC_INSTALL_TRAINING_WRITERS_STOPPED_NOT_DEPLOYED",
            "request_sha256": identity,
            "stopped": {
                role: hashlib.sha256(
                    existing(predecessors[role].journal.root / "stopped.json", 0o600)
                ).hexdigest()
                for role in TRAINING_WRITERS
            },
            "runtime_switched": False,
            "queue_resumed": False,
        }
        preserve(context / "training-writers.json", result)
        return training_writers_completed(document, docker, daemon_id, root)


def run(
    document: dict[str, Any],
    docker: Docker,
    daemon_id: str,
    root: Path,
    *,
    quiescence: AbstractContextManager[Callable[[], None]] | None = None,
) -> dict[str, Any]:
    """Never start/replace roles, write SQL, resume work or reset recovery."""
    inventory, recovery, image = validate(document, docker, daemon_id)
    if docker.json("info", "--format", "{{json .}}").get("ID") != daemon_id:
        raise ValueError("ASC_INSTALL_HANDOVER_DAEMON_CHANGED")
    with operation(docker, daemon_id, root):
        docker.wait_idle()
        volumes = capture_volumes(docker, inventory)
        identity = hashlib.sha256(encode(document)).hexdigest()
        context = root / "existing-handover" / identity
        predecessors: dict[str, Predecessor] = {}
        for row in inventory["containers"]:
            proof = recovery["targets"][row["name"].removeprefix("/")]
            predecessor = bound_predecessor(
                docker, row, proof, volumes, context, identity, daemon_id
            )
            with predecessor.journal.exclusive():
                predecessor.policy()
            predecessors[row["role"]] = predecessor
        with (
            quiescence if quiescence is not None else nullcontext(lambda: None)
        ) as check:
            for predecessor in predecessors.values():
                check()
                predecessor.disable_native()
            for role in ORDER:
                check()
                if docker.json("info", "--format", "{{json .}}").get("ID") != daemon_id:
                    raise ValueError("ASC_INSTALL_HANDOVER_DAEMON_CHANGED")
                if capture_volumes(docker, inventory) != volumes:
                    raise ValueError("ASC_INSTALL_STATE_VOLUME_CHANGED")
                for previous in predecessors.values():
                    with previous.journal.exclusive():
                        previous.verify()
                predecessor = predecessors[role]
                with predecessor.journal.exclusive():
                    predecessor.journal.perform(
                        "runtime",
                        apply=predecessor.stop,
                        verify=predecessor.verify,
                        repeat_safe=False,
                    )
            check()
        archives = backup(docker, inventory, image, daemon_id, root)
        for predecessor in predecessors.values():
            with predecessor.journal.exclusive():
                if not predecessor.verify():
                    raise ValueError("ASC_INSTALL_HANDOVER_PREDECESSOR_RESTARTED")
        result = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": docker.installation_id,
            "code": "ASC_INSTALL_HANDOVER_QUIESCED_NOT_DEPLOYED",
            "request_sha256": identity,
            "stopped": {
                role: hashlib.sha256(
                    existing(predecessors[role].journal.root / "stopped.json", 0o600)
                ).hexdigest()
                for role in ORDER
            },
            "state_archives": archives,
            "runtime_switched": False,
            "queue_resumed": False,
        }
        preserve(context / "result.json", result)
        return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--daemon-id", required=True)
    stages = parser.add_mutually_exclusive_group()
    stages.add_argument("--training-writers-only", action="store_true")
    stages.add_argument("--verify-training-writers", action="store_true")
    args = parser.parse_args()
    try:
        document = load(args.request, 65536)
        inventory = document["inventory"]
        docker = Docker(
            inventory["source_project"], inventory["installation_id"], args.daemon_id
        )
        root = Path("/var/lib/aelev-installation")
        if args.verify_training_writers:
            with operation(docker, args.daemon_id, root):
                result = training_writers_completed(
                    document, docker, args.daemon_id, root
                )
        elif args.training_writers_only:
            from .installation_training_guard import training_guard

            result = stop_training_writers(
                document, docker, args.daemon_id, root, quiescence=training_guard()
            )
        else:
            result = run(document, docker, args.daemon_id, root)
        sys.stdout.buffer.write(encode(result) + b"\n")
    except (OSError, ValueError, TypeError, KeyError) as error:
        logging.getLogger(__name__).error(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
