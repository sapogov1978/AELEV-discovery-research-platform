"""Discovery Scope domain validation tests."""

import pytest

from discovery_scope.domain import (
    list_digest,
    normalize_site,
    normalize_sites,
    origin_url,
    target_id,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Example.COM", "https://example.com/"),
        ("https://Example.COM:443/", "https://example.com/"),
        ("http://пример.рф/", "http://xn--e1afmkfd.xn--p1ai/"),
        ("https://T.ME/world_economics_news", "https://t.me/world_economics_news"),
    ],
)
def test_normalizes_public_origins(raw: str, expected: str) -> None:
    assert normalize_site(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "https://user@example.com/",
        "https://example.com/?query=yes",
        "http://127.0.0.1/",
        "https://[::1]/",
        "localhost",
    ],
)
def test_rejects_unsafe_or_non_domain_addresses(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_site(raw)


def test_list_is_deduplicated_sorted_and_digest_is_stable() -> None:
    sites = normalize_sites(["b.example", "a.example", "B.EXAMPLE"])
    assert sites == ("https://a.example/", "https://b.example/")
    reordered = normalize_sites(["B.EXAMPLE", "a.example", "b.example"])
    assert list_digest(sites) == list_digest(reordered)


def test_exact_targets_on_shared_origin_have_distinct_identity() -> None:
    first = normalize_site("https://t.me/students_drunk_parties")
    second = normalize_site("https://t.me/world_economics_news")
    assert origin_url(first) == origin_url(second) == "https://t.me/"
    assert target_id(first) != target_id(second)
