"""Software-only process fixture; no SQL service, queue, model or network."""

import os
import signal
import sqlite3
import threading
from pathlib import Path
from types import FrameType

stopped = threading.Event()


def stop(_: int, __: FrameType | None) -> None:
    stopped.set()


signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGQUIT, stop)
role = os.environ["AELEV_ASC_FIXTURE_ROLE"]
database = None
if role in {"status-publisher", "telemetry-sender"}:
    directory = Path(
        "/var/lib/aelev-status" if role == "status-publisher" else "/var/lib/delivery"
    )
    database = sqlite3.connect(directory / "fixture.sqlite")
    database.execute("PRAGMA journal_mode=WAL")
    database.execute("PRAGMA synchronous=FULL")
    database.execute("CREATE TABLE pending(sequence INTEGER PRIMARY KEY,payload BLOB)")
    database.execute("INSERT INTO pending VALUES(7,?)", (b"immutable-pending",))
    database.commit()
Path("/tmp/fixture-ready").touch()
stopped.wait()
if database is not None:
    database.close()
