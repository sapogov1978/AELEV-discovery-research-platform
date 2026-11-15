from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from base_screening.page_disposition import detect_page_disposition
from base_screening.policy import ExplorationPolicy
from base_screening.repository import FrontierLease
from base_screening.triage import DomainTriager, Snapshot

_BROKER_SALE = (
    Path(__file__).parent / "fixtures/page-disposition/inline-domain-sale.html"
).read_text(encoding="utf-8")
_BROKER_WITHOUT_NOTICE = _BROKER_SALE.replace(
    "Premium domain · For sale", "Premium domain"
).replace("Expired .test domain for sale", "Domain registration details")


class _Fetcher:
    def __init__(self, content: bytes) -> None:
        self.content = content

    def fetch(self, root_url: str) -> Snapshot:
        return Snapshot(self.content, "text/html", root_url, False)


def test_godaddy_parking_requires_correlated_explicit_evidence() -> None:
    disposition = detect_page_disposition(
        """
        <script>window.LANDER_SYSTEM="PW";</script>
        <script>_trfd.push({ap:"parking"});</script>
        <img src="https://img1.wsimg.com/parking-lander/example.svg">
        """,
        content_type="text/html",
    )

    assert disposition.state == "PARKED_CONFIRMED"
    assert disposition.matched_signatures == (
        "GODADDY_PARKING_FLAG",
        "GODADDY_LANDER_SYSTEM_PW",
        "GODADDY_PARKING_LANDER_RESOURCE",
    )


def test_single_parking_marker_is_not_enough_to_reject() -> None:
    disposition = detect_page_disposition(
        '<script>window.LANDER_SYSTEM="PW";</script>',
        content_type="text/html",
    )

    assert disposition.state == "PARKED_SUSPECTED"


def test_confirmed_parking_skips_policy_localization_and_is_rejected() -> None:
    calls = 0

    def localization(
        _policy: ExplorationPolicy, _language: str
    ) -> Mapping[str, object]:
        nonlocal calls
        calls += 1
        return {}

    html = b"""
        <html><script>window.LANDER_SYSTEM="PW";</script>
        <script>_trfd.push({ap:"parking"});</script>
        <img src="https://img1.wsimg.com/parking-lander/example.svg"></html>
    """
    policy = ExplorationPolicy(
        "policy",
        1,
        {"name": "policy", "default_action": "RECHECK", "rules": []},
    )
    triager = DomainTriager(
        _Fetcher(html),
        lambda: policy,
        lambda _frontier, _digest, _at: {
            "last_change_interval_hours": None,
            "unchanged_for_days": None,
        },
        localization_provider=localization,
    )

    result = triager.triage(
        FrontierLease("frontier", "https://example.test/", "example.test", 0)
    )

    assert result.state == "SKIP"
    assert result.reason_codes == ("TECHNICAL_PARKING_CONFIRMED",)
    assert result.extracted_features["page_disposition"] == "PARKED_CONFIRMED"
    assert result.extracted_features["subject_cascade_status"] == (
        "TECHNICAL_PARKING_CONFIRMED"
    )
    assert calls == 0


def test_triage_does_not_collect_or_enqueue_links() -> None:
    html = b"""
        <html><body>
        <a href="https://external.example/path">External page</a>
        <a href="/internal">Internal page</a>
        </body></html>
    """
    policy = ExplorationPolicy(
        "policy",
        1,
        {"name": "policy", "default_action": "RECHECK", "rules": []},
    )
    triager = DomainTriager(
        _Fetcher(html),
        lambda: policy,
        lambda _frontier, _digest, _at: {
            "last_change_interval_hours": None,
            "unchanged_for_days": None,
        },
    )

    result = triager.triage(
        FrontierLease("frontier", "https://example.test/", "example.test", 0)
    )

    assert not hasattr(result, "observed_hosts")
    assert not hasattr(result, "observed_targets")


# Reduced synthetic template families, not downloaded vendor HTML. Provenance
# and the separately observed cPanel incident are recorded beside the corpus.
_LANDERS = (
    ("sedo-offer", "<h1>This domain is for sale</h1><a>Make an offer</a>"),
    ("afternic-buy-now", "<h1>example.test is for sale</h1><button>Buy now</button>"),
    (
        "afternic-request-price",
        "<h1>This domain may be for sale</h1><button>Request price</button>",
    ),
    ("unbranded-purchase", "<h1>Buy this domain</h1><a>Contact the owner</a>"),
    (
        "unbranded-sale",
        "<title>The domain is available for purchase</title>"
        "<input type=submit value='Make offer'>",
    ),
    ("sale-ru", "<h1>Домен продаётся</h1><a>Купить домен</a>"),
    ("sale-de", "<h1>Diese Domain steht zum Verkauf</h1><a>Jetzt kaufen</a>"),
    ("sale-fr", "<h1>Ce domaine est à vendre</h1><a>Faire une offre</a>"),
    ("sale-es", "<h1>Este dominio está en venta</h1><a>Comprar</a>"),
    ("generic-parking-ads", "<h1>This domain is parked</h1><p>Sponsored links</p>"),
    (
        "generic-parking-owner",
        "<h1>The domain has been parked</h1><p>Registered with Registrar X</p>",
    ),
    ("generic-parking-ru", "<h1>Домен припаркован</h1><p>Владелец домена</p>"),
    ("godaddy-parked-free", "<h1>Parked free</h1><p>Courtesy of GoDaddy</p>"),
    ("namecheap-expired-family", "<h1>This domain has expired</h1><a>Renew now</a>"),
    (
        "wordpress-expired-ads-family",
        "<h1>This domain is expired</h1><p>Sponsored listings</p>"
        "<a>Renew your domain</a>",
    ),
    (
        "generic-expired-ads",
        "<title>Domain registration has expired</title><p>Related searches</p>",
    ),
    ("expired-ru", "<h1>Срок регистрации домена истёк</h1><a>Продлить домен</a>"),
    ("expired-de", "<h1>Diese Domain ist abgelaufen</h1><a>Verlängern</a>"),
    ("expired-fr", "<h1>Ce domaine a expiré</h1><a>Renouveler</a>"),
    ("expired-es", "<h1>Este dominio ha caducado</h1><a>Renovar</a>"),
)
_HOSTING = (
    (
        "cpanel-default",
        "<title>Default Web Site Page</title><h1>Sorry!</h1>"
        "<p>Contact your hosting provider.</p><p>The IP address has changed.</p>"
        "<p>There has been a server misconfiguration.</p>",
    ),
    (
        "cpanel-suspended",
        "<title>Account Suspended</title><p>Contact your hosting provider.</p>",
    ),
    (
        "cpanel-empty-redirect",
        '<META HTTP-EQUIV="refresh" CONTENT="0;URL=/cgi-sys/defaultwebpage.cgi">',
    ),
)
_NEGATIVES = (
    (
        "ordinary-site",
        "<h1>Ministry of Science</h1><p>Scientific reports and datasets.</p>",
    ),
    (
        "sale-article",
        "<article><h1>This domain is for sale</h1><p>A case study.</p>"
        "<a>Make an offer</a></article>",
    ),
    (
        "registrar-site",
        "<h1>Domain parking services</h1><p>Buy domains and renew registrations.</p>",
    ),
    (
        "domain-directory",
        "<h1>Domains for sale</h1><a>Buy now</a><p>Search our catalogue.</p>",
    ),
    (
        "expiry-guide",
        "<h1>What happens if this domain has expired?</h1><p>A help article.</p>",
    ),
    (
        "sale-in-body",
        "<h1>City News</h1><p>This domain is for sale, said a local business.</p>"
        "<a>Make an offer</a>",
    ),
    ("sale-only", "<h1>This domain is for sale</h1>"),
    ("parking-only", "<h1>This domain is parked</h1>"),
    ("ads-only", "<h1>Research reports</h1><p>Sponsored links</p>"),
    ("brand-only", "<p>Powered by cPanel, GoDaddy, Sedo, Namecheap and WordPress.</p>"),
    ("hidden-sale", "<div hidden><h1>This domain is for sale</h1><a>Buy now</a></div>"),
    (
        "css-hidden",
        "<div style='display: none'><h1>This domain is for sale</h1></div>"
        "<a>Buy now</a>",
    ),
    (
        "aria-hidden",
        "<div aria-hidden='true'><h1>This domain is for sale</h1><a>Buy now</a></div>",
    ),
    ("comment-template", "<!-- <h1>This domain is for sale</h1><a>Buy now</a> -->"),
    (
        "code-template",
        "<pre><code><h1>This domain is for sale</h1><a>Buy now</a></code></pre>",
    ),
    (
        "quote-template",
        "<blockquote><h1>This domain is for sale</h1><a>Buy now</a></blockquote>",
    ),
    (
        "javascript-string",
        '<script>const html = "<h1>This domain is for sale</h1>'
        '<a>Buy now</a>";</script>',
    ),
    (
        "comment-provider-pair",
        '<!-- window.LANDER_SYSTEM="PW"; '
        "https://img1.wsimg.com/parking-lander/a.svg -->",
    ),
    (
        "body-provider-pair",
        '<p>window.LANDER_SYSTEM="PW"; https://img1.wsimg.com/parking-lander/a.svg</p>',
    ),
    (
        "cpanel-tutorial",
        "<article><title>Default Web Site Page</title>"
        "<p>Contact your hosting provider. The IP address has changed.</p></article>",
    ),
    (
        "cpanel-title-only",
        "<title>Default Web Site Page</title><p>Company documents</p>",
    ),
    ("normal-refresh", '<meta http-equiv="refresh" content="0;URL=/news">'),
    (
        "cpanel-route-with-content",
        '<meta http-equiv="refresh" content="0;URL=/cgi-sys/defaultwebpage.cgi">'
        "<h1>Scientific reports</h1>",
    ),
    ("unmarked-guide", "<h1>How to buy this domain</h1><a>Buy now</a>"),
    ("unmarked-expiry-guide", "<h1>Why this domain has expired</h1><a>Renew now</a>"),
    ("heading-boundaries", "<h1>This domain</h1><h2>is for sale</h2><a>Buy now</a>"),
    ("deep-markup", "<div>" * 129 + "<h1>This domain is for sale</h1><a>Buy now</a>"),
)


@pytest.mark.parametrize(("_name", "html"), _LANDERS, ids=[row[0] for row in _LANDERS])
def test_registrar_independent_landing_families(_name: str, html: str) -> None:
    result = detect_page_disposition(html, content_type="text/html")
    assert result.state == "PARKED_CONFIRMED"
    assert result.reason_code == "TECHNICAL_PARKING_CONFIRMED"
    assert len(result.matched_signatures) >= 2


@pytest.mark.parametrize(("_name", "html"), _HOSTING, ids=[row[0] for row in _HOSTING])
def test_hosting_is_not_misrepresented_as_domain_parking(_name: str, html: str) -> None:
    result = detect_page_disposition(html, content_type="application/xhtml+xml")
    assert result.state == "HOSTING_PLACEHOLDER_CONFIRMED"
    assert result.reason_code == "TECHNICAL_HOSTING_PLACEHOLDER_CONFIRMED"


@pytest.mark.parametrize(
    ("_name", "html"), _NEGATIVES, ids=[row[0] for row in _NEGATIVES]
)
def test_content_and_isolated_signals_do_not_authorize_skip(
    _name: str, html: str
) -> None:
    assert detect_page_disposition(html, content_type="text/html").reason_code is None


@pytest.mark.parametrize(("_name", "html"), _LANDERS + _HOSTING)
def test_truncated_landing_cannot_establish_whole_page_disposition(
    _name: str, html: str
) -> None:
    assert (
        detect_page_disposition(
            html, content_type="text/html", truncated=True
        ).reason_code
        is None
    )


def test_large_page_with_landing_fragment_does_not_skip() -> None:
    html = _LANDERS[0][1] + "<p>Independent substantive information. " * 300
    assert detect_page_disposition(html, content_type="text/html").reason_code is None


@pytest.mark.parametrize("host", ["example.test", "unrelated.test", None])
def test_split_sale_heading_requires_exact_frontier_host(host: str | None) -> None:
    result = detect_page_disposition(
        "<h1>example.test</h1><h2>is for sale</h2><a>Make offer</a>",
        content_type="text/html",
        site_host=host,
    )
    assert (result.reason_code is not None) == (host == "example.test")


@pytest.mark.parametrize(("_name", "html"), _LANDERS + _HOSTING)
def test_confirmed_templates_skip_before_localization(_name: str, html: str) -> None:
    def localization(
        _policy: ExplorationPolicy, _language: str
    ) -> Mapping[str, object]:
        pytest.fail("Technical placeholders must not request policy localization")

    triager = DomainTriager(
        _Fetcher(html.encode()),
        lambda: ExplorationPolicy(
            "policy", 1, {"name": "policy", "default_action": "RECHECK", "rules": []}
        ),
        lambda _frontier, _digest, _at: {
            "last_change_interval_hours": None,
            "unchanged_for_days": None,
        },
        localization_provider=localization,
    )
    result = triager.triage(
        FrontierLease("frontier", "https://example.test/", "example.test", 0)
    )
    assert result.state == "SKIP"
    assert result.reason_codes == (
        detect_page_disposition(html, content_type="text/html").reason_code,
    )


@pytest.mark.parametrize("host", ["examplename.test", "ExampleName.Test."])
@pytest.mark.parametrize(
    "html",
    [
        _BROKER_SALE,
        _BROKER_SALE.replace("Premium domain · For sale", "Premium domain"),
        _BROKER_SALE.replace(
            "Expired .test domain for sale", "Domain registration details"
        ),
        _BROKER_SALE.replace("Buy </span>", "Purchase </span>"),
    ],
    ids=["observed-structure", "expiry-sale-label", "premium-sale-label", "purchase"],
)
def test_broker_sale_requires_matching_heading_notice_and_action(
    host: str, html: str
) -> None:
    result = detect_page_disposition(html, content_type="text/html", site_host=host)
    assert result.state == "PARKED_CONFIRMED"
    assert result.detector_version == "parking-evidence-v3"
    assert result.matched_signatures == (
        "DOMAIN_SALE_TARGET_HEADING",
        "DOMAIN_SALE_BADGE",
        "DOMAIN_TARGET_PURCHASE_ACTION",
    )


@pytest.mark.parametrize(
    "host", [None, "other.test", "name.test", "examplename.test.evil.test"]
)
def test_broker_listing_for_another_target_does_not_skip(host: str | None) -> None:
    assert (
        detect_page_disposition(
            _BROKER_SALE, content_type="text/html", site_host=host
        ).reason_code
        is None
    )


@pytest.mark.parametrize(
    "html",
    [
        _BROKER_WITHOUT_NOTICE,
        _BROKER_SALE.replace(
            "Buy </span><strong>ExampleName.test", "Buy </span><strong>other.test"
        ),
        _BROKER_SALE.replace("Buy </span>", "Do not buy </span>"),
        _BROKER_SALE.replace(
            "<span>Buy </span><strong>ExampleName.test</strong>",
            "Buy</a><a>ExampleName.test",
        ),
        _BROKER_SALE.replace("<a href=", "<a hidden href="),
        _BROKER_SALE.replace("<body>", "<body><article>").replace(
            "</body>", "</article></body>"
        ),
        _BROKER_SALE.replace("<body>", "<body><blockquote>").replace(
            "</body>", "</blockquote></body>"
        ),
        _BROKER_SALE.replace("<body>", "<body><div hidden>").replace(
            "</body>", "</div></body>"
        ),
        _BROKER_SALE.replace("<body>", "<body><pre><code>").replace(
            "</body>", "</code></pre></body>"
        ),
        _BROKER_SALE.replace("<body>", "<body><h1>Domain catalogue</h1>"),
        _BROKER_SALE.replace(
            "<h1>Example<wbr>Name<span>.test</span></h1>", "<h1>Research portal</h1>"
        ),
        _BROKER_WITHOUT_NOTICE.replace(
            "Premium domain</span>",
            "A guide to Premium domain · For sale notices</span>",
        ),
        _BROKER_SALE + "<p>Independent substantive information.</p>" * 300,
    ],
    ids=[
        "no-notice",
        "different-purchase-target",
        "negative-action",
        "separate-actions",
        "hidden-action",
        "article",
        "quotation",
        "hidden-template",
        "code-example",
        "multiple-main-headings",
        "no-target-heading",
        "notice-in-prose",
        "substantive-document",
    ],
)
def test_broker_sale_controls_do_not_authorize_skip(html: str) -> None:
    assert (
        detect_page_disposition(
            html, content_type="text/html", site_host="examplename.test"
        ).reason_code
        is None
    )


def test_truncated_broker_lander_does_not_skip() -> None:
    assert (
        detect_page_disposition(
            _BROKER_SALE,
            content_type="text/html",
            site_host="examplename.test",
            truncated=True,
        ).reason_code
        is None
    )


def test_broker_lander_triage_uses_original_target_after_redirect() -> None:
    class BrokerFetcher:
        def fetch(self, root_url: str) -> Snapshot:
            assert root_url == "https://examplename.test/"
            return Snapshot(
                _BROKER_SALE.encode(),
                "text/html",
                "https://broker-landing.test/domain/examplename.test",
                False,
            )

    triager = DomainTriager(
        BrokerFetcher(),
        lambda: ExplorationPolicy(
            "policy", 1, {"name": "policy", "default_action": "RECHECK", "rules": []}
        ),
        lambda _frontier, _digest, _at: {
            "last_change_interval_hours": None,
            "unchanged_for_days": None,
        },
    )
    result = triager.triage(
        FrontierLease("frontier", "https://examplename.test/", "examplename.test", 0)
    )
    assert result.state == "SKIP"
    assert result.reason_codes == ("TECHNICAL_PARKING_CONFIRMED",)
    assert (
        result.extracted_features["page_disposition_detector_version"]
        == "parking-evidence-v3"
    )
    assert result.extracted_features["page_disposition_evidence"] == [
        "DOMAIN_SALE_TARGET_HEADING",
        "DOMAIN_SALE_BADGE",
        "DOMAIN_TARGET_PURCHASE_ACTION",
    ]
