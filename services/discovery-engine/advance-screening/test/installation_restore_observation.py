"""Opt-in lost-observer check of the real owner restore, never a second writer."""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Sequence

from advance_screening.installation_docker import Docker, execute
from advance_screening.installation_restore_operator import restore


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("installation-id", "project", "daemon-id", "image"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    started: list[str] = []

    def observer(arguments: Sequence[str], payload: bytes | None) -> bytes:
        if (
            arguments[0] == "run"
            and "advance_screening.installation_restore" in arguments
        ):
            if started:
                raise AssertionError(
                    "a lost observation must never launch a second task"
                )
            # The exact canonical command/mounts/limits are unchanged. Only the
            # client's wait is detached to inject its loss without a 21-min wait.
            raw = execute(["run", "--detach", *arguments[1:]], payload)
            identifier = raw.decode().strip()
            if re.fullmatch(r"[a-f0-9]{64}", identifier) is None:
                raise ValueError("ASC_INSTALL_TASK_STATE_UNCONFIRMED")
            started.append(identifier)
            raise ValueError("ASC_INSTALL_DOCKER_DEADLINE")
        return execute(arguments, payload)

    owner = Docker(
        args.project, args.installation_id, args.daemon_id, executor=observer
    )
    listing = ["ps", "--no-trunc", "--format", "{{.ID}}"]
    for key, value in owner.labels("operator-task").items():
        listing += ["--filter", "label=" + key + "=" + value]
    if execute(listing, None).strip():
        raise ValueError("ASC_INSTALL_TASK_STILL_RUNNING")
    try:
        restore(owner, args.image, args.daemon_id)
    except ValueError as error:
        if str(error) != "ASC_INSTALL_TASK_STILL_RUNNING" or len(started) != 1:
            raise
    else:
        raise AssertionError("observation loss did not exercise the running-task guard")
    member = owner.inspect("container", started[0])
    if (
        member is None
        or member.get("Id") != started[0]
        or member.get("Image") != args.image
        or member.get("State", {}).get("Running") is not True
        or any(
            member.get("Config", {}).get("Labels", {}).get(key) != value
            for key, value in owner.labels("operator-task").items()
        )
    ):
        raise ValueError("ASC_INSTALL_TASK_STATE_UNCONFIRMED")
    print(
        json.dumps(
            {
                "code": "ASC_INSTALL_RESTORE_OBSERVATION_LOSS_PRESERVED",
                "container_id": started[0],
                "restore_verified": False,
                "runtime_switched": False,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
