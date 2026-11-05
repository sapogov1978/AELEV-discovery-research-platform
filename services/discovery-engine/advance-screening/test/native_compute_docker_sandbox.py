"""Explicit Mac proof of Docker-owned state, not real model quality or GPU."""

from __future__ import annotations

import argparse
import hashlib
import http.server
import json
import platform
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host-runtime"))
import asc_host_artifacts as artifacts
from asc_host_native_bridge import Client

from advance_screening.installation_pki import atomic, authority, leaf
from advance_screening.native_weights import snapshot
from advance_screening.qwen import ModelClient
from advance_screening.training_protocol import encoded

SERVICE = Path(__file__).resolve().parents[1]

INITIALIZE = """
import os, shutil, resource
from pathlib import Path
from advance_screening.installation_client import reserve_root
from advance_screening.installation_native import configure
from advance_screening.training_protocol import write
from advance_screening.compute_bootstrap import prepare_native
fresh=Path('/var/lib/aelev-compute')
if any(fresh.iterdir()): raise ValueError('FRESH_FIXTURE_VOLUME_REQUIRED')
os.chown(fresh,0,0)
root=reserve_root(Path('/var/lib/aelev-compute'), 'compute', 'native-docker-proof')
write(root/'installation.json', {
    'owner':'advance-screening','installation_id':'native-docker-proof'})
shutil.copytree('/run/input/tls',root/'tls')
configure(Path('/run/input/plan.json'),root)
prepare_native(root,Path('/run/source-model.gguf'))
peak=Path('/sys/fs/cgroup/memory.peak')
write(root/'proof-memory.json', {
    'rss_high_water_bytes': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024,
    'cgroup_peak_bytes': int(peak.read_text()) if peak.exists() else None})
for path in [root,*root.rglob('*')]:
    if path.is_symlink(): raise ValueError('FIXTURE_SYMLINK')
    path.chmod(0o700 if path.is_dir() else 0o600)
    os.chown(path,10001,10001)
"""


def prove(
    root: Path, image: str, endpoint: str, weights_source: Path
) -> dict[str, Any]:
    if (
        platform.system() != "Darwin"
        or root.exists()
        or not re.fullmatch(r"sha256:[a-f0-9]{64}", image)
        or not endpoint.startswith("unix:///")
        or any(p.is_symlink() for p in (weights_source, *weights_source.parents))
    ):
        raise ValueError("FRESH_LOCAL_MAC_PROOF_REQUIRED")
    root.mkdir(mode=0o700, parents=True)
    source_snapshot = snapshot(weights_source.stat())
    name = "asc-native-proof-" + uuid.uuid4().hex[:12]
    containers: list[str] = []
    volume_created = False
    complete = False

    def docker(*arguments: str, timeout: float | None = 60) -> bytes:
        result = subprocess.run(
            ["docker", "--host", endpoint, *arguments],
            capture_output=True,
            check=False,
            timeout=timeout,
        )
        if result.returncode:
            raise ValueError("NATIVE_PROOF_DOCKER_UNCONFIRMED")
        return result.stdout

    key = secrets.token_urlsafe(48)

    class Backend(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            if (
                self.path != "/v1/models"
                or self.headers.get("Authorization") != "Bearer " + key
            ):
                self.send_error(403)
                return
            raw = b'{"data":[{"id":"software-native-fixture"}]}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    backend = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Backend)
    thread = threading.Thread(target=backend.serve_forever, daemon=True)
    thread.start()
    try:
        daemon = docker("info", "--format", "{{.ID}}").decode().strip()
        model_definition = json.loads((SERVICE / "model-lock.json").read_bytes())[
            "models"
        ][0]
        model = model_definition["sha256"]
        if weights_source.stat().st_size != model_definition["bytes"]:
            raise ValueError("NATIVE_PROOF_SOURCE_IDENTITY_INVALID")
        inputs = root / "input"
        inputs.mkdir(mode=0o700)
        issuer = root / "issuer"
        authority(issuer, "native-docker-proof")
        tls = inputs / "tls"
        leaf(
            tls,
            issuer,
            name="server",
            uri="spiffe://drp.local/advance-screening/compute/native-docker-proof",
            server_name="127.0.0.1",
        )
        atomic(tls / "client-ca.crt", (issuer / "ca.crt").read_bytes())
        plan = {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": "native-docker-proof",
            "node_id": str(uuid.uuid4()),
            "model_digest": model,
            "engine_digest": "b" * 64,
            "backend_port": backend.server_port,
            "backend": "metal",
            "host_system": "Darwin",
            "training_profile": None,
        }
        artifacts.save(inputs / "plan.json", plan)
        docker(
            "volume",
            "create",
            "--label",
            "io.aelev.owner=advance-screening",
            "--label",
            "io.aelev.proof=" + name,
            name,
        )
        volume_created = True
        init = (
            docker(
                "create",
                "--name",
                name + "-init",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--cap-add",
                "CHOWN",
                "--cap-add",
                "DAC_OVERRIDE",
                "--user",
                "0:0",
                "--memory",
                "1g",
                "--pids-limit",
                "32",
                "--mount",
                "type=volume,src=" + name + ",dst=/var/lib/aelev-compute",
                "--mount",
                "type=bind,src=" + str(inputs) + ",dst=/run/input,readonly",
                "--mount",
                "type=bind,src="
                + str(weights_source.resolve())
                + ",dst=/run/source-model.gguf,readonly",
                "--entrypoint",
                "python",
                image,
                "-c",
                INITIALIZE,
            )
            .decode()
            .strip()
        )
        containers.append(init)
        copied_at = time.monotonic()
        docker("start", "--attach", init, timeout=None)
        import_seconds = time.monotonic() - copied_at
        detail = json.loads(docker("inspect", init))[0]
        if detail["State"]["ExitCode"] != 0:
            raise ValueError("NATIVE_PROOF_INITIALIZATION_FAILED")
        docker(
            "cp",
            init + ":/var/lib/aelev-compute/proof-memory.json",
            str(root / "proof-memory.json"),
        )
        memory = json.loads((root / "proof-memory.json").read_bytes())
        invitation_path = root / "invitation.json"
        docker(
            "cp",
            init + ":/var/lib/aelev-compute/native-invitation.json",
            str(invitation_path),
        )
        invitation_path.chmod(0o600)
        invitation = json.loads(invitation_path.read_bytes())
        runtime = (
            docker(
                "create",
                "--name",
                name + "-runtime",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges:true",
                "--memory",
                "512m",
                "--pids-limit",
                "64",
                "--tmpfs",
                "/tmp:size=32m,mode=1777",
                "--publish",
                "127.0.0.1::18190",
                "--publish",
                "127.0.0.1::18192",
                "--mount",
                "type=volume,src=" + name + ",dst=/var/lib/aelev-compute",
                "--health-cmd",
                "python -S /opt/aelev/compute-health.py",
                "--health-interval",
                "1s",
                "--health-timeout",
                "2s",
                "--health-retries",
                "3",
                image,
            )
            .decode()
            .strip()
        )
        containers.append(runtime)
        docker("start", runtime)

        def port(number: int) -> int:
            raw = docker("port", runtime, str(number) + "/tcp").decode().strip()
            if re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", raw) is None:
                raise ValueError("NATIVE_PROOF_LOOPBACK_REQUIRED")
            return int(raw.rsplit(":", 1)[1])

        native_root = artifacts.owner_root(root / "native-cache")
        atomic(native_root / "api.key", key.encode())
        invitation["bridge_port"] = port(18192)
        artifacts.save(native_root / "native-compute.json", invitation)
        config = {
            "owner": "advance-screening",
            "host": {"system": "Darwin"},
            "selection": {"backend": "metal"},
            "model_digest": model,
            "binary_digest": "b" * 64,
            "port": backend.server_port,
            "api_key": str(native_root / "api.key"),
            "model_identity": model_definition,
            "model": str(native_root / "weights" / model_definition["file"]),
        }
        run = str(uuid.uuid4())
        local = Client(native_root, config, run)
        status = {
            "owner": "advance-screening",
            "state": "READY",
            "reason": None,
            "updated_at": datetime.now(UTC).isoformat(),
            "run_id": run,
            "backend": "metal",
            "model_digest": model,
            "engine_digest": "b" * 64,
            "admission": "NOT_GRANTED",
        }
        deadline = time.monotonic() + 180
        while True:
            artifacts.save(
                native_root / "status.json",
                {**status, "updated_at": datetime.now(UTC).isoformat()},
            )
            try:
                local.sync()
                break
            except ValueError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.25)
        restored_at = time.monotonic()
        restored = local.restore_model()
        restore_seconds = time.monotonic() - restored_at
        reused_at = time.monotonic()
        if local.restore_model() != restored:
            raise ValueError("NATIVE_PROOF_CACHE_REPEAT_FAILED")
        reuse_seconds = time.monotonic() - reused_at
        artifacts.save(
            native_root / "status.json",
            {**status, "updated_at": datetime.now(UTC).isoformat()},
        )
        local.sync()
        control = root / "control"
        leaf(
            control,
            issuer,
            name="client",
            uri="spiffe://drp.local/advance-screening/control/native-docker-proof",
        )
        atomic(control / "ca.crt", (issuer / "ca.crt").read_bytes())
        atomic(
            control / "connection.json",
            encoded(
                {
                    "owner": "advance-screening",
                    "transport": "https-mtls",
                    "installation_id": "native-docker-proof",
                    "model_digest": model,
                    "url": "https://127.0.0.1:" + str(port(18190)),
                }
            ),
        )
        client = ModelClient(control, model)
        client.host_status("b" * 64)
        if client.request("/v1/models")["data"][0]["id"] != "software-native-fixture":
            raise ValueError("NATIVE_PROOF_BACKEND_ROUTE_FAILED")
        raw = b"GGUFpersistent-fixture"
        digest = hashlib.sha256(raw).hexdigest()
        receipt = local.request(
            "PUT", "/v1/native/artifacts/" + digest, raw, binary=True
        )
        if receipt.get("artifact_digest") != "sha256:" + digest:
            raise ValueError("NATIVE_PROOF_ARTIFACT_FAILED")
        docker("exec", runtime, "python", "-S", "/opt/aelev/compute-health.py")
        docker("stop", "--timeout", "10", runtime)
        docker("start", runtime)
        # Docker reallocates ephemeral host ports on start. Production uses
        # fixed installer-selected ports; the isolated fixture must rediscover.
        invitation["bridge_port"] = port(18192)
        local.invitation["bridge_port"] = invitation["bridge_port"]
        artifacts.save(native_root / "native-compute.json", invitation)
        descriptor = json.loads((control / "connection.json").read_bytes())
        descriptor["url"] = "https://127.0.0.1:" + str(port(18190))
        atomic(control / "connection.json", encoded(descriptor))
        client = ModelClient(control, model)
        deadline = time.monotonic() + 180
        while True:
            artifacts.save(
                native_root / "status.json",
                {**status, "updated_at": datetime.now(UTC).isoformat()},
            )
            try:
                local.sync()
                break
            except ValueError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.25)
        if local.request("GET", "/v1/native/artifacts/" + digest, binary=True) != raw:
            raise ValueError("NATIVE_PROOF_ARTIFACT_NOT_PERSISTENT")
        client.host_status("b" * 64)
        if client.request("/v1/models")["data"][0]["id"] != "software-native-fixture":
            raise ValueError("NATIVE_PROOF_RESTART_ROUTE_FAILED")
        answer = {
            "owner": "advance-screening",
            "daemon_id": daemon,
            "image": image,
            "project": name,
            "containers": containers,
            "volume": name,
            "private_backend_route": True,
            "mtls": True,
            "artifact_persistent": True,
            "restart": True,
            "real_model_loaded": False,
            "processing_enabled": False,
            "base_model_bytes": model_definition["bytes"],
            "base_model_sha256": model,
            "native_cache_restored": True,
            "base_import_seconds": round(import_seconds, 3),
            "native_restore_seconds": round(restore_seconds, 3),
            "native_reuse_seconds": round(reuse_seconds, 3),
            "copy_rss_high_water_bytes": memory["rss_high_water_bytes"],
            "copy_cgroup_peak_bytes": memory["cgroup_peak_bytes"],
        }
        if snapshot(weights_source.stat()) != source_snapshot:
            raise ValueError("NATIVE_PROOF_ORIGINAL_SOURCE_CHANGED")
        artifacts.save(root / "result.json", answer)
        complete = True
        return answer
    finally:
        backend.shutdown()
        backend.server_close()
        thread.join(timeout=5)
        for identity in reversed(containers):
            row = json.loads(docker("inspect", identity))[0]
            if row["Image"] != image or row["Name"] not in {
                "/" + name + "-init",
                "/" + name + "-runtime",
            }:
                raise ValueError("NATIVE_PROOF_CLEANUP_SCOPE_CHANGED")
            if row["State"]["Running"]:
                docker("stop", "--timeout", "10", identity)
            if complete:
                docker("rm", identity)
        if complete and volume_created:
            value = json.loads(docker("volume", "inspect", name))[0]
            if value["Labels"].get("io.aelev.proof") != name:
                raise ValueError("NATIVE_PROOF_CLEANUP_SCOPE_CHANGED")
            docker("volume", "rm", name)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--weights-source", required=True, type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            prove(args.root, args.image, args.endpoint, args.weights_source),
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
