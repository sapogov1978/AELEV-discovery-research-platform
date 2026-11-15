"""Bounded, reproducible recognition of domain and hosting placeholders."""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser

DETECTOR_VERSION = "parking-evidence-v3"
_SPACE = re.compile(r"\s+")
_IGNORED = {"script", "style", "template", "noscript", "pre", "code", "blockquote"}
_VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}
_SALE = re.compile(
    r"\b(?:this|the) domain(?: name)? (?:is |may be )?"
    r"(?:for sale|available for (?:sale|purchase))\b"
    r"|\b[\w.-]+\.[a-z]{2,63} (?:is )?(?:for sale|may be for sale)\b"
    r"|\b(?:buy|purchase) this domain\b"
    r"|домен(?:ное имя)? (?:прода[её]тся|выставлен на продажу)"
    r"|diese domain (?:steht zum verkauf|kaufen)"
    r"|ce (?:nom de )?domaine est (?:à vendre|en vente)|este dominio está en venta",
    re.I,
)
_PARKED = re.compile(
    r"\b(?:this|the) domain(?: name)? (?:is |has been )?parked\b"
    r"|\bparked (?:domain|free)\b|домен (?:припаркован|зарегистрирован и припаркован)"
    r"|diese domain (?:ist |wurde )?geparkt|ce domaine est parqué",
    re.I,
)
_EXPIRED = re.compile(
    r"\b(?:this|the|your) domain(?: name)? (?:has |is )?expired\b"
    r"|\bdomain (?:name )?(?:registration has expired|expired)\b"
    r"|срок (?:регистрации|действия) домена ист[её]к|домен просрочен"
    r"|diese domain ist abgelaufen|ce domaine a expiré|este dominio ha caducado",
    re.I,
)
_BUY = re.compile(
    r"\b(?:buy (?:it )?now|make (?:an )?offer|request (?:a )?price|"
    r"(?:buy|purchase|get) (?:this |the )?domain|contact (?:the )?(?:owner|seller))\b"
    r"|купить домен|связаться с (?:владельцем|продавцом)|предложить цену"
    r"|jetzt kaufen|angebot abgeben|faire une offre|acheter|comprar",
    re.I,
)
_SALE_BADGE = re.compile(
    r"(?:premium )?domain(?: name)?\s*(?:[·|:–—-]\s*)?for sale"
    r"|expired \.[a-z]{2,63} domain for sale",
    re.I,
)
_RENEW = re.compile(
    r"\b(?:renew (?:now|this domain|your domain)|reactivate|"
    r"restore (?:this |your )?domain)\b"
    r"|продлить (?:домен|регистрацию)|восстановить домен|verlängern|renouveler|renovar",
    re.I,
)
_ADS = re.compile(
    r"\b(?:related searches|sponsored (?:listings|links|results)|advertisements)\b"
    r"|рекламные ссылки",
    re.I,
)
_OWNER = re.compile(
    r"\b(?:courtesy of|parked (?:with|by)|registered (?:at|with|through)|"
    r"domain owner)\b|владелец домена|зарегистрирован в",
    re.I,
)

_GODADDY_PARKING_FLAG = re.compile(
    r"(?:window\.)?_trfd\s*\.\s*push\s*\(\s*\{\s*"
    r"(?:['\"]?ap['\"]?)\s*:\s*['\"]parking['\"]",
    re.IGNORECASE,
)
_GODADDY_LANDER_SYSTEM = re.compile(
    r"window\s*\.\s*LANDER_SYSTEM\s*=\s*['\"]PW['\"]",
    re.IGNORECASE,
)
_GODADDY_PARKING_RESOURCE = re.compile(
    r"https://img1\.wsimg\.com/parking-lander/",
    re.IGNORECASE,
)


def _normalize(value: str) -> str:
    return _SPACE.sub(" ", value).strip().casefold()


class _MarkupLimit(ValueError):
    """Unusually deep markup is not enough evidence for an automatic skip."""


class _Markup(HTMLParser):
    """Read local evidence only; never enumerate or enqueue document links."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool]] = []
        self.text: list[str] = []
        self.headlines: list[str] = []
        self.primary_headlines: list[str] = []
        self.headline_parts: list[str] = []
        self.actions: list[str] = []
        self.action_parts: list[str] = []
        self.sale_badge = False
        self.scripts: list[str] = []
        self.parking_resource = False
        self.default_redirect = False
        self.has_article = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if len(self.stack) >= 128:
            raise _MarkupLimit
        attributes = dict(attrs)
        parent_hidden = any(item[1] for item in self.stack)
        hidden = (
            parent_hidden
            or tag in _IGNORED
            or "hidden" in attributes
            or attributes.get("aria-hidden") == "true"
            or bool(
                re.search(
                    r"display\s*:\s*none|visibility\s*:\s*hidden",
                    attributes.get("style") or "",
                    re.I,
                )
            )
        )
        if not parent_hidden and tag == "script":
            self.parking_resource |= bool(
                _GODADDY_PARKING_RESOURCE.match(attributes.get("src") or "")
            )
        if not hidden:
            if tag in {"title", "h1", "h2"}:
                self.headline_parts = []
            if tag in {"a", "button"}:
                self.action_parts = []
            if tag == "br":
                tags = {item[0] for item in self.stack}
                if tags & {"title", "h1", "h2"}:
                    self.headline_parts.append(" ")
                if tags & {"a", "button"}:
                    self.action_parts.append(" ")
            if tag == "article":
                self.has_article = True
            if tag == "img":
                self.parking_resource |= bool(
                    _GODADDY_PARKING_RESOURCE.match(attributes.get("src") or "")
                )
            if (
                tag == "meta"
                and (attributes.get("http-equiv") or "").lower() == "refresh"
            ):
                self.default_redirect |= bool(
                    re.fullmatch(
                        r"\s*0\s*;\s*url\s*=\s*['\"]?/cgi-sys/defaultwebpage\.cgi['\"]?\s*",
                        attributes.get("content") or "",
                        re.I,
                    )
                )
            if tag == "input" and attributes.get("type") in {"submit", "button"}:
                self.actions.append(attributes.get("value") or "")
        if tag not in _VOID:
            self.stack.append((tag, hidden))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        visible = not any(item[1] for item in self.stack)
        if tag in {"title", "h1", "h2"} and self.headline_parts and visible:
            headline = _normalize("".join(self.headline_parts))
            self.headlines.append(headline)
            if tag == "h1":
                self.primary_headlines.append(headline)
            self.headline_parts = []
        if tag in {"a", "button"} and self.action_parts and visible:
            self.actions.append(_normalize("".join(self.action_parts)))
            self.action_parts = []
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data: str) -> None:
        if (
            self.stack
            and self.stack[-1][0] == "script"
            and not any(item[1] for item in self.stack[:-1])
        ):
            self.scripts.append(data)
        if any(item[1] for item in self.stack):
            return
        self.text.append(data)
        tags = {item[0] for item in self.stack}
        if tags & {"title", "h1", "h2"}:
            self.headline_parts.append(data)
        if tags & {"a", "button"}:
            self.action_parts.append(data)
        if "title" not in tags:
            self.sale_badge |= bool(_SALE_BADGE.fullmatch(_normalize(data)))


@dataclass(frozen=True, slots=True)
class PageDisposition:
    """Versioned evidence for a technical page disposition."""

    state: str
    detector_version: str
    matched_signatures: tuple[str, ...]

    @property
    def reason_code(self) -> str | None:
        if self.state == "PARKED_CONFIRMED":
            return "TECHNICAL_PARKING_CONFIRMED"
        if self.state == "HOSTING_PLACEHOLDER_CONFIRMED":
            return "TECHNICAL_HOSTING_PLACEHOLDER_CONFIRMED"
        return None


def detect_page_disposition(
    document: str,
    *,
    content_type: str,
    truncated: bool = False,
    site_host: str | None = None,
) -> PageDisposition:
    """Inspect bounded markup without executing scripts or consulting a catalogue."""
    if content_type.split(";", 1)[0].strip().lower() not in {
        "text/html",
        "application/xhtml+xml",
    }:
        return PageDisposition("NOT_PARKED", DETECTOR_VERSION, ())

    markup = _Markup()
    try:
        markup.feed(document)
        markup.close()
    except _MarkupLimit:
        return PageDisposition("NOT_PARKED", DETECTOR_VERSION, ())
    text = _normalize(" ".join(markup.text))
    headlines = [
        part.strip(" .!:—–")
        for headline in markup.headlines
        for part in re.split(r"\s+[|–—-]\s+", headline)
    ]
    # Split domain/name and status headings are common on sale landers. Match
    # the exact requested host, not any domain listed in a public directory.
    host = site_host.casefold().rstrip(".") if site_host else None
    if host:
        local_headings = [value for value in headlines if value == host]
        if local_headings:
            headlines.extend(
                "this domain " + value
                for value in tuple(headlines)
                if value in {"is for sale", "has expired", "is parked"}
            )
        headlines = [
            "this domain " + value[len(host) + 1 :]
            if value.startswith(host + " ")
            else value
            for value in headlines
        ]
    actions = _normalize(" ".join(markup.actions))
    scripts = " ".join(markup.scripts)
    matched: list[str] = []
    if _GODADDY_PARKING_FLAG.search(scripts):
        matched.append("GODADDY_PARKING_FLAG")
    if _GODADDY_LANDER_SYSTEM.search(scripts):
        matched.append("GODADDY_LANDER_SYSTEM_PW")
    if markup.parking_resource:
        matched.append("GODADDY_PARKING_LANDER_RESOURCE")

    for signature, pattern in (
        ("DOMAIN_SALE_NOTICE", _SALE),
        ("DOMAIN_PARKING_NOTICE", _PARKED),
        ("DOMAIN_EXPIRY_NOTICE", _EXPIRED),
    ):
        if any(pattern.fullmatch(headline) for headline in headlines):
            matched.append(signature)
    # Complete, small, non-editorial landing pages only; ambiguity fails open
    # to normal screening rather than becoming negative thematic evidence.
    eligible = not truncated and not markup.has_article and len(text) <= 6000
    parked = False
    hosting = False
    if eligible:
        parked = markup.parking_resource and bool(
            {"GODADDY_PARKING_FLAG", "GODADDY_LANDER_SYSTEM_PW"} & set(matched)
        )
        # A broker lander can split the domain over inline elements, put the
        # sale notice in a badge, and label its action with the domain itself.
        if (
            host
            and markup.primary_headlines == [host]
            and markup.sale_badge
            and any(
                action in {"buy " + host, "purchase " + host}
                for action in markup.actions
            )
        ):
            matched.extend(
                (
                    "DOMAIN_SALE_TARGET_HEADING",
                    "DOMAIN_SALE_BADGE",
                    "DOMAIN_TARGET_PURCHASE_ACTION",
                )
            )
            parked = True
        for notice, support, signature in (
            (
                "DOMAIN_SALE_NOTICE",
                bool(_BUY.search(actions)),
                "DOMAIN_PURCHASE_ACTION",
            ),
            (
                "DOMAIN_PARKING_NOTICE",
                bool(_ADS.search(text) or _OWNER.search(text)),
                "DOMAIN_PARKING_SUPPORT",
            ),
            (
                "DOMAIN_EXPIRY_NOTICE",
                bool(_RENEW.search(actions) or _ADS.search(text)),
                "DOMAIN_EXPIRY_SUPPORT",
            ),
        ):
            if notice in matched and support:
                matched.append(signature)
                parked = True
        cpanel = (
            "default web site page" in headlines
            and sum(
                phrase in text
                for phrase in (
                    "contact your hosting provider",
                    "the ip address has changed",
                    "there has been a server misconfiguration",
                    "the site may have moved to a different server",
                )
            )
            >= 2
        )
        suspended = (
            "account suspended" in headlines and "contact your hosting provider" in text
        )
        empty_redirect = markup.default_redirect and not text
        if cpanel:
            matched.extend(("CPANEL_DEFAULT_PAGE_TITLE", "CPANEL_HOSTING_DIAGNOSTICS"))
        if suspended:
            matched.extend(
                ("HOSTING_ACCOUNT_SUSPENDED_TITLE", "HOSTING_PROVIDER_CONTACT")
            )
        if empty_redirect:
            matched.extend(
                ("CPANEL_DEFAULT_PAGE_META_REFRESH", "EMPTY_VISIBLE_DOCUMENT")
            )
        hosting = cpanel or suspended or empty_redirect
    state = (
        "HOSTING_PLACEHOLDER_CONFIRMED"
        if hosting
        else "PARKED_CONFIRMED"
        if parked
        else "PARKED_SUSPECTED"
        if matched
        else "NOT_PARKED"
    )
    return PageDisposition(state, DETECTOR_VERSION, tuple(matched))
