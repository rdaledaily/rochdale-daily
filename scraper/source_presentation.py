"""Public source-presentation rules for Rochdale Daily.

Discovery provenance is retained in article records, but social-media discovery
URLs are never exposed as public source links. Social posts are leads, not a
substitute for an attributable publisher or official source.
"""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import urlparse

SUBTLE_SOURCE_NAMES = {"roch valley radio"}
SUBTLE_SOURCE_DOMAINS = {"rochvalleyradio.com"}
SOCIAL_SOURCE_DOMAINS = {
    "facebook.com",
    "fb.com",
    "instagram.com",
    "threads.net",
    "tiktok.com",
    "x.com",
    "twitter.com",
    "youtube.com",
    "youtu.be",
    "reddit.com",
    "nextdoor.co.uk",
    "nextdoor.com",
}

_PUBLIC_TEXT_FIELDS = (
    "title",
    "excerpt",
    "summary",
    "content_html",
    "image_credit",
    "legal_disclaimer",
    "right_to_reply",
    "social_context_note",
)



_GOOGLE_NEWS_RESOLUTIONS: dict[str, str] | None = None


def _resolve_google_news(url: str) -> str:
    """Where a news.google.com redirect really leads, from the pipeline's own
    resolution record. Several gambling/piracy links reached article pages as
    opaque Google News redirects, invisible to a domain check. Returns "" when
    the redirect has not been resolved."""
    global _GOOGLE_NEWS_RESOLUTIONS
    if _GOOGLE_NEWS_RESOLUTIONS is None:
        _GOOGLE_NEWS_RESOLUTIONS = {}
        try:
            import json
            from pathlib import Path
            path = Path(__file__).resolve().parents[1] / "google_news_resolutions.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                _GOOGLE_NEWS_RESOLUTIONS = {
                    str(key): str((value or {}).get("url") or "")
                    for key, value in data.items() if isinstance(value, dict)
                }
        except Exception:
            pass
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() != "news.google.com":
        return ""
    token = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    return _GOOGLE_NEWS_RESOLUTIONS.get(token, "")


def _denied_source(url: str) -> bool:
    """Spam, hijacked, gambling and piracy hosts are never shown as a source,
    including when reached through a Google News redirect."""
    # Fails CLOSED: if the rule cannot be loaded, no source link is shown.
    # (Until 12 Nov 2026 an import failure here returned False and let every
    # link through.)
    try:
        from link_ban import is_banned_url
    except Exception:  # noqa: BLE001
        return True
    if is_banned_url(url):
        return True
    from locality_rules import SOURCE_DENY_DOMAINS, is_gambling_or_piracy_source
    for candidate in (url, _resolve_google_news(url)):
        if not candidate:
            continue
        host = (urlparse(candidate).hostname or "").lower().removeprefix("www.")
        if any(host == d or host.endswith("." + d) for d in SOURCE_DENY_DOMAINS):
            return True
        if is_gambling_or_piracy_source("", candidate):
            return True
    return False

def _domain(value: Any) -> str:
    host = (urlparse(str(value or "")).hostname or "").casefold()
    return host[4:] if host.startswith("www.") else host


def is_social_source(source_url: Any = "") -> bool:
    domain = _domain(source_url)
    return any(domain == item or domain.endswith("." + item) for item in SOCIAL_SOURCE_DOMAINS)


def is_subtle_source(source_name: Any = "", source_url: Any = "") -> bool:
    name = str(source_name or "").casefold()
    domain = _domain(source_url)
    return (
        any(item in name for item in SUBTLE_SOURCE_NAMES)
        or any(domain == item or domain.endswith("." + item) for item in SUBTLE_SOURCE_DOMAINS)
    )


def clean_title(value: Any) -> str:
    text = str(value or "")
    text = re.sub(
        r"\s*(?:-|–|—|\||:)\s*roch\s+valley\s+radio\s*$",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\broch\s+valley\s+radio\b", "", text, flags=re.IGNORECASE)
    text = re.sub(_SUBTLE_URL, "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+(?:-|–|—|\||:)\s*$", "", text)
    text = re.sub(r"\s{2,}", " ", text).strip(" \t\r\n-|:–—")
    return text or "Local news update"


# A source URL ends at whitespace, a quote or a tag. The old pattern (\S*)
# ran on through the closing quote of an href and the `</a>` after a bare
# link, turning `<a href="https://rochvalleyradio.com/x" rel="noopener">`
# into `<a href="the source rel="noopener">` and swallowing the next source
# into a broken link (28 Oct 2026: Peacocks and Queen's Drive pages).
_SUBTLE_URL = r"https?://(?:www\.)?rochvalleyradio\.com(?:[^\s\"'<>]*[^\s\"'<>.,;:!?)])?"
_SUBTLE_ANCHOR = re.compile(
    r"<a\b[^>]*\bhref=[\"']https?://(?:www\.)?rochvalleyradio\.com[^\"']*[\"'][^>]*>.*?</a>",
    re.IGNORECASE | re.S,
)
# What the old pattern left behind, after an HTML parser re-serialised it.
_MANGLED_SOURCE_LINK = re.compile(
    r":?\s*<a href=\"the source rel=\"[^>]*>\s*(?:the source\s*)?(?P<rest>.*?)</a>",
    re.IGNORECASE | re.S,
)


def repair_mangled_source_links(value: Any) -> Any:
    """Undo the broken-link damage the old source-name pattern caused.

    The link to the withheld source is dropped and the text it swallowed is
    restored as plain text after a full stop. Idempotent; text without the
    damage is returned unchanged."""
    if not isinstance(value, str) or 'href="the source' not in value:
        return value
    return _MANGLED_SOURCE_LINK.sub(lambda m: ". " + m.group("rest"), value)


def clean_public_text(value: Any) -> str:
    text = repair_mangled_source_links(str(value or ""))
    text = _SUBTLE_ANCHOR.sub("the source", text)
    text = re.sub(
        r"\s*(?:-|–|—|\||:)\s*roch\s+valley\s+radio(?=\s*(?:<|$|[.!?,;]))",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\broch\s+valley\s+radio\b",
        "the source",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        _SUBTLE_URL,
        "the source",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\bthe source\s+the source\b", "the source", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()


def _slugify(value: Any) -> str:
    cleaned = clean_title(value).casefold()
    slug = re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-")[:80]
    return slug or "local-news-update"


def clean_candidate_public_text(candidate: Any) -> Any:
    if not is_subtle_source(
        getattr(candidate, "source_name", ""),
        getattr(candidate, "source_url", ""),
    ):
        return candidate

    candidate.source_title = clean_title(getattr(candidate, "source_title", ""))
    candidate.source_summary = clean_public_text(getattr(candidate, "source_summary", ""))
    candidate.source_body_excerpt = clean_public_text(
        getattr(candidate, "source_body_excerpt", "")
    )

    for related in getattr(candidate, "related_sources", []) or []:
        if not isinstance(related, dict):
            continue
        if is_subtle_source(related.get("name", ""), related.get("url", "")):
            related["title"] = clean_title(related.get("title", ""))
            related["summary"] = clean_public_text(related.get("summary", ""))
            related["body_excerpt"] = clean_public_text(
                related.get("body_excerpt", "")
            )
    return candidate


HARD_POLICE_IMAGE_RE = re.compile(
    r"\b(?:charged\s+with|pleads\s+guilty)\b",
    re.IGNORECASE,
)

COURT_POLICE_IMAGE_RE = re.compile(
    r"\b(sentenced|jailed|convicted|charged|arrested|imprisoned|prison|court|offences?)\b",
    re.IGNORECASE,
)


def _set_standard_police_image(article: dict[str, Any], reason: str) -> dict[str, Any]:
    article["image_url"] = "assets/img/cards/police-card.jpg"
    article["image_credit"] = "Rochdale Daily"
    article["image_credit_url"] = "https://rochdaledaily.co.uk/"
    article["image_status"] = "standard-police-image"
    article["image_placeholder_reason"] = reason
    return article


def enforce_police_image(article: dict[str, Any]) -> dict[str, Any]:
    # The Incident card outranks the police photo (incident_rule.py).
    import incident_rule
    if incident_rule.wants_incident_card(article):
        return incident_rule.apply_incident_card(article)
    incident_rule.replace_stale_card(article)
    title = str(article.get("title") or "")
    article_text = " ".join(
        str(article.get(field) or "")
        for field in ("title", "excerpt", "summary", "content_html")
    )

    # Editorial hard rule: these exact phrases always use the standard police
    # image, regardless of the current image choice.
    hard_match = HARD_POLICE_IMAGE_RE.search(article_text)
    if hard_match:
        return _set_standard_police_image(
            article,
            f'Standard police image used because article contains "{hard_match.group(0)}"',
        )

    category = str(article.get("category") or "").casefold()
    police_matter = bool(article.get("police_matter")) or category == "crime"
    current = str(article.get("image_url") or "")
    fallback = (
        not current
        or "area-category-card" in current
        or "generated" in current
        or str(article.get("image_status") or "") in {"area-category-card", "category-fallback"}
    )
    if police_matter and fallback and COURT_POLICE_IMAGE_RE.search(title):
        return _set_standard_police_image(
            article,
            "Standard police image used for court or sentencing report",
        )
    return article


# Photos the paper holds in its own library with their own rights: an
# editor's photo, a library photo, a Commons file or a granted source's photo.
# Measured 6 Nov 2026: clearing every image on a hidden-source story blanked
# 16 such photos (13 library, 3 editor) and the page showed a beige card.
# Only a picture that could have come from the hidden source is cleared.
_OWN_PHOTO_STATUSES = frozenset({
    "editorial-photo", "cards-library-photo", "commons-photo-cached",
    "source-photo-cached", "standard-police-image", "supplied", "town-file-photo",
    "incident-card",
})


def _own_photo(article: dict[str, Any]) -> bool:
    url = str(article.get("image_url") or "")
    status = str(article.get("image_status") or "")
    return url.startswith("assets/img/cards/") and status in _OWN_PHOTO_STATUSES


def sanitise_article(article: dict[str, Any]) -> dict[str, Any]:
    """Return a public-safe article record while retaining internal provenance."""
    if not isinstance(article, dict):
        return article

    for field in _PUBLIC_TEXT_FIELDS:
        if field in article:
            article[field] = repair_mangled_source_links(article[field])

    source_name = article.get("source_name", "")
    source_url = article.get("source_url", "")
    source_names = article.get("source_names") or []
    source_urls = article.get("source_urls") or []

    social_urls = [
        url for url in [source_url, *source_urls]
        if is_social_source(url)
    ]
    if social_urls:
        article["public_source_hidden"] = True
        article["discovery_source_kind"] = "social"
        if is_social_source(source_url):
            article["source_name"] = "Community report"
        article["source_names"] = [
            "Community report" if index < len(source_urls) and is_social_source(source_urls[index]) else str(name)
            for index, name in enumerate(source_names)
        ]

    subtle = is_subtle_source(source_name, source_url) or any(
        is_subtle_source(
            source_names[index] if index < len(source_names) else "",
            url,
        )
        for index, url in enumerate(source_urls)
    )

    if not subtle:
        return enforce_police_image(article)

    original_title = str(article.get("title") or "")
    for field in _PUBLIC_TEXT_FIELDS:
        if field not in article:
            continue
        article[field] = (
            clean_title(article[field])
            if field == "title"
            else clean_public_text(article[field])
        )

    if is_subtle_source(source_name, source_url):
        article["source_name"] = "Source"

    cleaned_names: list[str] = []
    for index, name in enumerate(source_names):
        url = source_urls[index] if index < len(source_urls) else ""
        cleaned_names.append("Source" if is_subtle_source(name, url) else str(name))
    if source_names:
        article["source_names"] = cleaned_names

    # The station's own pictures are never reused. A story that merely lists
    # it as a later source (follow-up desk, 15 Nov 2026: "name it discreetly
    # under sources") keeps its picture: measured that day, the 4 live
    # stories with the station as a secondary source all kept own photos,
    # so this changes nothing already published.
    image_from_station = is_subtle_source("", article.get("image_url")) or is_subtle_source(
        "", article.get("source_image_candidate_url"))
    if (is_subtle_source(source_name, source_url) or image_from_station) and not _own_photo(article):
        article["image_url"] = ""
        article["image_credit"] = "Rochdale Daily"
    if is_subtle_source(source_name, source_url) or image_from_station:
        article["source_image_candidate_url"] = ""
        article["source_image_reuse_status"] = ""

    old_slug = str(article.get("slug") or "")
    if (
        "roch-valley-radio" in old_slug.casefold()
        or clean_title(original_title) != original_title.strip()
    ):
        article["slug"] = _slugify(article.get("title"))

    return enforce_police_image(article)


def generic_sources_markup(article: dict[str, Any]) -> str:
    """Render attributable web sources, never social-discovery links."""
    urls: list[str] = []
    primary = str(article.get("source_url") or "").strip()
    if primary:
        urls.append(primary)
    for value in article.get("source_urls") or []:
        url = str(value or "").strip()
        if url and url not in urls:
            urls.append(url)
    # A Google News redirect hides where it leads. Link the real publisher when
    # the pipeline resolved it; otherwise drop it. Unresolved redirects were
    # sending readers to an illegal stream site (23 Oct 2026): we only link a
    # source whose destination we can see.
    shown: list[str] = []
    for url in urls:
        if (urlparse(url).hostname or "").lower() == "news.google.com":
            url = _resolve_google_news(url)
        if url and url not in shown:
            shown.append(url)
    urls = [
        url for url in shown
        if url.startswith(("https://", "http://")) and not is_social_source(url) and not _denied_source(url)
    ]
    # A press release has no link to show; its issuing press office is still
    # the story's source and is named first (editor's rule, 12 Nov 2026).
    office = str(article.get("press_office") or "").strip()
    if not urls and not office:
        return ""
    items = (f"<li>Press release from {html.escape(office)}</li>" if office else "") + "".join(
        f'<li><a href="{html.escape(url, quote=True)}" target="_blank" '
        f'rel="nofollow noopener noreferrer">Open source {index}</a></li>'
        for index, url in enumerate(urls[:12], start=1)
    )
    return (
        '<details class="article-sources">'
        '<summary>Sources</summary>'
        f'<ul>{items}</ul>'
        '</details>'
    )
