"""Inspect the native host, never infer host hardware from a Linux container."""

from __future__ import annotations

import csv
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def output(command: list[str], timeout: int = 30) -> str:
    return subprocess.run(
        command, check=True, capture_output=True, text=True, timeout=timeout
    ).stdout.strip()


def inspect() -> dict[str, Any]:
    system = platform.system()
    if Path("/.dockerenv").exists() or os.environ.get(
        "container"  # noqa: SIM112 -- native OCI variable
    ):
        raise ValueError("BOOTSTRAP_MUST_RUN_ON_HOST")
    if system not in {"Darwin", "Linux", "Windows"}:
        raise ValueError("HOST_OS_UNSUPPORTED")
    if system == "Linux" and "microsoft" in platform.release().lower():
        raise ValueError("USE_NATIVE_WINDOWS_BOOTSTRAP_NOT_WSL")
    gpus: list[dict[str, Any]] = []
    if system == "Darwin":
        displays = json.loads(
            output(["/usr/sbin/system_profiler", "SPDisplaysDataType", "-json"])
        )
        for item in displays.get("SPDisplaysDataType", []):
            gpus.append(
                {
                    "vendor": (
                        "apple" if "Apple" in item.get("sppci_model", "") else "other"
                    ),
                    "name": item.get("sppci_model", item.get("_name", "unknown")),
                    "metal": any(
                        ("metal" in key or "mtl" in key)
                        and "unsupported" not in str(value).lower()
                        for key, value in item.items()
                    ),
                }
            )
    elif system == "Linux":
        for device in Path("/sys/class/drm").glob("card[0-9]*/device/vendor"):
            vendor = device.read_text().strip()
            gpus.append(
                {
                    "vendor": {
                        "0x10de": "nvidia",
                        "0x1002": "amd",
                        "0x8086": "intel",
                    }.get(vendor, vendor),
                    "name": device.parent.resolve().name,
                }
            )
    else:
        rows = json.loads(
            output(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "ConvertTo-Json -InputObject @(Get-CimInstance "
                    "Win32_VideoController | Select-Object Name,PNPDeviceID) -Compress",
                ]
            )
        )
        for item in rows:
            pnp = item.get("PNPDeviceID", "").upper()
            vendor = next(
                (
                    name
                    for code, name in [
                        ("VEN_10DE", "nvidia"),
                        ("VEN_1002", "amd"),
                        ("VEN_8086", "intel"),
                    ]
                    if code in pnp
                ),
                "other",
            )
            gpus.append({"vendor": vendor, "name": item.get("Name", "unknown")})
    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            rows = csv.reader(
                output(
                    [
                        smi,
                        "--query-gpu=index,uuid,name,memory.total,memory.free",
                        "--format=csv,noheader,nounits",
                    ]
                ).splitlines()
            )
            nvidia = [
                {
                    "vendor": "nvidia",
                    "index": int(row[0]),
                    "uuid": row[1].strip(),
                    "name": row[2].strip(),
                    "memory_mib": int(row[3]),
                    "free_mib": int(row[4]),
                }
                for row in rows
            ]
            gpus = [gpu for gpu in gpus if gpu["vendor"] != "nvidia"] + nvidia
        except (subprocess.SubprocessError, ValueError, IndexError):
            gpus.append({"vendor": "nvidia", "name": "driver unavailable"})
    return {
        "system": system,
        "architecture": platform.machine().lower(),
        "release": platform.release(),
        "gpus": gpus,
        "cpu_count": os.cpu_count() or 1,
    }


def select_backend(host: dict[str, Any], requested: str = "auto") -> dict[str, Any]:
    if requested not in {"auto", "cpu", "metal", "cuda"}:
        raise ValueError("BACKEND_INVALID")
    if requested == "cpu":
        return {"backend": "cpu", "devices": []}
    apple = (
        host["system"] == "Darwin"
        and host["architecture"] in {"arm64", "aarch64"}
        and any(gpu["vendor"] == "apple" and gpu.get("metal") for gpu in host["gpus"])
    )
    if apple and requested in {"auto", "metal"}:
        return {"backend": "metal", "devices": []}
    nvidia = [gpu for gpu in host["gpus"] if gpu["vendor"] == "nvidia"]
    if (
        nvidia
        and host["system"] in {"Linux", "Windows"}
        and requested in {"auto", "cuda"}
    ):
        suitable = [gpu for gpu in nvidia if gpu.get("memory_mib", 0) >= 8192]
        if not suitable:
            raise ValueError("NVIDIA_DRIVER_OR_8GIB_DEVICE_REQUIRED")
        device = max(suitable, key=lambda gpu: gpu["free_mib"])
        return {"backend": "cuda", "devices": [device["uuid"]]}
    if requested != "auto" or host["gpus"]:
        raise ValueError("GPU_BACKEND_UNSUPPORTED_USE_EXPLICIT_CPU_IF_INTENDED")
    return {"backend": "cpu", "devices": []}


def memory_safe(host: dict[str, Any], minimum_bytes: int) -> bool:
    if host["system"] == "Darwin":
        if (
            int(
                output(
                    ["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"]
                )
            )
            >= 4
        ):
            return False
        import re

        stats = output(["/usr/bin/vm_stat"])
        page_match = re.search(r"page size of (\d+) bytes", stats)
        if page_match is None:
            raise ValueError("MAC_MEMORY_FORMAT_UNKNOWN")
        page_size = int(page_match[1])
        pages = sum(
            int(match[1])
            for label in ("Pages free", "Pages inactive")
            if (match := re.search(label + r":\s+(\d+)", stats))
        )
        return pages * page_size >= minimum_bytes
    if host["system"] == "Linux":
        memory = dict(
            line.split(":", 1)
            for line in Path("/proc/meminfo").read_text().splitlines()
        )
        available = int(memory["MemAvailable"].split()[0]) * 1024
        if host.get("container"):
            pairs = (
                ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
                (
                    "/sys/fs/cgroup/memory/memory.limit_in_bytes",
                    "/sys/fs/cgroup/memory/memory.usage_in_bytes",
                ),
            )
            for limit_path, used_path in pairs:
                if Path(limit_path).is_file() and Path(used_path).is_file():
                    limit = Path(limit_path).read_text().strip()
                    if limit != "max":
                        used = int(Path(used_path).read_text().strip())
                        available = min(available, max(0, int(limit) - used))
                    break
            else:
                raise ValueError("HOST_MEMORY_CGROUP_UNAVAILABLE")
        return available >= minimum_bytes
    if sys.platform != "win32":
        raise ValueError("WINDOWS_MEMORY_PROBE_ON_WRONG_HOST")
    import ctypes

    class Memory(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (name, ctypes.c_ulonglong)
            for name in (
                "total",
                "available",
                "page_total",
                "page_available",
                "virtual_total",
                "virtual_available",
                "extended",
            )
        ]

    memory_status = Memory()
    memory_status.length = ctypes.sizeof(memory_status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory_status)):
        return False
    return int(memory_status.available) >= minimum_bytes


def cuda_budget(devices: list[str], minimum_free_mib: int) -> bool:
    """Do not allocate over a busy card merely because its total VRAM fits."""
    rows = csv.reader(
        output(
            [
                "nvidia-smi",
                "--query-gpu=uuid,memory.free",
                "--format=csv,noheader,nounits",
            ]
        ).splitlines()
    )
    free = {row[0].strip(): int(row[1]) for row in rows}
    return bool(devices) and all(
        free.get(device, 0) >= minimum_free_mib for device in devices
    )


def cuda_process_bytes(pid: int) -> int:
    rows = csv.reader(
        output(
            [
                "nvidia-smi",
                "--query-compute-apps=pid,used_gpu_memory",
                "--format=csv,noheader,nounits",
            ]
        ).splitlines()
    )
    return sum(int(row[1]) * 1024**2 for row in rows if int(row[0]) == pid)


def cuda_device_bytes(devices: list[str]) -> int:
    """Container PID is not a host PID: conservatively count the selected devices."""
    rows = csv.reader(
        output(
            [
                "nvidia-smi",
                "--query-gpu=uuid,memory.used",
                "--format=csv,noheader,nounits",
            ]
        ).splitlines()
    )
    used = {row[0].strip(): int(row[1]) * 1024**2 for row in rows}
    if not devices or len(set(devices)) != len(devices) or set(devices) - used.keys():
        raise ValueError("GPU_DEVICE_MEMORY_UNAVAILABLE")
    return sum(used[device] for device in devices)
