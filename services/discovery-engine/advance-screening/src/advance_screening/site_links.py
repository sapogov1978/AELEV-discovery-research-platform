"""Deterministic, topic-independent selection of observed site links."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

RULE = "OBSERVED_CONTENT_LINKS_V1"
MAX_CANDIDATES = 64
REGIONS = {"CONTENT": 0, "BODY": 1, "NAVIGATION": 2, "FOOTER": 3}
SERVICE_PATHS = frozenset(
    {
        "account",
        "myaccount",
        "login",
        "logon",
        "logout",
        "signin",
        "signout",
        "signup",
        "register",
        "registration",
        "password",
        "forgotpassword",
        "resetpassword",
        "profilecreate",
        "auth",
        "oauth",
        "authorize",
        "search",
        "privacy",
        "privacypolicy",
        "cookies",
        "cookiepolicy",
        "accessibility",
        "print",
        "rss",
    }
)
SERVICE_LABELS = SERVICE_PATHS | frozenset(
    {
        "createaccount",
        "createawebsiteaccount",
        "websitesignin",
        "websiteaccount",
        "forgotpassword",
        "cookiepreferences",
        "managecookies",
        "termsofuse",
        "termsofservice",
        "личныйкабинет",
        "войти",
        "вход",
        "выйти",
        "регистрация",
        "поиск",
        "политикаконфиденциальности",
        "версиядляпечати",
    }
)


def compact(value: str) -> str:
    folded = unicodedata.normalize("NFKC", value).casefold()
    return "".join(re.findall(r"\w+", folded)).replace("_", "")


def service_link(url: str, label: str) -> bool:
    """Match whole utility routes/labels, never thematic substrings."""
    segments = unquote(urlsplit(url).path).split("/")
    return (
        any(
            compact(re.sub(r"\.[a-zA-Z0-9]{1,6}$", "", part)) in SERVICE_PATHS
            for part in segments
        )
        or compact(label) in SERVICE_LABELS
    )


@dataclass(frozen=True)
class Anchor:
    href: str
    label: str
    region: str


@dataclass(frozen=True)
class Candidate:
    url: str
    discovered_on: str
    region: str
    depth: int
    section_descent: bool
    sequence: int

    @property
    def priority(self) -> tuple[int, int, int, int]:
        return (
            0 if self.region == "CONTENT" else 1,
            0 if self.section_descent else 1,
            REGIONS[self.region],
            self.sequence,
        )

    def evidence(self) -> dict[str, str | int | bool]:
        return {
            "discovered_on": self.discovered_on,
            "link_region": self.region,
            "link_depth": self.depth,
            "section_descent": self.section_descent,
        }


class Frontier:
    """Keep bounded best candidates; repeated menus never become new children."""

    def __init__(self) -> None:
        self.pending: dict[str, Candidate] = {}
        self.seen: dict[str, int] = {}
        self.excluded: set[str] = set()
        self.sequence = 0

    @property
    def excluded_service_links(self) -> int:
        return len(self.excluded)

    def offer(
        self, url: str, anchor: Anchor, parent: str, depth: int, *, descend: bool
    ) -> None:
        if service_link(url, anchor.label):
            self.excluded.add(url)
            return
        previous = self.pending.get(url)
        old_region = self.seen.get(url)
        rank = REGIONS[anchor.region]
        is_new = old_region is None
        self.seen[url] = min(rank, old_region) if old_region is not None else rank
        if not is_new and previous is None and rank >= old_region:
            return
        candidate = Candidate(
            url, parent, anchor.region, depth, descend and is_new, self.sequence
        )
        self.sequence += 1
        if previous is not None:
            # A repeated global menu cannot promote an existing root candidate.
            if REGIONS[anchor.region] >= REGIONS[previous.region]:
                return
            candidate = Candidate(
                url,
                previous.discovered_on,
                anchor.region,
                previous.depth,
                previous.section_descent,
                previous.sequence,
            )
        self.pending[url] = candidate
        if len(self.pending) > MAX_CANDIDATES:
            worst = max(self.pending.values(), key=lambda item: item.priority)
            del self.pending[worst.url]

    def take(self) -> Candidate:
        candidate = min(self.pending.values(), key=lambda item: item.priority)
        del self.pending[candidate.url]
        return candidate
