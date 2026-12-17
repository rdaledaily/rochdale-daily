#!/usr/bin/env python3
"""Keep weak machine-generated source material off Rochdale Daily's live front page.

This is intentionally conservative. It does not delete archive articles or override
manual/editorial judgement. It only marks specific automated records as unsuitable
for homepage prominence when the source shape is too weak to support a time-sensitive
news claim.

When a weak item is removed, the guard also refills the vacated slot from the same
fresh, editorially eligible reservoir used by the main freshness pass. That prevents
quality enforcement from needlessly making the homepage shallower.
"""
from __future__ import annotations

import json
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import enforce_frontpage_freshness as freshness
from locality_rules import TRUSTED_EDITORIAL_SOURCE_DOMAINS
from date_check import outdated_preview, PAST_PREVIEW_MARKER

ARTICLES = Path("articles.json")
FRONTPAGE = Path("articles/frontpage.json")

RESULT_CLAIM_RE = re.compile(
    r"\b(?:defeats?|defeated|beats?|beat|wins?|won|loses?|lost|victory|result)\b",
    re.I,
)
EVERGREEN_TITLE_RE = re.compile(
    r"\b(?:offers?|provides?|available|guidance|support|information|advice)\b",
    re.I,
)
CURRENT_CHANGE_RE = re.compile(
    r"\b(?:today|tonight|this (?:morning|afternoon|evening|week)|closed|closure|"
    r"reopens?|reopened|disruption|cancelled|canceled|delay|outage|incident|warning|"
    r"alert|launched|announced|changed|changes|updated|starts?|ends?|until|from \d)\b",
    re.I,
)
SOCIAL_HOSTS = {
    "facebook.com", "www.facebook.com", "instagram.com", "www.instagram.com",
    "x.com", "www.x.com", "twitter.com", "www.twitter.com", "tiktok.com", "www.tiktok.com",
}


def _read(path: Path) -> Any:
    # These are existing publication feeds. Neither file is optional here.
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Cannot read {path}, leaving both feeds untouched: {exc}") from exc


def _write(path: Path, payload: Any) -> None:
    # Never leave half a JSON document if the runner is interrupted mid-write.
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
    ) as stream:
        pending = Path(stream.name)
        try:
            stream.write(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
            stream.close()
            pending.chmod(path.stat().st_mode & 0o777)
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def _editorial(article: dict[str, Any]) -> bool:
    return bool(
        article.get("manual_article") is True
        or article.get("editorial_lock") is True
        or str(article.get("source_kind") or "").lower() == "editorial"
    )


def _urls(article: dict[str, Any]) -> list[str]:
    values = [article.get("source_url")]
    raw = article.get("source_urls")
    if isinstance(raw, list):
        values.extend(raw)
    return [str(value).strip() for value in values if str(value or "").strip()]


def _hosts(article: dict[str, Any]) -> set[str]:
    hosts: set[str] = set()
    for url in _urls(article):
        try:
            hosts.add(urlparse(url).netloc.lower())
        except ValueError:
            pass
    name = str(article.get("source_name") or "").strip().lower()
    if "." in name and " " not in name:
        hosts.add(name)
    return hosts


def weak_single_source_sports_result(article: dict[str, Any]) -> bool:
    """Require stronger grounding for automated match-result claims.

    Social snippets and unresolved Google News wrappers are useful discovery leads,
    but one such source should not be enough for the live homepage to declare a result.
    """
    if _editorial(article):
        return False
    if str(article.get("category") or "").lower() not in {"sport", "sports"}:
        return False
    text = " ".join(str(article.get(key) or "") for key in ("title", "excerpt", "summary"))
    if not RESULT_CLAIM_RE.search(text):
        return False
    if int(article.get("source_count") or 1) >= 2:
        return False
    hosts = _hosts(article)
    if any(host.removeprefix("www.") in TRUSTED_EDITORIAL_SOURCE_DOMAINS for host in hosts):
        # A direct trusted-publisher report resolves an accompanying Google
        # discovery wrapper; it is not an unverified social-only result.
        return False
    has_social = bool(hosts & SOCIAL_HOSTS)
    has_google_wrapper = any("news.google.com" in host for host in hosts)
    source_name = str(article.get("source_name") or "").lower()
    named_social = any(token in source_name for token in ("instagram", "facebook", "twitter", "tiktok", "x.com"))
    return has_social or has_google_wrapper or named_social


def evergreen_live_refresh(article: dict[str, Any]) -> bool:
    """Keep static service/reference pages from masquerading as newly published news."""
    if _editorial(article):
        return False
    if str(article.get("source_kind") or "").lower() != "live_refresh":
        return False
    urls = _urls(article)
    if not urls:
        return False
    council_reference = False
    for url in urls:
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        path = parsed.path.lower()
        if host.endswith("rochdale.gov.uk") and "/news/" not in path and "/events/" not in path:
            council_reference = True
            break
    if not council_reference:
        return False
    text = " ".join(str(article.get(key) or "") for key in ("title", "excerpt", "summary"))
    return bool(EVERGREEN_TITLE_RE.search(text) and not CURRENT_CHANGE_RE.search(text))


def exclusion_reason(article: dict[str, Any]) -> str:
    if not _editorial(article):
        if outdated_preview(article.get("title"), article.get("first_published_at") or article.get("published_at")):
            return PAST_PREVIEW_MARKER
        # A country suffix extracted from a domain is not a named source.
        # Keep uncorroborated sensitive stories available to the desk for
        # review. A failed capture alone is not evidence against a report.
        sensitive = (article.get("police_matter") or article.get("sensitive_story")
                     or str(article.get("category") or "").lower() in {"crime", "courts"})
        verdict = article.get("core_fact_check") or {}
        if sensitive and isinstance(verdict, dict) and verdict.get("status") == "unchecked":
            name = str(article.get("source_name") or "").strip().lower()
            hosts = {h.removeprefix("www.") for h in _hosts(article)} - {"news.google.com"}
            if len(hosts) <= 1 and not hosts.intersection(TRUSTED_EDITORIAL_SOURCE_DOMAINS):
                if name in {"", "source", "unknown", "google news"} or any(name == h.split(".")[-1] for h in hosts):
                    return "uncorroborated sensitive report without an identifiable publisher"
    if weak_single_source_sports_result(article):
        return "single-source social/aggregator sports-result claim requires stronger verification"
    if evergreen_live_refresh(article):
        return "evergreen council service/reference page is not a current-news development"
    return ""


def _identity(article: dict[str, Any]) -> str:
    return str(article.get("id") or article.get("slug") or article.get("story_key") or "")


def _refill_after_exclusions(
    articles: list[Any],
    frontpage_articles: list[dict[str, Any]],
    now: datetime,
) -> list[dict[str, Any]]:
    """Refill quality-vacated slots without weakening freshness or editorial rules."""
    cutoff = now - timedelta(hours=freshness.FRESH_HOURS)
    existing_ids = {_identity(item) for item in frontpage_articles}
    candidates = [
        item
        for item in articles
        if isinstance(item, dict)
        and not exclusion_reason(item)
        and freshness._eligible_reservoir_article(item, now, cutoff)
        and _identity(item) not in existing_ids
    ]
    limit = max(0, freshness.FRONTPAGE_TARGET - len(frontpage_articles))
    if limit <= 0 or not candidates:
        return []
    return freshness._balanced_refill(candidates, frontpage_articles, limit)


def apply(
    articles: list[Any],
    frontpage: dict[str, Any],
    now: datetime | None = None,
) -> tuple[int, int]:
    excluded_ids: set[str] = set()
    held_slugs: set[str] = set()
    marked = 0
    for raw in articles:
        if not isinstance(raw, dict):
            continue
        reason = exclusion_reason(raw)
        if not reason:
            if raw.pop("frontpage_source_quality_reason", None):
                # A previous exclusion from another check or an editor must survive.
                if not raw.pop("frontpage_excluded_before_quality_check", False):
                    raw.pop("exclude_from_frontpage", None)
            continue
        if raw.get("slug"):
            held_slugs.add(str(raw["slug"]))
        if raw.get("exclude_from_frontpage") and not raw.get("frontpage_source_quality_reason"):
            raw["frontpage_excluded_before_quality_check"] = True
        raw["exclude_from_frontpage"] = True
        raw["frontpage_source_quality_reason"] = reason
        ident = _identity(raw)
        if ident:
            excluded_ids.add(ident)
        marked += 1

    current = frontpage.get("articles") if isinstance(frontpage, dict) else None
    removed = 0
    if isinstance(current, list):
        kept: list[dict[str, Any]] = []
        for raw in current:
            if isinstance(raw, dict) and (exclusion_reason(raw) or _identity(raw) in excluded_ids):
                removed += 1
                continue
            if isinstance(raw, dict):
                kept.append(raw)

        refilled = _refill_after_exclusions(
            articles,
            kept,
            now or datetime.now(timezone.utc),
        )
        kept.extend(refilled)
        frontpage["articles"] = kept
        frontpage["count"] = len(kept)
        for index, raw in enumerate(kept):
            raw["frontpage_rank"] = index
            raw["frontpage_priority"] = max(1, 1000 - index)
            raw["slot"] = "lead" if index == 0 else "secondary-1" if index == 1 else "secondary-2" if index == 2 else ""
        quality = frontpage.setdefault("source_quality_guard", {})
        if isinstance(quality, dict):
            # The edge can independently reintroduce serious crime from a
            # section snapshot written before this pass. Carry holds across.
            quality["held_slugs"] = sorted(held_slugs)
            quality["marked_archive_records"] = marked
            quality["removed_frontpage_records"] = removed
            quality["refilled_frontpage_records"] = len(refilled)
    return marked, removed


def main() -> None:
    articles = _read(ARTICLES)
    frontpage = _read(FRONTPAGE)
    if not isinstance(articles, list):
        raise SystemExit("articles.json must contain a JSON array")
    if not isinstance(frontpage, dict) or not isinstance(frontpage.get("articles"), list):
        raise SystemExit("articles/frontpage.json must contain an articles array")
    if any(not isinstance(row, dict) for row in articles + frontpage["articles"]):
        raise SystemExit("Each article must be a JSON object")
    before = len(frontpage.get("articles") or [])
    marked, removed = apply(articles, frontpage)
    after = len(frontpage.get("articles") or [])
    refilled = max(0, after - (before - removed))
    _write(ARTICLES, articles)
    _write(FRONTPAGE, frontpage)
    print(
        f"Frontpage source-quality guard: marked {marked} archive record(s); "
        f"removed {removed} weak frontpage record(s); refilled {refilled} fresh eligible slot(s)."
    )


if __name__ == "__main__":
    main()
