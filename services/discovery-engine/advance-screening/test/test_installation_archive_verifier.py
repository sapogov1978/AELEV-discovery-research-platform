"""The archive verifier gets one read-only backup mount and no live source."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest
from test_installation_docker import IMAGE, Engine, docker

from advance_screening.installation_docker import Docker


class VerifierEngine(Engine):
    compatible = True
    result: dict[str, Any] = {"fixture": "same-frozen-proof"}

    def __call__(self, arguments: Sequence[str], payload: bytes | None) -> bytes:
        args = list(arguments)
        if args[:2] == ["image", "inspect"]:
            return json.dumps(
                {
                    "Id": IMAGE,
                    "Config": {
                        "Labels": {
                            "io.aelev.asc.state-archive-verifier": (
                                "1" if self.compatible else "0"
                            )
                        }
                    },
                }
            ).encode()
        raw = super().__call__(arguments, payload)
        if args[0] == "run":
            assert payload is not None
            assert "--verify-only" in args
            assert (
                "type=volume,source=owner-test_state-backup,target=/var/lib/aelev-state-backup,readonly"
                in args
            )
            assert (
                args.count("--mount") == 1
                and args[args.index("--network") + 1] == "none"
            )
            assert "/var/run/docker.sock" not in " ".join(args)
            return json.dumps(self.result).encode()
        return raw


def test_verifier_uses_only_frozen_backup_and_preserves_proof() -> None:
    engine = VerifierEngine()
    owner = docker(engine)
    owner.volume("state-backup")
    assert (
        owner.verify_state_archive(
            image_id=IMAGE,
            role="status-data",
            generation="a" * 64,
            proof=engine.result,
            daemon_id="test-engine",
        )
        == engine.result
    )


@pytest.mark.parametrize("change", ["writable", "source", "network", "payload", "mode"])
def test_generic_helper_cannot_expand_archive_verification_scope(change: str) -> None:
    engine = VerifierEngine()
    owner = docker(engine)
    engine.commands.clear()
    values: dict[str, Any] = {
        "image_id": IMAGE,
        "module": "advance_screening.installation_state_archive",
        "arguments": ("--verify-only",),
        "payload": b"{}",
        "volumes": [
            (
                owner.resource_name("state-backup"),
                "state-backup",
                "/var/lib/aelev-state-backup",
                True,
            )
        ],
    }
    if change == "writable":
        values["volumes"][0] = (*values["volumes"][0][:3], False)
    elif change == "source":
        values["volumes"].append(
            ("live", "status-data", "/var/lib/aelev-state-source", True)
        )
    elif change == "network":
        values["network_role"] = "access"
    elif change == "payload":
        values["payload"] = b"x" * 4097
    else:
        values["arguments"] = ()
    with pytest.raises(ValueError, match="VERIFIER_SCOPE_INVALID"):
        owner.task(**values)
    assert not engine.commands


@pytest.mark.parametrize("defect", ["role", "generation", "helper", "proof"])
def test_verifier_rejects_wrong_scope_protocol_or_changed_child_proof(
    defect: str,
) -> None:
    engine = VerifierEngine()
    owner: Docker = docker(engine)
    owner.volume("state-backup")
    values: dict[str, Any] = {
        "image_id": IMAGE,
        "role": "status-data",
        "generation": "a" * 64,
        "proof": engine.result,
        "daemon_id": "test-engine",
    }
    if defect == "helper":
        engine.compatible = False
    elif defect == "proof":
        values["proof"] = {"different": True}
    else:
        values[defect] = "foreign"
    with pytest.raises(ValueError, match="ASC_INSTALL_"):
        owner.verify_state_archive(**values)
