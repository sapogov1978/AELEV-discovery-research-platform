"""The installer executes only a pinned public read-only provider action."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest
from test_installation_tls_staging import separate_server_authority

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))
import asc_host_telemetry_issuers as owner  # noqa: E402
from asc_host_recovery import RecoveryOperator  # noqa: E402

IMAGE = "sha256:" + "a" * 64


def response() -> dict[str, Any]:
    certificate = separate_server_authority()
    return {
        "owner": "telemetry-certificate-renewal",
        "schema_version": 1,
        "consumer_owner": "advance-screening",
        "code": "TELEMETRY_RENEWAL_PUBLIC_ISSUERS_EXPORTED",
        "certificates": [
            {
                "id": name,
                "issuer_certificate_base64": base64.b64encode(certificate).decode(),
                "issuer_sha256": hashlib.sha256(certificate).hexdigest(),
            }
            for name in owner.MAPPING
        ],
    }


@pytest.mark.parametrize(
    "defect",
    ["owner", "schema", "consumer", "extra", "missing", "duplicate", "hash", "key"],
)
def test_provider_output_rejects_wrong_scope_and_private_data(defect: str) -> None:
    document = response()
    if defect in {"owner", "consumer"}:
        document["owner" if defect == "owner" else "consumer_owner"] = "different-owner"
    elif defect == "schema":
        document["schema_version"] = True
    elif defect == "extra":
        document["private_key"] = "not permitted"
    elif defect == "missing":
        document["certificates"].pop()
    elif defect == "duplicate":
        document["certificates"][-1] = copy.deepcopy(document["certificates"][0])
    elif defect == "hash":
        document["certificates"][0]["issuer_sha256"] = "wrong"
    else:
        raw = b"-----BEGIN PRIVATE KEY-----\nZmFrZQ==\n-----END PRIVATE KEY-----\n"
        document["certificates"][0].update(
            issuer_certificate_base64=base64.b64encode(raw).decode(),
            issuer_sha256=hashlib.sha256(raw).hexdigest(),
        )
    with pytest.raises(ValueError, match="ISSUERS_INVALID"):
        owner.public_issuers(document)


def test_collect_only_runs_read_only_operator_and_never_reads_provider_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "approved-provider-state"
    state.mkdir(mode=0o700)
    document = response()
    body = b"# pinned public provider fixture\n"
    commands: list[tuple[str, ...]] = []
    calls: list[list[str]] = []

    class Client:
        system = "Darwin"
        daemon = "engine"
        cache = tmp_path / "owner-cache"

        def command(self, *arguments: str) -> bytes:
            commands.append(arguments)
            if arguments[0] == "info":
                return b"engine\n"
            if arguments[:2] == ("image", "inspect"):
                return json.dumps(
                    {
                        "Id": IMAGE,
                        "Config": {"Labels": {"io.aelev.telemetry.issuer-export": "1"}},
                    }
                ).encode()
            assert arguments[0] == "run" and "--rm" in arguments
            assert "--mount" not in arguments and "--volume" not in arguments
            assert arguments[arguments.index("--network") + 1] == "none"
            assert "docker.sock" not in " ".join(arguments)
            return json.dumps(
                {
                    "sha256": hashlib.sha256(body).hexdigest(),
                    "source": base64.b64encode(body).decode(),
                }
            ).encode()

    original = Path.read_bytes

    def read(path: Path) -> bytes:
        assert not path.is_relative_to(state), "installer read provider canonical state"
        return original(path)

    def execute(
        arguments: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[bytes]:
        calls.append(arguments)
        assert arguments[2].startswith(str(tmp_path / "owner-cache"))
        assert arguments[3:] == [
            "export-issuers",
            "--state",
            str(state),
            "--consumer-owner",
            "advance-screening",
        ]
        assert kwargs["timeout"] == 180 and kwargs["capture_output"] is True
        return subprocess.CompletedProcess(
            arguments, 0, json.dumps(document).encode(), b""
        )

    monkeypatch.setattr(Path, "read_bytes", read)
    monkeypatch.setattr(owner.subprocess, "run", execute)
    client = cast(RecoveryOperator, Client())
    first = owner.collect(client, IMAGE, state)
    assert first == owner.public_issuers(document)
    assert owner.collect(client, IMAGE, state) == first
    assert len(calls) == 2
    script = next(client.cache.glob("telemetry-issuer-export-*.py"))
    script.write_bytes(b"unknown changed operator")
    with pytest.raises(ValueError, match="ARTIFACT_CHANGED"):
        owner.collect(client, IMAGE, state)
    assert len(calls) == 2


def test_mutable_provider_reference_is_rejected_before_docker(tmp_path: Path) -> None:
    class Client:
        system = "Darwin"

        def command(self, *_args: Any) -> bytes:
            raise AssertionError("Docker must not be called")

    with pytest.raises(ValueError, match="SCOPE_INVALID"):
        owner.collect(cast(RecoveryOperator, Client()), "provider:latest", tmp_path)
