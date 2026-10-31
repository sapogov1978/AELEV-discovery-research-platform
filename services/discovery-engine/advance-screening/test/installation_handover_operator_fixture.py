"""Test-only lost-ACK wrapper; production has no injectable failure flag."""

import os
from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from advance_screening import (
    installation_docker,
    installation_handover,
    installation_training_guard,
)

original = installation_docker.execute
root = Path("/var/lib/aelev-installation")


@contextmanager
def fixture_guard() -> Any:
    """Exercise ordering only; this Docker fixture deliberately has no SQL."""
    marker = root / "fixture-training-guard"
    marker.touch(mode=0o600)
    try:
        yield lambda: None
    finally:
        marker.unlink()


installation_training_guard.training_guard = fixture_guard


def execute(arguments: Sequence[str], payload: bytes | None) -> bytes:
    result = original(arguments, payload)
    if list(arguments[:2]) == ["container", "stop"]:
        import sys

        if "--training-writers-only" in sys.argv:
            assert (root / "fixture-training-guard").exists()
        with (root / "fixture-dispatches.txt").open("a") as stream:
            stream.write(arguments[-1] + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        marker = root / "fixture-ack-lost"
        if not marker.exists():
            marker.touch(mode=0o600)
            raise ValueError("ASC_INSTALL_DOCKER_DEADLINE")
    return result


class ProofDocker(installation_docker.Docker):
    def __init__(self, project: str, installation_id: str, daemon_id: str) -> None:
        super().__init__(project, installation_id, daemon_id, executor=execute)


installation_handover.Docker = ProofDocker
installation_handover.main()
