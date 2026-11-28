from __future__ import annotations

import gzip
import os
import subprocess
import sys
from pathlib import Path

import pytest

import zone_ingestion.domain as domain_module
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


@pytest.mark.parametrize(
    "other_record",
    [
        "697ar6hg06idbi51oaud7thk24kluiqq 900 IN NSEC3 "
        "1 1 0 - UCMPRNKKMV0460VIPF497UHTCE4H8M85 "
        "NS SOA RRSIG DNSKEY NSEC3PARAM TYPE65534",
        "ucmprnkkmv0460vipf497uhtce4h8m85 900 IN NSEC3 "
        "1 1 0 - VU8BPNMS0GHRDFCSQS07N14HLETT321A NS DS RRSIG",
        "signed 900 IN RRSIG NS 13 2 900 20261206044429 "
        "20261122034948 63267 test. c2lnbmF0dXJl",
        "signed 900 IN RRSIG NSEC3 13 2 900 20261206044429 "
        "20261122034948 63267 test. c2lnbmF0dXJl",
        'note IN TXT "text NS fake.example."',
        'note IN TXT "quoted \\" ; NS fake.example. ( )"',
        "; comment NS fake.example.",
    ],
)
def test_ns_in_other_record_data_is_not_a_delegation(
    tmp_path: Path, other_record: str
) -> None:
    source, output = tmp_path / "test.zone", tmp_path / "test.tsv"
    source.write_text(
        "$ORIGIN test.\n" + other_record + "\nreal IN NS ns.example.\n",
        encoding="ascii",
    )

    revision = normalize_zone_file(source, output, zone_name="test", gzip_encoded=False)

    assert output.read_text() == "real.test\tns.example\n"
    assert revision.delegation_count == revision.nameserver_record_count == 1
    assert revision.rejected_record_count == 0


def test_multiline_records_do_not_reinterpret_rdata_as_an_inherited_ns(
    tmp_path: Path,
) -> None:
    source, output = tmp_path / "test.zone", tmp_path / "test.tsv"
    source.write_text(
        "$ORIGIN test.\n"
        "hash 900 IN NSEC3 1 1 0 - NEXT (\n"
        "  NS DS\n"
        ")\n"
        'ignored IN TXT ( "literal ; NS fake.example. \\" ( )"\n'
        '  "continued NS also-fake.example." )\n'
        "real 1h IN NS (\n"
        "  ns1.example. ; NS not-a-record.example.\n"
        ")\n"
        "  IN 30m NS ns2.example.\n",
        encoding="ascii",
    )

    revision = normalize_zone_file(source, output, zone_name="test", gzip_encoded=False)

    assert output.read_text() == "real.test\tns1.example,ns2.example\n"
    assert revision.delegation_count == 1
    assert revision.nameserver_record_count == 2
    assert revision.rejected_record_count == 0


@pytest.mark.parametrize(
    "header", ["", "3600", "IN", "3600 IN", "IN 3600", "1h IN", "in 1h30m"]
)
def test_ns_header_and_inherited_owner_survive_ignored_records(
    tmp_path: Path, header: str
) -> None:
    source, output = tmp_path / "test.zone", tmp_path / "test.tsv"
    source.write_text(
        "$ORIGIN test.\n"
        f"real {header} nS ns1.example.\n"
        'other IN TXT "ignored NS fake.example."\n'
        "  3600 IN NS ns2.example.\n"
        "697ar6hg06idbi51oaud7thk24kluiqq IN NS ns3.example.\n",
        encoding="ascii",
    )

    revision = normalize_zone_file(source, output, zone_name="test", gzip_encoded=False)

    assert output.read_text() == (
        "697ar6hg06idbi51oaud7thk24kluiqq.test\tns3.example\n"
        "other.test\tns2.example\nreal.test\tns1.example\n"
    )
    assert revision.delegation_count == revision.nameserver_record_count == 3
    assert revision.rejected_record_count == 0


def test_only_malformed_actual_ns_records_count_as_rejected(tmp_path: Path) -> None:
    source, output = tmp_path / "test.zone", tmp_path / "test.tsv"
    source.write_text(
        "$ORIGIN test.\n"
        "hash IN NSEC3 1 1 0 - NEXT NS DS\n"
        "broken IN NS\n"
        "real IN NS ns.example. ; trailing NS is a comment\n",
        encoding="ascii",
    )

    revision = normalize_zone_file(source, output, zone_name="test", gzip_encoded=False)

    assert output.read_text() == "real.test\tns.example\n"
    assert revision.rejected_record_count == 1


def test_checkpoint_runs_inside_a_multiline_non_ns_record(tmp_path: Path) -> None:
    source, output = tmp_path / "test.zone", tmp_path / "test.tsv"
    source.write_text(
        "$ORIGIN test.\nhash IN NSEC3 1 1 0 - NEXT (\n"
        + "; ignored NS fake.example.\n" * 100_000
        + "  NS DS\n)\nreal IN NS ns.example.\n",
        encoding="ascii",
    )
    checkpoints: list[bool] = []

    normalize_zone_file(
        source,
        output,
        zone_name="test",
        gzip_encoded=False,
        checkpoint=lambda: checkpoints.append(True),
    )

    assert output.read_text() == "real.test\tns.example\n"
    assert len(checkpoints) == 2


@pytest.mark.parametrize("unfinished", ['hash IN TXT "unfinished', "hash IN NSEC3 ("])
def test_unfinished_record_cannot_publish_a_partial_snapshot(
    tmp_path: Path, unfinished: str
) -> None:
    source, output = tmp_path / "test.zone", tmp_path / "test.tsv"
    source.write_text(
        "$ORIGIN test.\nreal IN NS ns.example.\n" + unfinished + "\n",
        encoding="ascii",
    )

    with pytest.raises(ValueError, match="Unterminated DNS master record"):
        normalize_zone_file(
            source, output, zone_name="test", gzip_encoded=False, chunk_records=1
        )

    assert not output.exists()


def test_long_malformed_header_does_not_stall_normalization(tmp_path: Path) -> None:
    source, output = tmp_path / "test.zone", tmp_path / "test.tsv"
    source.write_text(
        "$ORIGIN test.\nignored "
        + "9" * 100_000
        + "X IN NS fake.example.\nreal IN NS ns.example.\n",
        encoding="ascii",
    )
    script = (
        "from pathlib import Path; import sys; "
        "from zone_ingestion.domain import normalize_zone_file; "
        "normalize_zone_file(Path(sys.argv[1]),Path(sys.argv[2]),"
        "zone_name='test',gzip_encoded=False)"
    )
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(Path(domain_module.__file__).resolve().parents[1])

    result = subprocess.run(
        [sys.executable, "-B", "-c", script, str(source), str(output)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert output.read_text() == "real.test\tns.example\n"
