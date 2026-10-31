"""Use published operator CLI and disposable volumes, not working identities."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host-runtime"))
import asc_host_egress as native  # noqa: E402
from asc_host_recovery import RecoveryOperator  # noqa: E402

from advance_screening.installation_docker import Docker  # noqa: E402
from advance_screening.installation_egress_delivery import bundle  # noqa: E402
from advance_screening.json_codec import encode  # noqa: E402


def credentials(root: Path, identity: str) -> tuple[bytes, bytes]:
    issuer, client = root / "issuer", root / "client"
    issuer.mkdir(mode=0o700)
    client.mkdir(mode=0o700)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "isolated-fixture-ca")])
    now = datetime.now(UTC)
    ca = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=60))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(True, False, False, False, False, True, True, False, False),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(
            x509.Name(
                [x509.NameAttribute(NameOID.COMMON_NAME, "isolated-fixture-client")]
            )
        )
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(True, False, True, False, False, False, False, False, False),
            critical=True,
        )
        .add_extension(
            x509.SubjectAlternativeName([x509.UniformResourceIdentifier(identity)]),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    for path, raw in (
        (issuer / "ca.pem", ca),
        (
            issuer / "ca.key",
            ca_key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ),
        ),
        (client / "ca.crt", ca),
        (client / "client.crt", cert),
        (client / "client.key", private),
    ):
        path.write_bytes(raw)
        path.chmod(0o600)
    return ca, private


def prove(endpoint: str, daemon: str, image: str, provider: Path) -> dict[str, Any]:
    project = "asc-egress-proof-" + uuid.uuid4().hex[:10]
    installation = str(uuid.uuid4())
    identity = "spiffe://fixture.invalid/advance/" + installation
    prefix = ["docker", "--host", endpoint]

    def execute(args: Any, payload: bytes | None) -> bytes:
        result = subprocess.run(
            [*prefix, *args], input=payload, capture_output=True, timeout=180
        )
        if result.returncode:
            raise ValueError("ASC_INSTALL_DOCKER_OPERATION_FAILED")
        return result.stdout

    docker = Docker(project, installation, daemon, executor=execute)
    volumes: list[tuple[str, str]] = []
    with tempfile.TemporaryDirectory(prefix=project) as temporary:
        root = Path(temporary).resolve()
        operator = root / "provider"
        operator.mkdir(mode=0o700)
        modules: dict[str, str] = {}
        for name in ("renewal.py", "provision.py", "authorization.py"):
            raw = native.read(provider / name, 262144)
            (operator / name).write_bytes(raw)
            (operator / name).chmod(0o600)
            modules[name] = hashlib.sha256(raw).hexdigest()
        ca, private = credentials(root, identity)
        for name in ("grants", "audit", "status", "cache"):
            (root / name).mkdir(mode=0o700)
        grant: dict[str, Any] = {
            "schema_version": 1,
            "identity": identity,
            "expires_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
            "mode": "EXPLORATION",
            "max_response_bytes": 131072,
            "timeout_seconds": 1,
            "max_concurrency": 1,
            "per_host_interval_seconds": 0.1,
            "credential_scopes": {},
            "post_scopes": {},
        }
        declaration = root / "client/grant.json"
        declaration.write_bytes(encode(grant))
        declaration.chmod(0o600)

        def provider_cli(name: str, args: list[str]) -> None:
            answer = subprocess.run(
                [sys.executable, str(operator / name), *args],
                capture_output=True,
                timeout=60,
            )
            if answer.returncode:
                raise ValueError("ASC_INSTALL_EGRESS_FIXTURE_PROVIDER_FAILED")

        provider_cli(
            "provision.py",
            [
                "apply",
                str(declaration),
                "--directory",
                str(root / "grants"),
                "--audit-directory",
                str(root / "audit"),
                "--actor",
                "isolated-fixture",
            ],
        )
        provider_cli(
            "renewal.py",
            [
                "enroll",
                "--state-directory",
                str(root / "state"),
                "--grant",
                str(declaration),
                "--issuer",
                str(root / "issuer"),
                "--client-directory",
                str(root / "client"),
                "--status-directory",
                str(root / "status"),
                "--grants-directory",
                str(root / "grants"),
                "--audit-directory",
                str(root / "audit"),
                "--actor",
                "isolated-fixture",
            ],
        )
        initial = {
            name: (root / "client" / name).read_bytes()
            for name in ("ca.crt", "client.crt", "client.key")
        }
        try:
            for role in ("egress", "egress-status"):
                volume = docker.volume(role)
                volumes.append((volume, role))
                docker.task(
                    image_id=image,
                    module="advance_screening.installation_material",
                    arguments=[
                        "initialize",
                        "--root",
                        "/var/lib/aelev-material",
                        "--role",
                        role,
                    ],
                    volumes=[(volume, role, "/var/lib/aelev-material", False)],
                    initialize_root=True,
                )
            docker.task(
                image_id=image,
                module="advance_screening.installation_material",
                arguments=["seed", "--root", "/var/lib/aelev-material"],
                volumes=[
                    (project + "_egress", "egress", "/var/lib/aelev-material", False)
                ],
                payload=encode(bundle(installation, "egress", initial)),
            )
            plan: dict[str, Any] = {
                "owner": "advance-screening",
                "schema_version": 1,
                "installation_id": installation,
                "project": project,
                "daemon_id": daemon,
                "image_id": image,
                "identity": identity,
                "ca_sha256": hashlib.sha256(ca).hexdigest(),
                "provider_python": sys.executable,
                "provider_directory": str(operator),
                "provider_modules": modules,
                "provider_state": str(root / "state"),
                "client_directory": str(root / "client"),
                "status_directory": str(root / "status"),
            }
            client = RecoveryOperator(
                endpoint=endpoint,
                daemon_id=daemon,
                project=project,
                cache=root / "cache",
            )
            first = native.once(plan, client)
            assert first["healthy"]
            current = (root / "client/client.crt").read_bytes()
            assert (
                current != initial["client.crt"]
                and (root / "client/client.key").read_bytes() == private
            )
            expected = {**initial, "client.crt": current}
            docker.task(
                image_id=image,
                module="advance_screening.installation_material",
                arguments=["verify", "--root", "/var/lib/aelev-material"],
                volumes=[
                    (project + "_egress", "egress", "/var/lib/aelev-material", True)
                ],
                payload=encode(bundle(installation, "egress", expected)),
            )
            assert native.once(plan, client)["healthy"]
            provider_cli(
                "provision.py",
                [
                    "revoke",
                    identity,
                    "--directory",
                    str(root / "grants"),
                    "--audit-directory",
                    str(root / "audit"),
                    "--actor",
                    "isolated-fixture",
                ],
            )
            rejected = native.once(plan, client)
            assert not rejected["healthy"]
            assert not native.once(plan, client)["healthy"]
            assert (root / "client/client.key").read_bytes() == private
            assert (root / "client/client.crt").read_bytes() == current
            assert not list((root / "grants").glob("*.json"))
            docker.task(
                image_id=image,
                module="advance_screening.installation_material",
                arguments=["verify", "--root", "/var/lib/aelev-material"],
                volumes=[
                    (project + "_egress", "egress", "/var/lib/aelev-material", True)
                ],
                payload=encode(bundle(installation, "egress", expected)),
            )
            return {
                "real_renewal_delivered": True,
                "key_and_trust_preserved": True,
                "repeat_verified": True,
                "revocation_not_restored": True,
                "negative_report_delivered": True,
                "working_runtime_targeted": False,
                "timer_installed": False,
                "queue_resumed": False,
            }
        finally:
            for volume, role in reversed(volumes):
                docker.require_owned("volume", volume, role)
                assert not execute(
                    [
                        "container",
                        "ls",
                        "--all",
                        "--filter",
                        "volume=" + volume,
                        "--format",
                        "{{.ID}}",
                    ],
                    None,
                )
                execute(["volume", "rm", volume], None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--provider-directory", type=Path, required=True)
    args = parser.parse_args()
    print(
        json.dumps(
            prove(args.endpoint, args.daemon_id, args.image, args.provider_directory),
            sort_keys=True,
        )
    )
