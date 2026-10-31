"""Exercise the real supervisor guard without starting a process or GPU model."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))

import asc_host_runtime as runtime  # noqa: E402


class WindowsGpuGuardTest(unittest.TestCase):
    def run_supervisor(
        self,
        system: str,
        *,
        container: bool = False,
        device_memory: list[int] | None = None,
        process_memory: int = 5 * 1024**3,
    ) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = {
                "owner": "advance-screening",
                "binary": str(root / "not-executed"),
                "binary_digest": "synthetic-engine",
                "model_identity": {},
                "model": str(root / "not-loaded"),
                "host": {"system": system, "container": container},
                "selection": {"backend": "cuda", "devices": ["GPU-selected"]},
                "memory_gib": 8,
                "port": 18189,
            }
            (root / "config.json").write_text(json.dumps(config))
            stop = threading.Event()
            states: list[tuple[str, str]] = []

            def observe(
                _root: Path,
                _config: dict[str, Any],
                state: str,
                reason: str = "",
                **_options: Any,
            ) -> None:
                states.append((state, reason))
                if state in {"READY", "BLOCKED_MEMORY", "FAILED"}:
                    stop.set()

            child = Mock(pid=123, returncode=0)
            child.poll.return_value = None
            with (
                patch.object(runtime.threading, "Event", return_value=stop),
                patch.object(stop, "wait", side_effect=lambda _seconds: stop.is_set()),
                patch.object(runtime.signal, "signal"),
                patch.object(runtime, "bridge", return_value=None),
                patch.object(
                    runtime.artifacts, "digest", return_value="synthetic-engine"
                ),
                patch.object(runtime.artifacts, "verify_model"),
                patch.object(runtime.learning, "pending", return_value=None),
                patch.object(runtime.hardware, "memory_safe", return_value=True),
                patch.object(runtime.hardware, "cuda_budget", return_value=True),
                patch.object(
                    runtime.hardware,
                    "cuda_device_bytes",
                    side_effect=device_memory or [0, 5 * 1024**3],
                ) as device,
                patch.object(
                    runtime.hardware,
                    "cuda_process_bytes",
                    return_value=process_memory,
                    side_effect=ValueError("N/A") if system == "Windows" else None,
                ) as process,
                patch.object(runtime.socket, "socket"),
                patch.object(runtime, "command", return_value=["not-executed"]),
                patch.object(runtime.subprocess, "Popen", return_value=child) as spawn,
                patch.object(runtime, "rss_bytes", return_value=1024),
                patch.object(runtime, "ready", return_value=True),
                patch.object(runtime, "full_offload", return_value=True),
                patch.object(runtime, "state", side_effect=observe),
                patch.object(
                    runtime, "retry_pause", side_effect=lambda *_args: stop.set()
                ),
            ):
                runtime.supervise(root)
            return {
                "states": states,
                "device_calls": device.call_args_list,
                "process_calls": process.call_args_list,
                "spawned": spawn.call_count,
                "terminated": child.terminate.call_count,
            }

    def test_windows_uses_selected_device_memory_not_unavailable_wddm_process_value(
        self,
    ) -> None:
        result = self.run_supervisor("Windows")
        self.assertIn(("READY", ""), result["states"])
        self.assertEqual(result["process_calls"], [])
        self.assertEqual(len(result["device_calls"]), 2)
        self.assertTrue(
            all(call.args == (["GPU-selected"],) for call in result["device_calls"])
        )
        self.assertEqual(result["spawned"], 1)
        self.assertEqual(result["terminated"], 1)

    def test_windows_busy_device_is_blocked_before_process_start(self) -> None:
        result = self.run_supervisor("Windows", device_memory=[3 * 1024**3])
        self.assertIn(
            ("BLOCKED_MEMORY", "GPU_MEMORY_BUDGET_UNAVAILABLE"), result["states"]
        )
        self.assertEqual(result["spawned"], 0)
        self.assertEqual(result["process_calls"], [])

    def test_windows_exceeded_device_budget_stops_only_owned_child(self) -> None:
        result = self.run_supervisor("Windows", device_memory=[0, 9 * 1024**3])
        self.assertIn(
            ("BLOCKED_MEMORY", "GPU_DEVICE_BUDGET_EXCEEDED"), result["states"]
        )
        self.assertEqual(result["terminated"], 1)
        self.assertEqual(result["process_calls"], [])

    def test_windows_equal_budget_boundaries_are_not_reduced(self) -> None:
        result = self.run_supervisor(
            "Windows", device_memory=[2 * 1024**3, 8 * 1024**3]
        )
        self.assertIn(("READY", ""), result["states"])
        self.assertEqual(result["process_calls"], [])

    def test_linux_native_keeps_process_accounting(self) -> None:
        result = self.run_supervisor("Linux")
        self.assertIn(("READY", ""), result["states"])
        self.assertEqual(result["device_calls"], [])
        self.assertEqual(len(result["process_calls"]), 1)
        self.assertEqual(result["process_calls"][0].args, (123,))

    def test_linux_native_preserves_process_budget_failure(self) -> None:
        result = self.run_supervisor("Linux", process_memory=9 * 1024**3)
        self.assertIn(
            ("BLOCKED_MEMORY", "GPU_PROCESS_BUDGET_EXCEEDED"), result["states"]
        )
        self.assertEqual(result["terminated"], 1)

    def test_linux_container_keeps_selected_device_accounting(self) -> None:
        result = self.run_supervisor("Linux", container=True)
        self.assertIn(("READY", ""), result["states"])
        self.assertEqual(result["process_calls"], [])
        self.assertEqual(len(result["device_calls"]), 2)


if __name__ == "__main__":
    unittest.main()
