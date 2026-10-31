"""Host-independent tests; never install tools, register services or load Qwen."""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
import secrets
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))

import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_hardware as hardware  # noqa: E402
import asc_host_install as installer  # noqa: E402
import asc_host_runtime as runtime  # noqa: E402
import asc_host_services as services  # noqa: E402


def host(system: str = "Linux", gpus: list | None = None) -> dict:
    return {
        "system": system,
        "architecture": "arm64" if system == "Darwin" else "x86_64",
        "gpus": gpus or [],
    }


def nvidia(index: int = 0, free: int = 10000, total: int = 12000) -> dict:
    return {
        "vendor": "nvidia",
        "name": "NVIDIA synthetic",
        "index": index,
        "uuid": f"GPU-synthetic-{index}",
        "memory_mib": total,
        "free_mib": free,
    }


class SelectionTest(unittest.TestCase):
    def test_mac_apple_selects_metal(self) -> None:
        value = hardware.select_backend(
            host("Darwin", [{"vendor": "apple", "metal": True}])
        )
        self.assertEqual(value, {"backend": "metal", "devices": []})

    def test_real_metal4_profiler_field_is_supported(self) -> None:
        fixture = {
            "SPDisplaysDataType": [
                {
                    "sppci_model": "Apple M4",
                    "spdisplays_mtlgpufamilysupport": "spdisplays_metal4",
                }
            ]
        }
        with (
            patch.object(hardware.platform, "system", return_value="Darwin"),
            patch.object(hardware.platform, "machine", return_value="arm64"),
            patch.object(hardware.Path, "exists", return_value=False),
            patch.object(hardware.shutil, "which", return_value=None),
            patch.object(hardware, "output", return_value=json.dumps(fixture)),
        ):
            value = hardware.inspect()
        self.assertEqual(hardware.select_backend(value)["backend"], "metal")

    def test_nvidia_linux_and_windows_use_one_device(self) -> None:
        for system in ("Linux", "Windows"):
            with self.subTest(system=system):
                value = hardware.select_backend(
                    host(system, [nvidia(0, 1000), nvidia(1, 10000)])
                )
                self.assertEqual(
                    value, {"backend": "cuda", "devices": ["GPU-synthetic-1"]}
                )

    def test_no_gpu_selects_cpu(self) -> None:
        self.assertEqual(hardware.select_backend(host())["backend"], "cpu")

    def test_small_nvidia_or_missing_driver_is_not_cpu_fallback(self) -> None:
        for gpu in (
            nvidia(total=4000),
            {"vendor": "nvidia", "name": "driver unavailable"},
        ):
            with self.assertRaisesRegex(ValueError, "DRIVER_OR_8GIB"):
                hardware.select_backend(host(gpus=[gpu]))

    def test_unknown_gpu_requires_explicit_cpu(self) -> None:
        value = host(gpus=[{"vendor": "amd", "name": "synthetic"}])
        with self.assertRaisesRegex(ValueError, "UNSUPPORTED"):
            hardware.select_backend(value)
        self.assertEqual(hardware.select_backend(value, "cpu")["backend"], "cpu")

    def test_metal_is_not_chosen_on_windows(self) -> None:
        with self.assertRaises(ValueError):
            hardware.select_backend(host("Windows"), "metal")

    def test_container_cannot_claim_to_be_native_linux_host(self) -> None:
        with (
            patch.object(hardware.Path, "exists", return_value=True),
            self.assertRaisesRegex(ValueError, "MUST_RUN_ON_HOST"),
        ):
            hardware.inspect()

    def test_critical_mac_pressure_blocks_start(self) -> None:
        with patch.object(hardware, "output", return_value="4") as probe:
            self.assertFalse(hardware.memory_safe(host("Darwin"), 1))
            self.assertEqual(probe.call_count, 1)

    def test_low_mac_free_memory_blocks_start(self) -> None:
        stats = (
            "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
            "Pages free: 100.\nPages inactive: 200."
        )
        with patch.object(hardware, "output", side_effect=["2", stats]):
            self.assertFalse(hardware.memory_safe(host("Darwin"), 6 * 1024**3))

    def test_busy_gpu_is_not_admitted_from_total_memory(self) -> None:
        with patch.object(hardware, "output", return_value="GPU-synthetic-0, 1000"):
            self.assertFalse(hardware.cuda_budget(["GPU-synthetic-0"], 6144))
            self.assertFalse(hardware.cuda_budget(["GPU-unavailable"], 6144))

    def test_gpu_usage_counts_only_the_owned_pid(self) -> None:
        with patch.object(
            hardware, "output", return_value="123, 4096\n456, 8192\n123, 1024"
        ):
            self.assertEqual(hardware.cuda_process_bytes(123), 5120 * 1024**2)

    def test_child_environment_excludes_application_credentials(self) -> None:
        with patch.dict(
            os.environ,
            {
                "AELEV_ASC_DATABASE_URL": "synthetic-sensitive",
                "AWS_SECRET_ACCESS_KEY": "synthetic-sensitive",
                "PATH": "/tools",
            },
        ):
            value = artifacts.child_environment()
            self.assertNotIn("AELEV_ASC_DATABASE_URL", value)
            self.assertNotIn("AWS_SECRET_ACCESS_KEY", value)
            self.assertEqual(value["PATH"], "/tools")

    def test_remote_context_fails_before_docker_is_called(self) -> None:
        with (
            patch.dict(os.environ, {"DOCKER_HOST": "ssh://remote.invalid"}),
            patch.object(hardware, "output") as execute,
        ):
            with self.assertRaisesRegex(ValueError, "REMOTE_DOCKER"):
                installer.docker_context()
            execute.assert_not_called()


class ArtifactTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.root = self.directory / "installation"

    def test_owner_and_api_key_are_idempotent(self) -> None:
        root = artifacts.owner_root(self.root)
        key = artifacts.api_key(root)
        original = key.read_bytes()
        self.assertEqual(artifacts.owner_root(root), root)
        self.assertEqual(artifacts.api_key(root).read_bytes(), original)
        if os.name != "nt":
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)

    def test_foreign_root_is_preserved(self) -> None:
        self.root.mkdir(mode=0o755)
        (self.root / "owner.json").write_text('{"owner":"other"}')
        before = self.root.stat().st_mode
        with self.assertRaisesRegex(ValueError, "OWNER_MISMATCH"):
            artifacts.owner_root(self.root)
        self.assertEqual(self.root.stat().st_mode, before)

    def test_nonempty_unowned_root_is_preserved(self) -> None:
        self.root.mkdir()
        existing = self.root / "operator-file"
        existing.write_bytes(b"preserve")
        with self.assertRaisesRegex(ValueError, "FOREIGN_INSTALL"):
            artifacts.owner_root(self.root)
        self.assertEqual(existing.read_bytes(), b"preserve")

    def test_secret_symlink_is_rejected(self) -> None:
        artifacts.owner_root(self.root)
        target = self.directory / "foreign"
        target.write_text(secrets.token_hex(32))
        try:
            (self.root / "api.key").symlink_to(target)
        except OSError:
            self.skipTest("symlink creation unavailable")
        with self.assertRaisesRegex(ValueError, "SYMLINK"):
            artifacts.api_key(self.root)

    def test_wrong_model_is_preserved(self) -> None:
        path = self.directory / "model.gguf"
        path.write_bytes(b"original")
        value = {"file": path.name, "bytes": 8, "sha256": "0" * 64}
        with self.assertRaisesRegex(ValueError, "DIGEST"):
            artifacts.fetch_model(value, self.directory)
        self.assertEqual(path.read_bytes(), b"original")

    def test_partial_download_is_preserved_without_network(self) -> None:
        path = self.directory / "model.gguf.host-download"
        path.write_bytes(b"partial")
        with patch.object(artifacts.urllib.request, "urlopen") as network:
            with self.assertRaisesRegex(ValueError, "PARTIAL_MODEL"):
                artifacts.fetch_model({"file": "model.gguf"}, self.directory)
            network.assert_not_called()
        self.assertEqual(path.read_bytes(), b"partial")

    def test_verified_model_is_reused_without_download(self) -> None:
        path = self.directory / "model.gguf"
        path.write_bytes(b"synthetic")
        value = {
            "file": path.name,
            "bytes": 9,
            "sha256": hashlib.sha256(b"synthetic").hexdigest(),
        }
        with patch.object(artifacts.urllib.request, "urlopen") as network:
            self.assertEqual(
                artifacts.fetch_model(value, self.directory), path.resolve()
            )
            network.assert_not_called()

    def test_manifest_path_traversal_is_rejected(self) -> None:
        (self.directory / "package.json").write_text(
            json.dumps(
                {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "files": {"../outside": "ignored"},
                }
            )
        )
        with self.assertRaisesRegex(ValueError, "PATH_INVALID"):
            installer.verify_bundle(self.directory)

    def test_installed_package_tampering_is_detected(self) -> None:
        module = self.directory / "module.py"
        module.write_bytes(b"original")
        (self.directory / "package.json").write_text(
            json.dumps(
                {
                    "owner": "advance-screening",
                    "schema_version": 1,
                    "files": {module.name: artifacts.digest(module)},
                }
            )
        )
        installer.verify_bundle(self.directory)
        module.write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "DIGEST"):
            installer.verify_bundle(self.directory)

    def test_stale_readiness_is_unknown(self) -> None:
        artifacts.save(
            self.directory / "status.json",
            {
                "state": "READY",
                "updated_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
            },
        )
        self.assertEqual(installer.status(self.directory)["state"], "UNKNOWN")

    def test_explicit_stop_does_not_require_a_live_heartbeat(self) -> None:
        artifacts.save(
            self.directory / "status.json",
            {
                "state": "STOPPED",
                "updated_at": (datetime.now(UTC) - timedelta(days=1)).isoformat(),
            },
        )
        self.assertEqual(installer.status(self.directory)["state"], "STOPPED")

    def test_package_update_reuses_only_verified_compatible_engine(self) -> None:
        root = artifacts.owner_root(self.root)
        build = root / "releases/previous/build"
        binary = build / "bin/llama-server"
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b"synthetic-native-engine")
        cache = build / "CMakeCache.txt"
        cache.write_text(
            "\n".join(
                flag[2:].replace("=", ":STRING=", 1)
                for flag in installer.cmake_flags("metal")
            )
        )
        bundle = root / "bundles/previous"
        bundle.mkdir(parents=True)
        lock = {"llama_cpp_revision": "synthetic-revision"}
        artifacts.save(bundle / "model-lock.json", lock)
        artifacts.save(
            bundle / "source-lock.json",
            json.loads((installer.HERE / "source-lock.json").read_text()),
        )
        value = host("Darwin", [{"name": "Apple synthetic"}])
        value["cpu_count"] = 10
        selection = {"backend": "metal", "devices": []}
        manifest = {"binary": str(binary), "binary_digest": artifacts.digest(binary)}
        artifacts.save(build.parent / "manifest.json", manifest)
        artifacts.save(
            root / "config.json",
            {**manifest, "host": value, "selection": selection, "bundle": str(bundle)},
        )
        with patch.object(installer, "verify_bundle", return_value=bundle.name):
            self.assertEqual(
                installer.reusable_engine(root, lock, value, selection), manifest
            )
            with self.subTest("relocated historical manifest"):
                relocated = {
                    **manifest,
                    "binary": "/old-installation/build/bin/llama-server",
                }
                artifacts.save(build.parent / "manifest.json", relocated)
                preserved = (build.parent / "manifest.json").read_bytes()
                self.assertEqual(
                    installer.reusable_engine(root, lock, value, selection), manifest
                )
                self.assertEqual(
                    (build.parent / "manifest.json").read_bytes(), preserved
                )
            with self.subTest("changed manifest digest"):
                artifacts.save(
                    build.parent / "manifest.json",
                    {**relocated, "binary_digest": "f" * 64},
                )
                with self.assertRaisesRegex(ValueError, "MANIFEST_CHANGED"):
                    installer.reusable_engine(root, lock, value, selection)
                artifacts.save(build.parent / "manifest.json", relocated)
            cache.write_text(
                cache.read_text().replace(
                    "GGML_METAL:STRING=ON", "GGML_METAL:STRING=OFF"
                )
            )
            self.assertIsNone(installer.reusable_engine(root, lock, value, selection))
            binary.write_bytes(b"modified")
            with self.assertRaisesRegex(ValueError, "ENGINE_CHANGED"):
                installer.reusable_engine(root, lock, value, selection)


class RuntimeAndServiceTest(unittest.TestCase):
    def test_retry_keeps_blocked_state_fresh_and_is_interruptible(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            artifacts.save(
                root / "status.json", {"state": "BLOCKED_MEMORY", "reason": "budget"}
            )
            stop = Mock()
            stop.wait.return_value = False
            with patch.object(runtime, "state") as heartbeat:
                runtime.retry_pause(root, {}, stop)
                self.assertEqual(heartbeat.call_count, 15)
                heartbeat.assert_called_with(root, {}, "BLOCKED_MEMORY", "budget")
                self.assertTrue(
                    all(call.args == (2,) for call in stop.wait.call_args_list)
                )
                stop.wait.return_value = True
                heartbeat.reset_mock()
                runtime.retry_pause(root, {}, stop)
                heartbeat.assert_not_called()

    def test_windows_task_is_limited_persistent_and_exactly_owned(self) -> None:
        root = Path("/owned/installation")
        xml = services.task_document(
            ["python.exe", "runtime.py", "--root", str(root)],
            root,
            "EXAMPLE\\synthetic",
        ).decode("utf-16")
        self.assertIn("LeastPrivilege", xml)
        self.assertIn("InteractiveToken", xml)
        self.assertIn("PT0S", xml)
        self.assertTrue(services.owned_task(xml, root))
        self.assertFalse(services.owned_task(xml, Path("/owned/install")))
        self.assertFalse(services.owned_task("invalid", root))

    def test_gpu_flags_do_not_silently_enable_cpu_only(self) -> None:
        for backend in ("metal", "cuda"):
            flags = installer.cmake_flags(backend)
            self.assertIn("-DGGML_" + backend.upper() + "=ON", flags)
        self.assertIn("-DGGML_CUDA=OFF", installer.cmake_flags("cpu"))

    def test_partial_gpu_offload_is_rejected(self) -> None:
        self.assertTrue(
            runtime.full_offload(
                "MTL0 model buffer; offloaded 37/37 layers to GPU", "metal"
            )
        )
        self.assertFalse(
            runtime.full_offload("MTL0; offloaded 12/37 layers to GPU", "metal")
        )
        self.assertFalse(
            runtime.full_offload("Metal compiled; offloaded 0/0 layers to GPU", "metal")
        )
        self.assertTrue(
            runtime.full_offload("CUDA0; offloaded 37/37 layers to GPU", "cuda")
        )

    def test_command_is_loopback_and_uses_secret_file_not_value(self) -> None:
        config = {
            "selection": {"backend": "metal"},
            "binary": "/owned/server",
            "model": "/owned/model.gguf",
            "port": 18189,
            "threads": 2,
            "api_key": "/owned/api.key",
        }
        command = runtime.command(config)
        self.assertEqual(command[command.index("--host") + 1], "127.0.0.1")
        self.assertIn("--api-key-file", command)
        self.assertNotIn("--api-key", command)
        self.assertNotIn("--hf-repo", command)
        self.assertIn("--no-context-shift", command)
        self.assertEqual(command[command.index("-lv") + 1], "4")

    def test_launch_agent_is_unprivileged_and_scoped(self) -> None:
        root = Path("/owned/installation")
        command = ["/owned/python", "/owned/runtime.py", "--root", str(root)]
        value = plistlib.loads(services.document("Darwin", command, root))
        self.assertEqual(value["ProgramArguments"], command)
        self.assertNotIn("UserName", value)
        self.assertNotIn("RootDirectory", value)
        self.assertTrue(value["RunAtLoad"])

    def test_systemd_unit_escapes_arguments_and_uses_user_service(self) -> None:
        value = services.document(
            "Linux", ["/owned/python", "/with space/a%file.py"], Path("/owned")
        ).decode()
        self.assertIn('"/with space/a%%file.py"', value)
        self.assertIn("NoNewPrivileges=true", value)
        self.assertNotIn("sudo", value)

    def test_newline_cannot_inject_a_service_directive(self) -> None:
        with self.assertRaisesRegex(ValueError, "ARGUMENT_INVALID"):
            services.document("Linux", ["/bin/python\nUser=root"], Path("/owned"))

    def test_foreign_user_service_is_not_replaced(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "service.plist"
            path.write_bytes(
                plistlib.dumps(
                    {"Label": services.LABEL, "WorkingDirectory": "/someone-else"}
                )
            )
            self.assertFalse(services.owned(path, "Darwin", Path("/owned")))


if __name__ == "__main__":
    unittest.main()
