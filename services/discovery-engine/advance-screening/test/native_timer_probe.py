"""Measure launchd disable on an isolated disposable job, never a working timer."""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path


def command(*args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["/bin/launchctl", *args], capture_output=True, timeout=10, check=False
    )


def prove(*, keep_alive: bool = False) -> dict[str, object]:
    if sys.platform != "darwin":
        raise ValueError("MACOS_REQUIRED")
    label = "com.aelev.advance-screening.timer-proof." + uuid.uuid4().hex
    domain = "gui/" + str(os.getuid())
    target = domain + "/" + label
    with tempfile.TemporaryDirectory(prefix="asc-native-timer-proof-") as temporary:
        root = Path(temporary).resolve()
        path, log = root / (label + ".plist"), root / "events.jsonl"
        script = (
            "import json,os,pathlib,time; p=pathlib.Path(" + repr(str(log)) + "); "
            "f=p.open('a'); "
            "f.write(json.dumps({'phase':'START','pid':os.getpid()})+'\\n'); "
            "f.close(); time.sleep(4); f=p.open('a'); "
            "f.write(json.dumps({'phase':'END','pid':os.getpid()})+'\\n'); f.close()"
        )
        definition = {
            "Label": label,
            "ProgramArguments": [sys.executable, "-c", script],
            "StartInterval": 2,
            "RunAtLoad": True,
        }
        if keep_alive:
            definition.pop("StartInterval")
            definition.update(KeepAlive=True, ThrottleInterval=2)
        raw = plistlib.dumps(definition)
        path.write_bytes(raw)
        path.chmod(0o600)
        registered = False
        try:
            assert command("bootstrap", domain, str(path)).returncode == 0
            registered = True
            deadline = time.monotonic() + 15
            while not log.exists() and time.monotonic() < deadline:
                time.sleep(0.2)
            assert log.exists(), "FIXTURE_DID_NOT_START"
            first = json.loads(log.read_text().splitlines()[0])
            before = command("print", target)
            assert before.returncode == 0 and re.search(
                rb"\bpid = " + str(first["pid"]).encode() + rb"\b", before.stdout
            )
            assert command("disable", target).returncode == 0
            immediate = command("print", target)
            live_after_disable = (
                immediate.returncode == 0
                and re.search(
                    rb"\bpid = " + str(first["pid"]).encode() + rb"\b", immediate.stdout
                )
                is not None
            )
            time.sleep(16 if keep_alive else 9)
            events = [json.loads(line) for line in log.read_text().splitlines()]
            return {
                "running_process_preserved": live_after_disable,
                "original_process_finished": {"phase": "END", "pid": first["pid"]}
                in events,
                "starts_after_disable": sum(e["phase"] == "START" for e in events) - 1,
                "job_still_registered": command("print", target).returncode == 0,
                "working_timer_targeted": False,
                "keep_alive": keep_alive,
            }
        finally:
            if registered:
                assert path.read_bytes() == raw
                assert command("bootout", target).returncode == 0
                assert command("print", target).returncode != 0
                assert command("enable", target).returncode == 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep-alive", action="store_true")
    args = parser.parse_args()
    sys.stdout.write(
        json.dumps(prove(keep_alive=args.keep_alive), sort_keys=True) + "\n"
    )
