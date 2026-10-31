from __future__ import annotations

import gzip
from pathlib import Path

from zone_ingestion.domain import (
    delta_batches,
    inspect_normalized_revision,
    iter_revision_delta,
    normalize_zone_file,
)
from zone_ingestion.service import gzip_normalized_artifact


def _zone(path: Path, content: str) -> None:
    with gzip.open(path, "wt", encoding="ascii") as stream:
        stream.write(content)


def test_normalization_keeps_only_direct_delegations_and_is_deterministic(
    tmp_path: Path,
) -> None:
    source = tmp_path / "com.zone.gz"
    output = tmp_path / "com.tsv"
    _zone(
        source,
        """$ORIGIN COM.
COM. 3600 IN SOA ns.example. hostmaster.example. 1 2 3 4 5
EXAMPLE 172800 IN NS NS2.EXAMPLE.NET.
example IN NS ns1.example.net.
deep.example IN NS ns3.example.net.
SECOND.COM. NS ns.second.net.
  IN NS ns2.second.net.
""",
    )

    revision = normalize_zone_file(
        source, output, zone_name="com", gzip_encoded=True, chunk_records=2
    )

    assert output.read_text() == (
        "example.com\tns1.example.net,ns2.example.net\n"
        "second.com\tns.second.net,ns2.second.net\n"
    )
    assert revision.delegation_count == 2
    assert revision.nameserver_record_count == 4
    assert revision.digest.startswith("sha256:")

    resumed = inspect_normalized_revision(output)
    assert resumed.digest == revision.digest
    assert resumed.delegation_count == revision.delegation_count
    assert resumed.nameserver_record_count == revision.nameserver_record_count


def test_diff_reports_add_remove_change_and_reintroduction(tmp_path: Path) -> None:
    previous = tmp_path / "previous.tsv"
    current = tmp_path / "current.tsv"
    previous.write_text("gone.com\tns.old\nkept.com\tns.one\n", encoding="ascii")
    current.write_text("back.com\tns.back\nkept.com\tns.two\n", encoding="ascii")

    changes = list(
        iter_revision_delta(
            previous,
            current,
            was_removed=lambda domain: domain == "back.com",
        )
    )

    assert [(item.domain_name, item.operation) for item in changes] == [
        ("back.com", "REINTRODUCED"),
        ("gone.com", "REMOVED"),
        ("kept.com", "NAMESERVERS_CHANGED"),
    ]


def test_batches_mark_only_last_non_empty_batch() -> None:
    from zone_ingestion.domain import DelegationDelta

    changes = iter(
        DelegationDelta(f"{index}.com", "ADDED", (), ("ns",)) for index in range(5)
    )
    batches = list(delta_batches(changes, batch_size=2))

    assert [(index, len(items), last) for index, items, last in batches] == [
        (0, 2, False),
        (1, 2, False),
        (2, 1, True),
    ]


def test_normalized_artifact_gzip_is_deterministic(tmp_path: Path) -> None:
    source = tmp_path / "revision.tsv"
    first = tmp_path / "first.tsv.gz"
    second = tmp_path / "second.tsv.gz"
    payload = b"example.com\tns1.example.net,ns2.example.net\n"
    source.write_bytes(payload)

    first_digest = gzip_normalized_artifact(source, first)
    second_digest = gzip_normalized_artifact(source, second)

    assert first_digest == second_digest
    assert first.read_bytes() == second.read_bytes()
    with gzip.open(first, "rb") as stream:
        assert stream.read() == payload
