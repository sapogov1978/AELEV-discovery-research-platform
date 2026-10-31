"""Byte-complete archive of a quiesced own technical volume, including WAL."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import os
import re
import stat
import sys
import tarfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any, cast

from .installation_files import atomic
from .installation_journal import Journal, load, reason
from .installation_state import ROLES
from .json_codec import encode

SOURCE = Path("/var/lib/aelev-state-source")
ROOT = Path("/var/lib/aelev-state-backup")
MAX_FILES = 100000
MAX_BYTES = 128 * 1024**3
BLOCK = 1024**2


def check_deadline(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise ValueError("ASC_INSTALL_STATE_ARCHIVE_DEADLINE")


def checksum(stream: IO[bytes], deadline: float) -> str:
    sha = hashlib.sha256()
    while True:
        check_deadline(deadline)
        block = stream.read(BLOCK)
        if not block:
            return sha.hexdigest()
        sha.update(block)


class DeadlineReader(io.BufferedReader):
    """Tarfile's copy loop must observe the same finite operation deadline."""

    def __init__(self, descriptor: int, deadline: float) -> None:
        super().__init__(io.FileIO(descriptor, "rb", closefd=True))
        self.deadline = deadline

    def read(self, size: int | None = -1, /) -> bytes:
        check_deadline(self.deadline)
        return super().read(BLOCK if size is None or size < 0 else min(size, BLOCK))


def entries(root: Path, deadline: float) -> Iterator[tuple[Path, dict[str, Any]]]:
    """Include empty directories and metadata; never follow a link or special file."""
    if not root.is_dir() or any(p.is_symlink() for p in (root, *root.parents)):
        raise ValueError("ASC_INSTALL_STATE_ARCHIVE_TREE_INVALID")
    pending = [root]
    count, total = 0, 0
    while pending:
        check_deadline(deadline)
        path = pending.pop()
        before = path.stat(follow_symlinks=False)
        directory = stat.S_ISDIR(before.st_mode)
        if (
            not (directory or stat.S_ISREG(before.st_mode))
            or not directory
            and before.st_nlink != 1
            or before.st_dev != root.stat().st_dev
        ):
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_TREE_INVALID")
        count += 1
        total += 0 if directory else before.st_size
        if count > MAX_FILES or total > MAX_BYTES:
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_CAPACITY_EXCEEDED")
        value: dict[str, Any] = {
            "name": path.relative_to(root).as_posix(),
            "kind": "directory" if directory else "file",
            "uid": before.st_uid,
            "gid": before.st_gid,
            "mode": stat.S_IMODE(before.st_mode),
            "mtime_ns": before.st_mtime_ns,
            "bytes": 0 if directory else before.st_size,
        }
        if directory:
            pending.extend(sorted(path.iterdir(), reverse=True))
        else:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, "rb") as stream:
                opened = os.fstat(stream.fileno())
                value["sha256"] = checksum(stream, deadline)
                after = os.fstat(stream.fileno())
            current = path.stat(follow_symlinks=False)
            if any(
                getattr(before, field) != getattr(other, field)
                for other in (opened, after, current)
                for field in (
                    "st_dev",
                    "st_ino",
                    "st_mode",
                    "st_nlink",
                    "st_uid",
                    "st_gid",
                    "st_size",
                    "st_mtime_ns",
                    "st_ctime_ns",
                )
            ):
                raise ValueError("ASC_INSTALL_STATE_ARCHIVE_SOURCE_CHANGED")
        yield path, value


def tree(root: Path, deadline: float) -> dict[str, Any]:
    sha, count, total = hashlib.sha256(), 0, 0
    for _, value in entries(root, deadline):
        sha.update(encode(value) + b"\n")
        count += 1
        total += value["bytes"]
    return {"entries": count, "bytes": total, "sha256": sha.hexdigest()}


def archive_tree(path: Path, deadline: float) -> dict[str, Any]:
    """Read all archived bytes, not just a tar listing or a successful file write."""
    sha, count, total = hashlib.sha256(), 0, 0
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as raw, tarfile.open(
        fileobj=raw, mode="r|"
    ) as archive:
        if not stat.S_ISREG(os.fstat(raw.fileno()).st_mode):
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_FILE_INVALID")
        for item in archive:
            check_deadline(deadline)
            count += 1
            total += item.size
            if (
                not (item.isdir() or item.isfile())
                or count > MAX_FILES
                or total > MAX_BYTES
                or not {"AELEV.mtime_ns", "mtime"} <= set(item.pax_headers)
                or not set(item.pax_headers) <= {"AELEV.mtime_ns", "mtime", "path"}
                or item.name.startswith("/")
                or ".." in item.name.split("/")
            ):
                raise ValueError("ASC_INSTALL_STATE_ARCHIVE_FILE_INVALID")
            value: dict[str, Any] = {
                "name": item.name,
                "kind": "directory" if item.isdir() else "file",
                "uid": item.uid,
                "gid": item.gid,
                "mode": item.mode,
                "mtime_ns": int(item.pax_headers["AELEV.mtime_ns"]),
                "bytes": item.size,
            }
            if item.isfile():
                stream = archive.extractfile(item)
                if stream is None:
                    raise ValueError("ASC_INSTALL_STATE_ARCHIVE_FILE_INVALID")
                with stream:
                    value["sha256"] = checksum(stream, deadline)
            sha.update(encode(value) + b"\n")
    return {"entries": count, "bytes": total, "sha256": sha.hexdigest()}


def archive_proof(path: Path, deadline: float) -> dict[str, Any]:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_FILE_INVALID")
        sha = checksum(stream, deadline)
        if os.fstat(stream.fileno()) != info:
            # atime can change on a read; it is not part of the identity below.
            after = os.fstat(stream.fileno())
            if any(
                getattr(info, k) != getattr(after, k)
                for k in (
                    "st_dev",
                    "st_ino",
                    "st_mode",
                    "st_nlink",
                    "st_uid",
                    "st_gid",
                    "st_size",
                    "st_mtime_ns",
                    "st_ctime_ns",
                )
            ):
                raise ValueError("ASC_INSTALL_STATE_ARCHIVE_FILE_CHANGED")
        current = path.stat(follow_symlinks=False)
        if any(
            getattr(info, k) != getattr(current, k)
            for k in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        ):
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_FILE_CHANGED")
    return {"file": path.name, "bytes": info.st_size, "sha256": sha}


class Snapshot:
    """One stopped generation, at most three attempts; retain every partial file."""

    def __init__(self, source: Path, journal: Journal, *, deadline: float) -> None:
        self.source, self.journal, self.deadline = source, journal, deadline
        self.report = journal.root / "state-backup.json"

    def result(self, path: Path, expected: dict[str, Any]) -> dict[str, Any]:
        if archive_tree(path, self.deadline) != expected:
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_CONTENT_MISMATCH")
        return {
            "owner": "advance-screening",
            "schema_version": 1,
            "installation_id": self.journal.binding["installation_id"],
            "generation_sha256": self.journal.binding["plan_digest"],
            "archive": archive_proof(path, self.deadline),
            "source": expected,
            "runtime_switched": False,
        }

    def verified(self) -> bool:
        if not self.report.exists() and not self.report.is_symlink():
            return False
        value = load(self.report, 4096)
        if not isinstance(value, dict):
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_REPORT_CHANGED")
        value = cast(dict[str, Any], value)
        if not isinstance(value.get("archive"), dict) or value["archive"].get(
            "file"
        ) not in {"snapshot-1.tar", "snapshot-2.tar", "snapshot-3.tar"}:
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_REPORT_CHANGED")
        expected = tree(self.source, self.deadline)
        return encode(value) == encode(
            self.result(self.journal.root / value["archive"]["file"], expected)
        )

    def verified_archive(self, expected: dict[str, Any]) -> dict[str, Any]:
        """Recheck the frozen archive without mounting or reading its live writer."""
        if load(self.journal.root / "deployment-binding.json") != self.journal.binding:
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_REPORT_CHANGED")
        records = self.journal.replay()
        latest = next(
            (row for row in reversed(records) if row["phase"] == "migrate"), None
        )
        value = load(self.report, 4096)
        if not isinstance(value, dict):
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_REPORT_CHANGED")
        value = cast(dict[str, Any], value)
        if (
            latest is None
            or latest["result"] != "COMPLETE"
            or value != expected
            or not isinstance(value.get("archive"), dict)
            or value["archive"].get("file")
            not in {"snapshot-1.tar", "snapshot-2.tar", "snapshot-3.tar"}
            or not isinstance(value.get("source"), dict)
        ):
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_REPORT_CHANGED")
        if encode(value) != encode(
            self.result(self.journal.root / value["archive"]["file"], value["source"])
        ):
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_CONTENT_MISMATCH")
        return value

    def apply(self, operation: str) -> None:
        del operation
        attempt = sum(
            row["phase"] == "migrate" and row["result"] == "INTENT"
            for row in self.journal.records
        )
        if attempt not in {1, 2, 3}:
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_ATTEMPTS_EXHAUSTED")
        expected = tree(self.source, self.deadline)
        path = self.journal.root / f"snapshot-{attempt}.tar"
        descriptor = os.open(
            path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(descriptor, "wb") as output:
            with tarfile.open(
                fileobj=output, mode="w|", format=tarfile.PAX_FORMAT
            ) as arc:
                for source, value in entries(self.source, self.deadline):
                    member = tarfile.TarInfo(value["name"])
                    member.uid, member.gid, member.mode = (
                        value["uid"],
                        value["gid"],
                        value["mode"],
                    )
                    seconds, nanoseconds = divmod(value["mtime_ns"], 10**9)
                    member.mtime = seconds
                    member.pax_headers = {
                        "AELEV.mtime_ns": str(value["mtime_ns"]),
                        "mtime": f"{seconds}.{nanoseconds:09d}",
                    }
                    if value["kind"] == "directory":
                        member.type = tarfile.DIRTYPE
                        arc.addfile(member)
                    else:
                        member.size = value["bytes"]
                        fd = os.open(
                            source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                        )
                        with DeadlineReader(fd, self.deadline) as stream:
                            arc.addfile(member, stream)
            output.flush()
            os.fsync(output.fileno())
        if tree(self.source, self.deadline) != expected:
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_SOURCE_CHANGED")
        result = self.result(path, expected)
        if self.report.exists() or self.report.is_symlink():
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_REPORT_CHANGED")
        atomic(self.report, encode(result))

    def run(self) -> dict[str, Any]:
        with self.journal.exclusive():
            attempts = sum(
                row["phase"] == "migrate" and row["result"] == "INTENT"
                for row in self.journal.records
            )
            if attempts >= 3 and not self.verified():
                raise ValueError("ASC_INSTALL_STATE_ARCHIVE_ATTEMPTS_EXHAUSTED")
            self.journal.perform(
                "migrate", apply=self.apply, verify=self.verified, repeat_safe=True
            )
        return load(self.report, 4096)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-role", choices=sorted(ROLES), required=True)
    parser.add_argument("--source-generation", required=True)
    parser.add_argument("--installation-id", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--daemon-id", required=True)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    try:
        if (
            re.fullmatch(r"[a-f0-9]{64}", args.source_generation) is None
            or not os.statvfs(ROOT if args.verify_only else SOURCE).f_flag
            & os.ST_RDONLY
        ):
            raise ValueError("ASC_INSTALL_STATE_ARCHIVE_SCOPE_INVALID")
        journal = Journal(
            ROOT / args.source_role / args.source_generation,
            installation_id=args.installation_id,
            role="control",
            project=args.project,
            daemon_id=args.daemon_id,
            public_plan={
                "owner": "advance-screening",
                "schema_version": 1,
                "source_role": args.source_role,
                "source_generation": args.source_generation,
            },
            read_only=args.verify_only,
        )
        snapshot = Snapshot(SOURCE, journal, deadline=time.monotonic() + 600)
        if args.verify_only:
            raw = sys.stdin.buffer.read(4097)
            if len(raw) > 4096:
                raise ValueError("ASC_INSTALL_STATE_ARCHIVE_REPORT_CHANGED")
            expected = json.loads(raw)
            if not isinstance(expected, dict):
                raise ValueError("ASC_INSTALL_STATE_ARCHIVE_REPORT_CHANGED")
            value = snapshot.verified_archive(cast(dict[str, Any], expected))
        else:
            value = snapshot.run()
        sys.stdout.buffer.write(encode(value) + b"\n")
    except (OSError, ValueError, TypeError, KeyError, tarfile.TarError) as error:
        logging.getLogger(__name__).error(json.dumps({"code": reason(error)}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
