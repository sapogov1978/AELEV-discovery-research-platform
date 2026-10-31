"""Check and update an existing Base Screening deployment without mixed releases."""

from __future__ import annotations

import argparse
import json
import logging
import re
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SERVICE_PREFIX = "base-screening-"
DATABASE_ROLES = frozenset(
    {
        "api",
        "triage-worker",
        "delta-consumer",
        "policy-projection-consumer",
        "outbox-publisher",
        "delivery-worker",
        "snapshot-recovery-worker",
    }
)


def run(arguments: list[str]) -> str:
    try:
        result = subprocess.run(
            arguments, capture_output=True, text=True, check=False, timeout=600
        )
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("DEPLOYMENT_COMMAND_UNAVAILABLE_OR_TIMED_OUT") from None
    if result.returncode:
        # Compose can echo resolved env values and SQL drivers can echo DSNs.
        raise RuntimeError("DEPLOYMENT_COMMAND_FAILED")
    return result.stdout


def require_matching_releases(releases: dict[str, dict[str, str]]) -> None:
    reference = releases["migrator"]
    if any(release != reference for release in releases.values()):
        raise RuntimeError("SELECTED_RELEASES_HAVE_DIFFERENT_MIGRATIONS")


def require_pinned_images(selected: dict[str, str]) -> None:
    if any(
        re.fullmatch(r"(?:[^\s]+@)?sha256:[0-9a-f]{64}", image) is None
        for image in selected.values()
    ):
        raise RuntimeError("SELECTED_IMAGE_MUST_BE_PINNED_BY_DIGEST_OR_ID")


def check_containers(
    containers: list[dict[str, Any]], expected: dict[str, str], roles: set[str]
) -> None:
    """Check every replica by resolved image ID, not mutable image tags."""
    found: set[str] = set()
    for container in containers:
        role = container["Config"]["Labels"]["com.docker.compose.service"].removeprefix(
            SERVICE_PREFIX
        )
        if role not in roles:
            continue
        found.add(role)
        state = container["State"]
        if container["Image"] != expected[role]:
            raise RuntimeError("DEPLOYED_IMAGE_DIFFERS_FROM_SELECTED_RELEASE")
        if role == "migrator":
            if state["Status"] != "exited" or state["ExitCode"] != 0:
                raise RuntimeError("MIGRATOR_NOT_SUCCESSFUL")
        elif (
            not state["Running"] or state.get("Health", {}).get("Status") == "unhealthy"
        ):
            raise RuntimeError("RUNTIME_ROLE_NOT_READY")
    if found != roles:
        raise RuntimeError("DEPLOYED_ROLE_MISSING")


class Deployment:
    def __init__(self, env_file: Path, compose_file: Path | None = None) -> None:
        self.compose = [
            "docker",
            "compose",
            "--env-file",
            str(env_file),
            "-f",
            str(compose_file or ROOT / "compose.yml"),
            "--profile",
            "*",
        ]
        self.config = json.loads(run(self.command(["config", "--format", "json"])))
        self.config["services"] = {
            name.removeprefix(SERVICE_PREFIX): value
            for name, value in self.config["services"].items()
            if name.startswith(SERVICE_PREFIX)
        }
        if not DATABASE_ROLES | {"migrator"} <= self.config["services"].keys():
            raise RuntimeError("OWNER_COMPOSE_ROLES_MISSING")

    def command(self, arguments: list[str]) -> list[str]:
        """Address only this owner's physical Compose names, never domain roles."""
        result: list[str] = []
        for argument in arguments:
            role, separator, value = argument.partition("=")
            if role in DATABASE_ROLES | {"migrator"}:
                argument = SERVICE_PREFIX + role + separator + value
            result.append(argument)
        return self.compose + result

    def containers(self) -> list[dict[str, Any]]:
        identifiers = run(self.command(["ps", "--all", "--quiet"])).split()
        if not identifiers:
            raise RuntimeError("EXISTING_DEPLOYMENT_REQUIRED")
        return json.loads(run(["docker", "inspect", *identifiers]))

    def database(self, action: str) -> dict[str, str | None]:
        return json.loads(
            run(
                self.command(
                    [
                        "run",
                        "--rm",
                        "--no-deps",
                        "--pull",
                        "never",
                        "--entrypoint",
                        "python",
                        "migrator",
                        "-m",
                        "base_screening.schema_release",
                        action,
                    ]
                )
            )
        )

    def execute(self, *, apply: bool, backup_verified: bool) -> None:
        containers = self.containers()
        active = {
            item["Config"]["Labels"]["com.docker.compose.service"].removeprefix(
                SERVICE_PREFIX
            )
            for item in containers
            if item["State"]["Running"]
        } & DATABASE_ROLES
        if not active:
            raise RuntimeError("NO_RUNNING_DATABASE_ROLES")
        roles = active | {"migrator"}
        selected = {
            role: self.config["services"][role]["image"]
            for role in DATABASE_ROLES | {"migrator"}
        }
        require_pinned_images(selected)
        image_ids = {
            role: run(
                ["docker", "image", "inspect", "--format", "{{.Id}}", image]
            ).strip()
            for role, image in selected.items()
        }
        descriptions: dict[str, dict[str, str]] = {}
        cache: dict[str, dict[str, str]] = {}
        for role, identifier in image_ids.items():
            if identifier not in cache:
                cache[identifier] = json.loads(
                    run(
                        [
                            "docker",
                            "run",
                            "--rm",
                            "--network",
                            "none",
                            "--read-only",
                            "--entrypoint",
                            "python",
                            identifier,
                            "-m",
                            "base_screening.schema_release",
                            "describe",
                        ]
                    )
                )
            descriptions[role] = cache[identifier]
        require_matching_releases(descriptions)
        state = self.database("preflight")
        if (
            state["head"] != descriptions["migrator"]["head"]
            or state["migrations_sha256"]
            != descriptions["migrator"]["migrations_sha256"]
        ):
            raise RuntimeError("SELECTED_IMAGE_CHANGED_DURING_PREFLIGHT")
        if apply:
            if state["database_revision"] != state["head"] and not backup_verified:
                raise RuntimeError("VERIFIED_DATABASE_BACKUP_REQUIRED")
            # Stop exactly the running database roles. Never change Process Control,
            # replicas, Kafka offsets, UI, gateway or telemetry containers.
            replicas = {
                role: sum(
                    item["State"]["Running"]
                    and item["Config"]["Labels"][
                        "com.docker.compose.service"
                    ].removeprefix(SERVICE_PREFIX)
                    == role
                    for item in containers
                )
                for role in active
            }
            run(self.command(["stop", *sorted(active)]))
            run(
                self.command(
                    [
                        "up",
                        "--no-deps",
                        "--no-build",
                        "--pull",
                        "never",
                        "--force-recreate",
                        "--exit-code-from",
                        "migrator",
                        "migrator",
                    ]
                )
            )
            self.database("check")
            for role, image in selected.items():
                if (
                    run(
                        ["docker", "image", "inspect", "--format", "{{.Id}}", image]
                    ).strip()
                    != image_ids[role]
                ):
                    raise RuntimeError("SELECTED_IMAGE_CHANGED_DURING_UPDATE")
            scales = [
                argument
                for role, count in sorted(replicas.items())
                for argument in ("--scale", f"{role}={count}")
            ]
            run(
                self.command(
                    [
                        "up",
                        "-d",
                        "--no-deps",
                        "--no-build",
                        "--pull",
                        "never",
                        "--wait",
                        "--wait-timeout",
                        "120",
                        *scales,
                        *sorted(active),
                    ]
                )
            )
        check_containers(self.containers(), image_ids, roles)
        self.database("check")
        logging.info(
            json.dumps(
                {
                    "event": "deployment_verified",
                    "head": state["head"],
                    "migrations_sha256": state["migrations_sha256"],
                    "roles": sorted(roles),
                }
            )
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "apply"))
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--compose-file", type=Path)
    parser.add_argument("--backup-verified", action="store_true")
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        Deployment(
            arguments.env_file.resolve(),
            arguments.compose_file.resolve() if arguments.compose_file else None,
        ).execute(
            apply=arguments.action == "apply", backup_verified=arguments.backup_verified
        )
    except RuntimeError as error:
        logging.error(json.dumps({"event": "deployment_blocked", "code": str(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
