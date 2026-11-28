"""Streaming normalization and revision comparison for DNS zone files."""

from __future__ import annotations

import gzip
import hashlib
import heapq
import json
import os
import re
import tempfile
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

_MASTER_SYNTAX = re.compile(r'[();"\\]')
_TTL = re.compile(r"[0-9]+(?:[WDHMS][0-9]+)*[WDHMS]?", re.IGNORECASE | re.ASCII)
_CLASSES = frozenset({"IN", "CH", "HS", "CS"})
# A DNS RR has at most 65535 wire-data bytes. Allow ample presentation/escape
# overhead while bounding an unfinished quoted or parenthesized record.
_MAX_MASTER_RECORD = 1_048_576


@dataclass(frozen=True, slots=True)
class NormalizedRevision:
    path: Path
    digest: str
    delegation_count: int
    nameserver_record_count: int
    rejected_record_count: int


@dataclass(frozen=True, slots=True)
class DelegationDelta:
    domain_name: str
    operation: str
    previous_nameservers: tuple[str, ...]
    nameservers: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "domain_name": self.domain_name,
            "operation": self.operation,
            "previous_nameservers": list(self.previous_nameservers),
            "nameservers": list(self.nameservers),
        }


def normalize_zone_file(
    source: Path,
    destination: Path,
    *,
    zone_name: str,
    gzip_encoded: bool,
    chunk_records: int = 500_000,
    checkpoint: Callable[[], None] | None = None,
    work_owner: str | None = None,
) -> NormalizedRevision:
    """Create a deterministic sorted direct-delegation snapshot without RAM loading."""
    if chunk_records < 1:
        raise ValueError("chunk_records must be positive")
    zone = _dns_name(zone_name)
    destination.parent.mkdir(parents=True, exist_ok=True)
    prefix = (
        "zone-normalize-" if work_owner is None else f"zone-normalize-{work_owner}-"
    )
    chunk_dir = Path(tempfile.mkdtemp(prefix=prefix, dir=destination.parent))
    chunks: list[Path] = []
    rejected = 0
    records: list[str] = []
    opener: Callable[..., TextIO] = gzip.open if gzip_encoded else open
    try:
        with opener(
            source, "rt", encoding="utf-8", errors="strict", newline=""
        ) as stream:
            origin = zone
            previous_owner: str | None = None
            for raw_line in _logical_records(stream, checkpoint=checkpoint):
                parsed, origin, previous_owner = _parse_ns_record(
                    raw_line, origin=origin, previous_owner=previous_owner
                )
                if parsed is None:
                    if _looks_like_ns_record(raw_line):
                        rejected += 1
                    continue
                owner, nameserver = parsed
                if _is_direct_delegation(owner, zone):
                    records.append(f"{owner}\t{nameserver}\n")
                    if len(records) >= chunk_records:
                        chunks.append(_write_chunk(chunk_dir, len(chunks), records))
                        records.clear()
            if records:
                chunks.append(_write_chunk(chunk_dir, len(chunks), records))
        if checkpoint is not None:
            checkpoint()

        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{destination.name}.", dir=destination.parent
        )
        os.close(fd)
        temporary = Path(temporary_name)
        delegation_count = 0
        nameserver_count = 0
        digest = hashlib.sha256()
        try:
            with temporary.open("wb") as output:
                current_domain: str | None = None
                nameservers: list[str] = []
                for record in _merge_chunks(chunks):
                    domain, nameserver = record.rstrip("\n").split("\t", 1)
                    if domain != current_domain and current_domain is not None:
                        encoded = _snapshot_line(current_domain, nameservers)
                        output.write(encoded)
                        digest.update(encoded)
                        delegation_count += 1
                        nameserver_count += len(nameservers)
                        nameservers = []
                        if checkpoint is not None and delegation_count % 100_000 == 0:
                            checkpoint()
                    current_domain = domain
                    if not nameservers or nameservers[-1] != nameserver:
                        nameservers.append(nameserver)
                if current_domain is not None:
                    encoded = _snapshot_line(current_domain, nameservers)
                    output.write(encoded)
                    digest.update(encoded)
                    delegation_count += 1
                    nameserver_count += len(nameservers)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        return NormalizedRevision(
            destination,
            f"sha256:{digest.hexdigest()}",
            delegation_count,
            nameserver_count,
            rejected,
        )
    finally:
        for chunk in chunks:
            chunk.unlink(missing_ok=True)
        chunk_dir.rmdir()


def iter_revision(
    path: Path, *, validate_records: bool = True
) -> Iterator[tuple[str, tuple[str, ...]]]:
    with path.open("rt", encoding="ascii", newline="") as stream:
        previous = ""
        for line in stream:
            domain, separator, raw_nameservers = line.rstrip("\n").partition("\t")
            if validate_records and (not separator or domain <= previous):
                raise ValueError("normalized revision is not strictly sorted")
            nameservers = tuple(raw_nameservers.split(","))
            if validate_records and (
                not nameservers or tuple(sorted(set(nameservers))) != nameservers
            ):
                raise ValueError("normalized revision nameservers are invalid")
            previous = domain
            yield domain, nameservers


def inspect_normalized_revision(path: Path) -> NormalizedRevision:
    """Validate and count an existing normalized revision in one streaming pass."""
    digest = hashlib.sha256()
    delegation_count = 0
    nameserver_count = 0
    with path.open("rb") as raw_stream:
        for chunk in iter(lambda: raw_stream.read(1024 * 1024), b""):
            digest.update(chunk)
    for _domain, nameservers in iter_revision(path):
        delegation_count += 1
        nameserver_count += len(nameservers)
    return NormalizedRevision(
        path=path,
        digest=f"sha256:{digest.hexdigest()}",
        delegation_count=delegation_count,
        nameserver_record_count=nameserver_count,
        rejected_record_count=0,
    )


def iter_revision_delta(
    previous_path: Path | None,
    current_path: Path,
    *,
    was_removed: Callable[[str], bool] | None = None,
    validate_records: bool = True,
) -> Iterator[DelegationDelta]:
    previous = (
        iter(())
        if previous_path is None
        else iter_revision(previous_path, validate_records=validate_records)
    )
    current = iter_revision(current_path, validate_records=validate_records)
    old = next(previous, None)
    new = next(current, None)
    while old is not None or new is not None:
        if old is None or (new is not None and new[0] < old[0]):
            if new is None:
                raise AssertionError("current revision iterator state is invalid")
            operation = (
                "REINTRODUCED" if was_removed and was_removed(new[0]) else "ADDED"
            )
            yield DelegationDelta(new[0], operation, (), new[1])
            new = next(current, None)
        elif new is None or old[0] < new[0]:
            yield DelegationDelta(old[0], "REMOVED", old[1], ())
            old = next(previous, None)
        else:
            if old[1] != new[1]:
                yield DelegationDelta(new[0], "NAMESERVERS_CHANGED", old[1], new[1])
            old = next(previous, None)
            new = next(current, None)


def delta_batches(
    deltas: Iterator[DelegationDelta], *, batch_size: int
) -> Iterator[tuple[int, tuple[DelegationDelta, ...], bool]]:
    """Yield bounded batches and mark the final non-empty batch."""
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    index = 0
    pending: list[DelegationDelta] = []
    for delta in deltas:
        pending.append(delta)
        if len(pending) == batch_size:
            following = next(deltas, None)
            if following is None:
                yield index, tuple(pending), True
                return
            yield index, tuple(pending), False
            index += 1
            pending = [following]
    if pending:
        yield index, tuple(pending), True


def _write_chunk(directory: Path, index: int, records: list[str]) -> Path:
    path = directory / f"{index:08d}.tsv"
    with path.open("wt", encoding="ascii", newline="") as stream:
        stream.writelines(sorted(set(records)))
    return path


def _merge_chunks(paths: list[Path]) -> Iterator[str]:
    # Bound descriptors independently of zone size. Intermediate runs belong
    # only to this invocation and are removed even when the consumer fails.
    if len(paths) > 32:
        with tempfile.TemporaryDirectory(
            prefix="zone-merge-", dir=paths[0].parent
        ) as directory:
            runs: list[Path] = []
            for index, offset in enumerate(range(0, len(paths), 32)):
                run = Path(directory) / f"{index}.tsv"
                with run.open("wt", encoding="ascii", newline="") as stream:
                    stream.writelines(_merge_chunks(paths[offset : offset + 32]))
                runs.append(run)
            yield from _merge_chunks(runs)
        return
    with ExitStack() as stack:
        streams = [
            stack.enter_context(path.open("rt", encoding="ascii", newline=""))
            for path in paths
        ]
        previous: str | None = None
        for record in heapq.merge(*streams):
            if record != previous:
                yield record
                previous = record


def _snapshot_line(domain: str, nameservers: list[str]) -> bytes:
    if not nameservers:
        raise ValueError("delegation requires at least one nameserver")
    return f"{domain}\t{','.join(nameservers)}\n".encode("ascii")


def _logical_records(
    stream: TextIO, *, checkpoint: Callable[[], None] | None = None
) -> Iterator[str]:
    """Join master-file continuations; comments apply outside quoted strings."""
    parts: list[str] = []
    depth = 0
    quoted = False
    escaped = False
    size = 0
    for line_number, raw_line in enumerate(stream, start=1):
        if checkpoint is not None and line_number % 100_000 == 0:
            checkpoint()
        if not parts and not _MASTER_SYNTAX.search(raw_line):
            if len(raw_line) > _MAX_MASTER_RECORD:
                raise ValueError("DNS master record exceeds the presentation limit")
            yield raw_line.rstrip("\r\n")
            continue
        text: list[str] = []
        for character in raw_line.rstrip("\r\n"):
            if escaped:
                text.append(character)
                escaped = False
            elif character == "\\":
                text.append(character)
                escaped = True
            elif character == '"':
                text.append(character)
                quoted = not quoted
            elif character == ";" and not quoted:
                break
            elif character in "()" and not quoted:
                depth += 1 if character == "(" else -1
                if depth < 0:
                    raise ValueError("Unmatched DNS master record parenthesis")
                text.append(" ")
            else:
                text.append(character)
        part = "".join(text)
        if part.strip():
            if size + len(part) + 1 > _MAX_MASTER_RECORD:
                raise ValueError("DNS master record exceeds the presentation limit")
            parts.append(part)
            size += len(part) + 1
        if not depth and not quoted:
            if parts:
                yield " ".join(parts).rstrip()
            parts = []
            size = 0
            escaped = False
    if depth or quoted or parts:
        raise ValueError("Unterminated DNS master record")


def _record_type_index(tokens: list[str]) -> int:
    """Skip optional TTL/class in either RFC 1035 order, never scan RDATA."""
    position = 0
    ttl_seen = False
    class_seen = False
    for _ in range(2):
        if position >= len(tokens):
            break
        token = tokens[position].upper()
        if not ttl_seen and _TTL.fullmatch(token):
            ttl_seen = True
        elif not class_seen and (
            token in _CLASSES
            or (
                token.startswith("CLASS")
                and token[5:].isascii()
                and token[5:].isdigit()
            )
        ):
            class_seen = True
        else:
            break
        position += 1
    return position


def _parse_ns_record(
    raw_line: str, *, origin: str, previous_owner: str | None
) -> tuple[tuple[str, str] | None, str, str | None]:
    logical_record = raw_line.rstrip()
    if not logical_record:
        return None, origin, previous_owner
    tokens = logical_record.split()
    if tokens[0].upper() == "$ORIGIN":
        if len(tokens) != 2:
            return None, origin, previous_owner
        try:
            return None, _absolute_dns_name(tokens[1], origin), previous_owner
        except ValueError:
            return None, origin, previous_owner
    if tokens[0].startswith("$"):
        return None, origin, previous_owner
    owner_omitted = raw_line[:1].isspace()
    if owner_omitted:
        if previous_owner is None:
            return None, origin, previous_owner
        owner = previous_owner
    else:
        try:
            owner = _absolute_dns_name(tokens.pop(0), origin)
        except ValueError:
            return None, origin, previous_owner
        previous_owner = owner
    ns_index = _record_type_index(tokens)
    if ns_index >= len(tokens) or tokens[ns_index].upper() != "NS":
        return None, origin, previous_owner
    if ns_index + 2 != len(tokens):
        return None, origin, previous_owner
    try:
        nameserver = _absolute_dns_name(tokens[ns_index + 1], origin)
    except ValueError:
        return None, origin, previous_owner
    return (owner, nameserver), origin, previous_owner


def _looks_like_ns_record(line: str) -> bool:
    tokens = line.split()
    if not tokens or tokens[0].startswith("$"):
        return False
    if not line[:1].isspace():
        tokens = tokens[1:]
    position = _record_type_index(tokens)
    return position < len(tokens) and tokens[position].upper() == "NS"


def _absolute_dns_name(value: str, origin: str) -> str:
    if value == "@":
        return origin
    if value.endswith("."):
        return _dns_name(value)
    return _dns_name(f"{value}.{origin}")


def _dns_name(value: str) -> str:
    candidate = value.strip().lower().rstrip(".")
    if not candidate or len(candidate) > 253:
        raise ValueError("invalid DNS name")
    try:
        labels = tuple(
            label.encode("idna").decode("ascii") for label in candidate.split(".")
        )
    except UnicodeError as error:
        raise ValueError("invalid DNS name") from error
    if any(not label or len(label) > 63 for label in labels):
        raise ValueError("invalid DNS name")
    return ".".join(labels)


def _is_direct_delegation(owner: str, zone: str) -> bool:
    suffix = f".{zone}"
    return owner.endswith(suffix) and "." not in owner[: -len(suffix)]


def encode_delta_payload(changes: tuple[DelegationDelta, ...]) -> str:
    """Canonical enough compact JSON for database outbox payload storage."""
    return json.dumps(
        [change.as_dict() for change in changes],
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
