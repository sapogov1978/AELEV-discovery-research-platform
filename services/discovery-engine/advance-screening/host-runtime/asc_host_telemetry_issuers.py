"""Read public issuer proofs through the approved provider, never its state."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, cast

import asc_host_artifacts as artifacts
from asc_host_recovery import RecoveryOperator, require

MAPPING = {
    "runtime": ("telemetry-client", "runtime.crt"),
    "sender": ("telemetry-sender", "sender.crt"),
    "central-write": ("telemetry-sender", "central-write.crt"),
    "local-query": ("telemetry-sender", "local-query.crt"),
    "local-write": ("telemetry-sender", "local-write.crt"),
}
EXPORT = """import base64,hashlib,json
from pathlib import Path
p=Path('/opt/aelev/telemetry-renewal.py')
assert p.is_file() and not p.is_symlink() and p.stat().st_size < 131072
raw=p.read_bytes()
print(json.dumps({'sha256':hashlib.sha256(raw).hexdigest(),'source':base64.b64encode(raw).decode()}))
"""


def public_issuers(value: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Check provider scope and hashes; the canonical TLS verifier checks X.509."""
    require(
        set(value)
        == {"owner", "schema_version", "consumer_owner", "code", "certificates"}
        and value.get("owner") == "telemetry-certificate-renewal"
        and type(value.get("schema_version")) is int
        and value["schema_version"] == 1
        and value.get("consumer_owner") == "advance-screening"
        and value.get("code") == "TELEMETRY_RENEWAL_PUBLIC_ISSUERS_EXPORTED"
        and isinstance(value.get("certificates"), list),
        "ASC_INSTALL_TELEMETRY_ISSUERS_INVALID",
    )
    rows = cast(list[Any], value["certificates"])
    require(len(rows) == len(MAPPING), "ASC_INSTALL_TELEMETRY_ISSUERS_INVALID")
    result: dict[str, dict[str, str]] = {}
    seen: set[str] = set()
    for row in rows:
        require(isinstance(row, dict), "ASC_INSTALL_TELEMETRY_ISSUERS_INVALID")
        row = cast(dict[str, Any], row)
        name = row.get("id")
        require(
            set(row) == {"id", "issuer_certificate_base64", "issuer_sha256"}
            and isinstance(name, str)
            and name in MAPPING
            and name not in seen
            and isinstance(row.get("issuer_certificate_base64"), str)
            and len(row["issuer_certificate_base64"]) <= 350000,
            "ASC_INSTALL_TELEMETRY_ISSUERS_INVALID",
        )
        assert isinstance(name, str)
        raw = base64.b64decode(row["issuer_certificate_base64"], validate=True)
        require(
            0 < len(raw) <= 256 * 1024
            and hashlib.sha256(raw).hexdigest() == row.get("issuer_sha256")
            and re.fullmatch(
                rb"-----BEGIN CERTIFICATE-----\r?\n"
                rb"[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----\s*",
                raw,
            )
            is not None,
            "ASC_INSTALL_TELEMETRY_ISSUERS_INVALID",
        )
        role, leaf = MAPPING[name]
        result.setdefault(role, {})[leaf] = row["issuer_certificate_base64"]
        seen.add(name)
    return result


def collect(
    client: RecoveryOperator, reference: str, state: Path
) -> dict[str, dict[str, str]]:
    """Fetch one pinned public operator and invoke only its read-only action."""
    require(
        client.system in {"Darwin", "Linux"}
        and re.fullmatch(
            r"(?:sha256:[a-f0-9]{64}|[A-Za-z0-9._/:-]+@sha256:[a-f0-9]{64})", reference
        )
        is not None
        and state.is_absolute()
        and not any(p.is_symlink() or p.is_junction() for p in (state, *state.parents)),
        "ASC_INSTALL_TELEMETRY_ISSUERS_SCOPE_INVALID",
    )
    artifacts.check_private(state, directory=True)
    require(
        client.command("info", "--format", "{{.ID}}").decode().strip() == client.daemon,
        "ASC_INSTALL_CONTROL_DAEMON_CHANGED",
    )
    try:
        raw = client.command("image", "inspect", reference, "--format", "{{json .}}")
    except ValueError as error:
        if (
            str(error) != "ASC_INSTALL_RECOVERY_IMAGE_NOT_FOUND"
            or "@sha256:" not in reference
        ):
            raise
        client.command("pull", reference)
        raw = client.command("image", "inspect", reference, "--format", "{{json .}}")
    image = cast(dict[str, Any], json.loads(raw))
    identifier = image.get("Id")
    require(
        isinstance(identifier, str)
        and re.fullmatch(r"sha256:[a-f0-9]{64}", identifier) is not None
        and ("@sha256:" in reference or identifier == reference)
        and not image.get("Config", {}).get("Volumes")
        and image.get("Config", {})
        .get("Labels", {})
        .get("io.aelev.telemetry.issuer-export")
        == "1",
        "ASC_INSTALL_TELEMETRY_ISSUERS_IMAGE_INVALID",
    )
    assert isinstance(identifier, str)
    exported = client.command(
        "run",
        "--rm",
        "--read-only",
        "--network",
        "none",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--memory",
        "64m",
        "--pids-limit",
        "16",
        "--entrypoint",
        "python",
        identifier,
        "-S",
        "-c",
        EXPORT,
    )
    require(len(exported) <= 180000, "ASC_INSTALL_TELEMETRY_ISSUERS_INVALID")
    package = cast(dict[str, Any], json.loads(exported))
    require(
        set(package) == {"sha256", "source"}, "ASC_INSTALL_TELEMETRY_ISSUERS_INVALID"
    )
    body = base64.b64decode(package["source"], validate=True)
    digest = hashlib.sha256(body).hexdigest()
    require(
        0 < len(body) < 131072 and package["sha256"] == digest,
        "ASC_INSTALL_TELEMETRY_ISSUERS_INVALID",
    )
    cache = artifacts.owner_root(
        client.cache, read_only=(client.cache / "owner.json").exists()
    )
    script = cache / ("telemetry-issuer-export-" + digest + ".py")
    with artifacts.instance_lock(cache, "telemetry-issuer-acquisition.lock"):
        if script.exists() or script.is_symlink():
            require(
                artifacts.read_private(script, 131072) == body,
                "ASC_INSTALL_TELEMETRY_ISSUERS_ARTIFACT_CHANGED",
            )
        else:
            descriptor, temporary = tempfile.mkstemp(
                dir=cache, prefix=".telemetry-issuer-"
            )
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(body)
                    stream.flush()
                    os.fsync(stream.fileno())
                artifacts.private(Path(temporary))
                os.replace(temporary, script)
            finally:
                Path(temporary).unlink(missing_ok=True)
        try:
            response = subprocess.run(
                [
                    sys.executable,
                    "-S",
                    str(script),
                    "export-issuers",
                    "--state",
                    str(state),
                    "--consumer-owner",
                    "advance-screening",
                ],
                env=artifacts.child_environment(),
                capture_output=True,
                timeout=180,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError("ASC_INSTALL_TELEMETRY_ISSUERS_UNAVAILABLE") from None
        require(
            artifacts.read_private(script, 131072) == body,
            "ASC_INSTALL_TELEMETRY_ISSUERS_ARTIFACT_CHANGED",
        )
    require(
        response.returncode == 0 and len(response.stdout) <= 2 * 1024**2,
        "ASC_INSTALL_TELEMETRY_ISSUERS_REJECTED",
    )
    return public_issuers(cast(dict[str, Any], json.loads(response.stdout)))
