"""Software resource guards, not physical CUDA or container attestations."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "host-runtime"))

import asc_host_hardware as hardware  # noqa: E402


class ContainerLimitsTest(unittest.TestCase):
    def test_container_never_counts_the_hosts_free_ram_as_its_own(self) -> None:
        values = {
            "/proc/meminfo": "MemAvailable: 1073741824 kB\n",
            "/sys/fs/cgroup/memory.max": str(8 * 1024**3),
            "/sys/fs/cgroup/memory.current": str(7 * 1024**3),
        }
        with (
            patch.object(Path, "read_text", lambda path: values[str(path)]),
            patch.object(Path, "is_file", lambda path: str(path) in values),
        ):
            self.assertFalse(
                hardware.memory_safe(
                    {"system": "Linux", "container": True}, 2 * 1024**3
                )
            )
            self.assertTrue(hardware.memory_safe({"system": "Linux"}, 2 * 1024**3))

    def test_unknown_cgroup_is_not_silently_ignored(self) -> None:
        with (
            patch.object(
                Path, "read_text", return_value="MemAvailable: 999999999 kB\n"
            ),
            patch.object(Path, "is_file", return_value=False),
            self.assertRaisesRegex(ValueError, "CGROUP_UNAVAILABLE"),
        ):
            hardware.memory_safe({"system": "Linux", "container": True}, 1024)

    def test_container_vram_does_not_use_an_unrelated_host_pid(self) -> None:
        with patch.object(
            hardware, "output", return_value="GPU-one, 6144\nGPU-two, 4096"
        ):
            self.assertEqual(hardware.cuda_device_bytes(["GPU-one"]), 6144 * 1024**2)
            self.assertEqual(
                hardware.cuda_device_bytes(["GPU-one", "GPU-two"]), 10240 * 1024**2
            )
            for devices in ([], ["missing"], ["GPU-one", "GPU-one"]):
                with self.assertRaisesRegex(
                    ValueError, "GPU_DEVICE_MEMORY_UNAVAILABLE"
                ):
                    hardware.cuda_device_bytes(devices)


if __name__ == "__main__":
    unittest.main()
