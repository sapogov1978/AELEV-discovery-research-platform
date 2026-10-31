"""Real ASGI/HTTP and Linux marker proof, with fixture storage and no credentials."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import uvicorn
from sqlalchemy.exc import SQLAlchemyError

from advance_screening import api, health
from advance_screening.repository import Repository


class Snapshot:
    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def warm(self) -> None:
        pass

    def close(self) -> None:
        pass


def status(path: str) -> int:
    try:
        with urllib.request.urlopen(
            "http://127.0.0.1:18080" + path, timeout=2
        ) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def main() -> None:
    if sys.platform != "linux" or not Path("/proc/self/stat").is_file():
        raise RuntimeError("ASC_API_LINUX_CONTAINER_REQUIRED")
    os.environ["AELEV_ASC_HEALTH_ROLE"] = "api"
    repository = Mock(spec=Repository)
    repository.owner = "advance-screening"
    repository.engine = Mock()
    repository.processes = Mock()
    api.DeliveryJournal = Mock()
    api.PostgresSnapshotStore = Mock()
    api.DeliverySnapshot = Mock(side_effect=Snapshot)
    application = api.create_app(
        repository, Mock(), issuer="https://software.invalid", client_id="software-only"
    )
    server = uvicorn.Server(
        uvicorn.Config(
            application,
            host="127.0.0.1",
            port=18080,
            access_log=False,
            log_level="critical",
            lifespan="on",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 45
    try:
        while not server.started:
            if not thread.is_alive() or time.monotonic() >= deadline:
                raise RuntimeError("ASC_API_SANDBOX_STARTUP_FAILED")
            time.sleep(0.05)
        ready = status("/readyz")
        assert ready == 200 and health.healthy()
        repository.verify_schema.side_effect = SQLAlchemyError(
            "software-only unavailable database"
        )
        unavailable = status("/readyz")
        live = status("/healthz")
        assert unavailable == 503 and live == 200
        reads = repository.verify_schema.call_count
        elapsed: list[float] = []
        for _ in range(5):
            started = time.monotonic()
            result = subprocess.run(
                [sys.executable, "-S", "-m", "advance_screening.health_signal"],
                check=False,
                capture_output=True,
                timeout=3,
            )
            elapsed.append(round((time.monotonic() - started) * 1000, 3))
            assert result.returncode == 0 and not result.stdout and not result.stderr
        assert repository.verify_schema.call_count == reads
        repository.engine.connect.assert_not_called()
    finally:
        server.should_exit = True
        thread.join(timeout=20)
    assert not thread.is_alive()
    assert not health.healthy() and not (health.ROOT / "api.json").exists()
    assert not (health.ROOT / "api.signal").exists()
    stopped = subprocess.run(
        [sys.executable, "-S", "-m", "advance_screening.health_signal"],
        check=False,
        capture_output=True,
        timeout=3,
    )
    assert stopped.returncode == 1 and not stopped.stdout and not stopped.stderr
    repository.close.assert_called_once()
    assert Path("/proc/self/stat").is_file()
    print(
        json.dumps(
            {
                "code": "ASC_API_HEARTBEAT_SANDBOX_VERIFIED",
                "ready": ready,
                "storage_unavailable": unavailable,
                "live": live,
                "probe_milliseconds": elapsed,
                "probe_database_calls": 0,
                "shutdown_withdrawn": True,
                "stopped_probe_exit": stopped.returncode,
                "working_storage_used": False,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
