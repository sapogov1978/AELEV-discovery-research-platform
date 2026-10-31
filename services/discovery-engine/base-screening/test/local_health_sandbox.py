"""Real parallel-executor fault test in an isolated readonly Linux container."""

from __future__ import annotations

import json
import os
import sqlite3
import statistics
import subprocess
import sys
import threading
import time

from sqlalchemy import create_engine, text

from base_screening import health_heartbeat as health


def main() -> None:
    assert sqlite3.sqlite_version == "3.53.4"
    os.environ["AELEV_BSS_HEALTH_ROLE"] = "triage-worker"
    os.environ["AELEV_BSS_TRIAGE_CONCURRENCY"] = "2"
    stop, frozen = threading.Event(), threading.Event()
    ready = threading.Barrier(3)
    engine = create_engine("sqlite://")
    health.observe_engine(engine)

    def slot(index: int) -> None:
        with health.monitor("triage-worker", slot=index):
            ready.wait(timeout=5)
            while not stop.is_set():
                if index != 0 or not frozen.is_set():
                    health.progress()
                stop.wait(0.1)

    def sampler() -> None:
        try:
            while not stop.is_set():
                with engine.connect() as connection:
                    connection.execute(text("SELECT 1"))
                stop.wait(0.2)
        finally:
            engine.dispose()  # SQLite connections belong to their creating thread.

    workers = [threading.Thread(target=slot, args=(i,)) for i in range(2)]
    background = threading.Thread(target=sampler)
    timings: list[float] = []

    def probe(expected: int) -> None:
        started = time.monotonic()
        result = subprocess.run(
            [sys.executable, "-S", "/opt/aelev/src/base_screening/local_health.py"],
            timeout=5,
            check=False,
        )
        timings.append(1000 * (time.monotonic() - started))
        assert result.returncode == expected

    try:
        for worker in workers:
            worker.start()
        background.start()
        ready.wait(timeout=5)
        for _ in range(10):
            probe(0)
        frozen.set()
        time.sleep(92)
        assert all(worker.is_alive() for worker in workers) and background.is_alive()
        probe(1)  # A live peer and SQL sampler cannot certify frozen slot 0.
        frozen.clear()
        time.sleep(1.2)
        probe(0)
    finally:
        stop.set()
        for worker in workers:
            worker.join(timeout=5)
        background.join(timeout=5)
    probe(1)
    sys.stdout.write(
        json.dumps(
            {
                "two_executors_stalled_resumed_closed": True,
                "background_sql_cannot_mask": True,
                "sqlite": sqlite3.sqlite_version,
                "probes": len(timings),
                "median_ms": round(statistics.median(timings), 3),
                "max_ms": round(max(timings), 3),
            }
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
