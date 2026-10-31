"""Opt-in image proof: synthetic WAL restore, then read-only live-writer refusal."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from advance_screening import installation_docker
from advance_screening.installation_journal import Journal, load
from advance_screening.installation_state import quiesced
from advance_screening.installation_state_archive import Snapshot, tree


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path)
    parser.add_argument("--daemon-id")
    args = parser.parse_args()
    if sys.platform != "linux":
        raise RuntimeError("Linux image proof only")
    with tempfile.TemporaryDirectory(prefix="asc-state-fixture-") as temporary:
        root = Path(temporary)
        source = root / "source"
        source.mkdir()
        (source / "empty").mkdir()
        database = source / "fixture.sqlite"
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import sqlite3,os,sys; c=sqlite3.connect(sys.argv[1]); "
                "c.execute('PRAGMA journal_mode=WAL'); "
                "c.execute('PRAGMA synchronous=FULL'); "
                "c.execute('CREATE TABLE pending(sequence INTEGER PRIMARY KEY,"
                "payload BLOB)'); c.execute('INSERT INTO pending VALUES(7,?)',"
                '(b"immutable-pending",)); c.commit(); os._exit(0)',
                str(database),
            ],
            check=True,
            timeout=30,
        )
        if not Path(str(database) + "-wal").is_file():
            raise RuntimeError("WAL fixture missing")
        journal = Journal(
            root / "target",
            installation_id="75c2e784-dccd-47af-aeb7-cf5f8c627f65",
            project="state-fixture",
            role="control",
            daemon_id="fixture",
            public_plan={
                "owner": "advance-screening",
                "schema_version": 1,
                "fixture": True,
            },
        )
        before = tree(source, time.monotonic() + 30)
        first = Snapshot(source, journal, deadline=time.monotonic() + 30).run()
        if Snapshot(source, journal, deadline=time.monotonic() + 30).run() != first:
            raise RuntimeError("Repeat changed")
        restored = root / "restore"
        restored.mkdir()
        with tarfile.open(journal.root / first["archive"]["file"]) as archive:
            archive.extractall(restored, filter="data")
        with sqlite3.connect(restored / "fixture.sqlite") as connection:
            if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError("Integrity failure")
            if connection.execute("SELECT * FROM pending").fetchall() != [
                (7, b"immutable-pending")
            ]:
                raise RuntimeError("WAL data missing")
        if tree(source, time.monotonic() + 30) != before:
            raise RuntimeError("Source changed")
    calls = 0
    refusal = None
    if args.inventory is not None:

        def read_only(arguments: Sequence[str], payload: bytes | None) -> bytes:
            nonlocal calls
            args = list(arguments)
            if payload is not None or not (
                args[0] == "info"
                or args[:2] in (["volume", "inspect"], ["container", "inspect"])
                or args[:3] == ["ps", "--all", "--no-trunc"]
            ):
                raise RuntimeError("Mutating Docker command forbidden")
            calls += 1
            return installation_docker.execute(args, None)

        inventory = load(args.inventory, 65536)
        docker = installation_docker.Docker(
            inventory["source_project"],
            inventory["installation_id"],
            args.daemon_id,
            executor=read_only,
        )
        try:
            quiesced(docker, inventory)
        except ValueError as error:
            refusal = str(error)
        if refusal != "ASC_INSTALL_INVENTORY_RUNTIME_UNSAFE":
            raise RuntimeError("Running writer refusal not confirmed")
    import advance_screening

    package = Path(advance_screening.__file__).parent
    modules = [
        "installation_inventory",
        "installation_state",
        "installation_docker",
        "installation_state_archive",
        "installation_state_backup",
    ]
    result: dict[str, Any] = {
        "code": "ASC_INSTALL_STATE_ARCHIVE_IMAGE_VERIFIED",
        "synthetic_wal_restored": True,
        "repeat_without_new_attempt": True,
        "source_unchanged": True,
        "live_writer_refusal": refusal,
        "read_only_docker_calls": calls,
        "working_storage_read": False,
        "working_runtime_changed": False,
        "queue_resumed": False,
        "source_hashes": {
            name: hashlib.sha256((package / (name + ".py")).read_bytes()).hexdigest()
            for name in modules
        },
        "uid": os.getuid(),
    }
    sys.stdout.write(json.dumps(result) + "\n")


if __name__ == "__main__":
    main()
