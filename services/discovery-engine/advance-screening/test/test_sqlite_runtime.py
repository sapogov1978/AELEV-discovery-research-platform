"""Keep the embedded journal library pinned without replacing Python or Debian."""

from __future__ import annotations

import sqlite3
from pathlib import Path


def test_embedded_sqlite_is_built_from_verified_owner_source() -> None:
    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    assert "FROM python-bookworm AS sqlite-builder" in dockerfile
    assert (
        "ADD --checksum=sha256:"
        "0e9483900e92cd5de8fd48d16bf9200145a61f7fd5be542a5ac81d8a9516eb9c "
        "https://sqlite.org/2026/sqlite-autoconf-3530400.tar.gz"
    ) in dockerfile
    assert (
        "67f423e9ebbbdc473cbc4772c872ee6b89f31fde4ed0279a5c25d5f65c043a16"
    ) in dockerfile
    assert "COPY --from=sqlite-builder /sqlite /opt/aelev/sqlite" in dockerfile
    assert "LD_LIBRARY_PATH=/opt/aelev/sqlite" in dockerfile
    assert 'assert sqlite3.sqlite_version == "3.53.4"' in dockerfile
    assert "-DSQLITE_THREADSAFE=1" in dockerfile
    assert (
        "gcc"
        not in dockerfile.split("FROM base AS runtime", 1)[1].split(
            "FROM runtime AS installer", 1
        )[0]
    )


def test_full_wal_commit_survives_reopen_and_verified_backup(tmp_path: Path) -> None:
    source = tmp_path / "publisher.sqlite"
    with sqlite3.connect(source) as connection:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        connection.execute("PRAGMA synchronous=FULL")
        assert connection.execute("PRAGMA synchronous").fetchone() == (2,)
        connection.execute(
            "CREATE TABLE journal (module TEXT, sequence INTEGER, pending BLOB)"
        )
        connection.execute(
            "INSERT INTO journal VALUES (?, ?, ?)", ("own-module", 41, b"pending")
        )
        connection.commit()
        with sqlite3.connect(tmp_path / "backup.sqlite") as backup:
            connection.backup(backup)
            assert backup.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            assert backup.execute("SELECT * FROM journal").fetchall() == [
                ("own-module", 41, b"pending")
            ]
    with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as reopened:
        assert reopened.execute("SELECT * FROM journal").fetchall() == [
            ("own-module", 41, b"pending")
        ]


def test_native_capsule_sources_belong_to_the_test_executor() -> None:
    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    test_stage = dockerfile.split("FROM base AS test", 1)[1]
    assert "COPY --chown=10001:10001 src ./src" in test_stage
    assert "COPY --chown=10001:10001 host-runtime ./host-runtime" in test_stage
    runtime_stage = dockerfile.split("FROM base AS runtime", 1)[1].split(
        "FROM runtime AS installer", 1
    )[0]
    assert "COPY src ./src" in runtime_stage
