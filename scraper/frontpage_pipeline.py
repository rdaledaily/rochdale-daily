"""Post-process Rochdale Daily into a balanced front page and physical event feed.

This module runs after ``scraper/scraper.py`` and before static-page generation.
It deliberately leaves the site's typography untouched. Its responsibilities are:

* make What's Occurrin' Events the only automated event source;
* reject online/virtual events and listings without a physical Rochdale-area venue;
* merge duplicate reports into one larger ONGOING article with a dated timeline;
* retain the article archive while selecting a balanced front page of up to 60 stories;
* write ``articles/frontpage.json`` with category, ward and source coverage diagnostics.
"""
from __future__ import annotations
from feature_policy import is_reserve_feature, normalise_feature

import hashlib
import html
import json
import os
import re
from contextlib import contextmanager
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import dateparser
import requests
from bs4 import BeautifulSoup

from editorial_upgrade import (
    DEFAULT_CATEGORY_MINIMUMS,
    article_word_count as editorial_word_count,
    deterministic_category as editorial_category,
    enforce_category_minimums,
)
from selection_policy import (
    PUBLISH_CATEGORIES,
    balanced_select,
    category_key,
    is_job_or_career_post,
    source_key,
    ward_for_item,
)
from story_identity import (
    build_story_key,
    categories_compatible,
    hours_apart,
    incident_locations,
    incident_tokens,
    merge_article_records,
    named_entities,
    precise_locations,
    same_story,
    keyed_record_identity,
    missing_person_match,
    strip_publisher_suffix,
    _is_roundup_like,
    is_editor_record,
)
from manual_articles import load_manual_article_records
from editorial_twins import retire_twins, split_editorial_twins
from manual_events import load_manual_event_records
from story_image import compose_story_card
from ensure_article_images import enforce_article

ARTICLE_IMAGE_DIR = Path("assets/article-images")
_PLACEHOLDER_IMAGE_RE = re.compile(r"category_events\.svg|placeholder|/stock_|category_image", re.I)

ARTICLES_PATH = Path(os.getenv("ARTICLES_JSON", "articles.json"))
FRONTPAGE_PATH = Path(os.getenv("FRONTPAGE_JSON", "articles/frontpage.json"))
WHATS_ON_PATH = Path(os.getenv("WHATS_ON_JSON", "articles/whats-on.json"))
CATEGORY_ARCHIVE_DIR = Path(os.getenv("CATEGORY_ARCHIVE_DIR", "articles/categories"))
AREA_ARCHIVE_DIR = Path(os.getenv("AREA_ARCHIVE_DIR", "articles/areas"))
STATUS_PATH = Path(os.getenv("SCRAPER_STATUS_JSON", "scraper_status.json"))
BLOCKLIST_PATH = Path(os.getenv("STORY_BLOCKLIST_JSON", "story_blocklist.json"))
ARTICLE_PAGES_DIR = Path(os.getenv("ARTICLE_PAGES_DIR", "articles"))
# Persistent, append-only ledger of each event's true first-seen date, keyed
# by its normalised ticket-page URL. articles.json is whole-file state that
# frequently loses a git push race against a concurrently running scrape,
# publish, or takedown workflow (each on its own commit lock); when that
# happens, a run's "previous record" lookup for an event can come up empty
# even though the event was correctly dated in an earlier commit, and the
# freshly re-scraped "now" timestamp is all that's left to use. This ledger
# is looked up and updated independently of that race: an entry, once set,
# is only ever moved EARLIER, never later, so a lost race can dull it but
# never re-corrupt it.
EVENT_DATES_PATH = Path(os.getenv("EVENT_DATES_JSON", "event_dates.json"))
EVENT_SOURCE_URL = os.getenv(
    "EVENT_TICKET_SOURCE_URL",
    "https://www.whatsoccurrinevents.co.uk/ticket-box-office",
)
EVENT_DOMAIN = "whatsoccurrinevents.co.uk"
FRONTPAGE_MIN = int(os.getenv("FRONTPAGE_MIN_ARTICLES", "30"))
FRONTPAGE_TARGET = int(os.getenv("FRONTPAGE_TARGET_ARTICLES", "60"))
PRIMARY_DAYS = int(os.getenv("FRONTPAGE_PRIMARY_DAYS", "2"))
FALLBACK_DAYS = int(os.getenv("FRONTPAGE_FALLBACK_DAYS", "4"))
REQUEST_TIMEOUT = int(os.getenv("REQUEST_TIMEOUT", "20"))
UK_TZ = ZoneInfo("Europe/London")

ONLINE_EVENT_RE = re.compile(
    r"\b(?:online|virtual|webinar|web\s*conference|zoom|microsoft\s+teams|"
    r"teams\s+meeting|google\s+meet|live\s*stream|livestream|streamed|"
    r"remote\s+event|digital\s+event|watch\s+online|from\s+home)\b",
    re.IGNORECASE,
)
LOCAL_EVENT_RE = re.compile(
    r"\b(?:rochdale|littleborough|heywood|middleton|milnrow|newhey|wardle|"
    r"norden|castlet(?:on)?|kirkholt|spotland|falinge|deeplish|bamford|"
    r"smallbridge|firgrove|whitworth|shawclough|healey|syke|hopwood|"
    r"balderstone|darnhill|alkrington|boarshaw|smithy\s+bridge|"
    r"hollingworth\s+lake)\b|\bOL\d{1,2}\s*\d[A-Z]{2}\b",
    re.IGNORECASE,
)
AGE_RE = re.compile(
    r"\b(?:(\d{1,3})[-\s]?year[-\s]?old|aged?\s+(\d{1,3})|age\s+(\d{1,3}))\b",
    re.IGNORECASE,
)
GENDER_RE = re.compile(
    r"\b(man|male|woman|female|boy|girl|mother|mum|father|dad)\b",
    re.IGNORECASE,
)
VEHICLE_RE = re.compile(
    r"\b(?:black|white|silver|grey|gray|red|blue|green|yellow|orange|"
    r"dark|light)?\s*(?:[A-Z][A-Za-z0-9-]+\s+){0,2}"
    r"(?:car|van|lorry|truck|motorbike|motorcycle|scooter|taxi|vehicle)\b",
    re.IGNORECASE,
)
SPACE_RE = re.compile(r"\s+")
TAG_RE = re.compile(r"<[^>]+>")


LOW_QUALITY_ARTICLE_RE = re.compile(
    r"\b(?:has published (?:a|an) (?:crime|police|court|public[- ]safety|news) update|"
    r"the update was published by|the source item is titled|has been categorised as|"
    r"further confirmed information will be added|will update this report if the identified source|"
    r"the article remains open to correction|this automated brief does not add|"
    r"readers can use the source link)\b",
    re.IGNORECASE,
)


def is_low_quality_article(article: dict[str, Any]) -> bool:
    route = str(article.get("publication_route") or "").lower()
    if route in {"direct-crime-autopublish", "automatic-attributed-crime-fallback", "source-led-fallback"}:
        return True
    return bool(LOW_QUALITY_ARTICLE_RE.search(article_text(article)))

CATEGORY_CAPS = {
    "crime": 6,
    "events": 4,
    "traffic": 6,
    "transport": 5,
    "politics": 5,
    "education": 5,
    "sport": 4,
    "business": 5,
    "community": 5,
    "health": 5,
    "environment": 5,
    "news": 5,
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def original_publication_date(article: dict[str, Any]) -> datetime | None:
    """Return the permanent first-publication time used for freshness."""
    return parse_datetime(
        article.get("first_published_at")
        or article.get("published_at")
    )


def last_update_date(article: dict[str, Any]) -> datetime | None:
    """Return the latest edit/ingestion time without changing story age."""
    return parse_datetime(
        article.get("last_updated_at")
        or article.get("published_at")
    )


def permanent_publication_iso(article: dict[str, Any]) -> str:
    value = original_publication_date(article)
    return iso_utc(value) if value else ""


def _event_fingerprint(article: dict[str, Any]) -> str:
    """What a reader sees of an event listing; scrape times excluded."""
    import hashlib

    # Visible text only: archive_quality.apply() re-serialises content_html
    # through BeautifulSoup, which reorders attributes and changes entity
    # forms. Hashing raw markup made an unchanged listing look edited on its
    # next scrape (a fresh content_updated_at, a new dateModified and a place
    # in "Recently updated"). Markup is reduced to its words before hashing.
    def visible(value: Any) -> str:
        text = BeautifulSoup(str(value or ""), "html.parser").get_text(" ")
        return " ".join(html.unescape(text).split())

    fields = ("title", "excerpt", "content_html", "event_start_at", "event_end_at", "event_location")
    text = "\u0000".join(visible(article.get(field)) for field in fields)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def preserve_publication_dates(
    article: dict[str, Any],
    *records: dict[str, Any],
) -> dict[str, Any]:
    """Keep the earliest real publication date across updates and merges."""
    result = dict(article)
    candidates = [
        original_publication_date(record)
        for record in (article, *records)
    ]
    valid = [value for value in candidates if value is not None]
    if valid:
        first = min(valid)
        first_iso = iso_utc(first)
        result["first_published_at"] = first_iso
        result["published_at"] = first_iso
    elif result.get("published_at"):
        result["first_published_at"] = result["published_at"]

    updates = [
        last_update_date(record)
        for record in (article, *records)
    ]
    valid_updates = [value for value in updates if value is not None]
    if valid_updates:
        result["last_updated_at"] = iso_utc(max(valid_updates))
    return result


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return default


def write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)


def plain_text(value: Any) -> str:
    text = html.unescape(str(value or ""))
    text = TAG_RE.sub(" ", text)
    return SPACE_RE.sub(" ", text).strip()


def article_text(article: dict[str, Any]) -> str:
    return " ".join(
        plain_text(article.get(field))
        for field in (
            "title",
            "excerpt",
            "summary",
            "content_html",
            "event_location",
            "source_url",
        )
        if article.get(field)
    )


# article_category() is a pure function of the fields below. merge_duplicate_articles
# and _dedupe_by_url compare every record against every other and ask for the
# category on each comparison, so the classifier was re-run ~215 times per record
# (32,238 calls for a 142-record feed, ~10 minutes on an Actions runner). Memoise
# per distinct input so each record is classified once per process.
_CATEGORY_KEY_FIELDS = (
    "title",
    "excerpt",
    "summary",
    "content_html",
    "event_location",
    "source_url",
    "category",
    "source_kind",
)
_CATEGORY_CACHE: dict[tuple[str, ...], str] = {}


def _category_cache_key(article: dict[str, Any]) -> tuple[str, ...]:
    return tuple(str(article.get(field) or "") for field in _CATEGORY_KEY_FIELDS)


def clear_category_cache() -> None:
    _CATEGORY_CACHE.clear()


def article_category(article: dict[str, Any]) -> str:
    if is_reserve_feature(article):
        return normalise_feature(article)["category"]
    key = _category_cache_key(article)
    cached = _CATEGORY_CACHE.get(key)
    if cached is None:
        cached = _compute_article_category(article)
        _CATEGORY_CACHE[key] = cached
    return cached


# Headline rules (6 Nov 2026). Measured on the newest 120 stories: about 1 in
# 8 was misfiled because their text scored only one or two incidental words,
# so the rewrite's own guess stood (a flat fire filed as community on "local
# families", a child critical after a nursery incident filed as health on
# "hospital", council contract awards scattered across community and
# business). The headline names what happened, so these patterns decide first.
_HEADLINE_CRIME_RE = re.compile(
    r"\b(?:murder|manslaughter|rape|stabb\w*|shooting|robbery|burglar\w*|theft|fraud|"
    r"arrest\w*|charged|convicted|sentenced|jailed|police (?:chase|pursuit)|"
    r"high[- ]speed (?:chase|pursuit)|banned driver|drink[- ]driv\w*|drunk driver|drug[- ]driv\w*)\b",
    re.I,
)
_HEADLINE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    # Emergencies that are not crimes and not road collisions are general
    # news. Collisions stay with the traffic lexicon.
    ("news", re.compile(
        r"\b(?:escapes? (?:a )?fire|fire (?:at|in|on|breaks out|broke out)|blaze|firefighters?|fire crews?|"
        r"gas leak|explosion|evacuated|critical condition|remains? critical|"
        r"dies|died|killed|fatal|sudden death|serious(?:ly)? injur\w*)\b",
        re.I,
    )),
    # A public body awarding a contract or buying a site is a business
    # decision, whatever the contract is for.
    ("business", re.compile(
        r"\bawards? (?:a |new )?contracts?\b|\bcontract award|\b(?:completes?|agrees?|confirms?) (?:the )?purchase\b|"
        r"\bacquires?\b|\bacquisition\b",
        re.I,
    )),
    ("transport", re.compile(r"\bdriving tests?\b", re.I)),
    # A road closure for a festival is a traffic notice, not the event.
    ("traffic", re.compile(r"\b(?:road closures?|roadworks|road closed|diversions?)\b", re.I)),
    # What's On news. Since 6 Nov 2026 an events story from outside the box
    # office is kept, so the headline can file it here.
    ("events", re.compile(
        r"\b(?:panto(?:mime)?s?|comedy (?:show|night)s?|stand[- ]up|bonfire night|bonfire (?:and )?firework|"
        r"firework(?:s)? displays?|ale trails?|beer festival|festivals?|concerts?|gigs?|"
        r"switch[- ]on|christmas markets?|live music)\b",
        re.I,
    )),
)


_HEADLINE_NOT_EMERGENCY_RE = re.compile(
    r"\b(?:crash|collision|moorland|moor|grass|wildfire|waste|landfill)\b", re.I)


_MEMORIAL_DEATH_RE = re.compile(
    r"\b(?:killed|died|dies|death|crash(?:es|ed)?|collisions?|fatal\w*|lost (?:his|her|their) li(?:fe|ves))\b", re.I)


def headline_category_rule(title: str) -> str:
    title = str(title or "")
    # Blanket rule (editor, 9 Nov 2026): "emergency" in the headline is
    # Community, before every other rule (incident_rule.py).
    from incident_rule import INCIDENT_CATEGORY, is_incident_title
    if is_incident_title(title):
        return INCIDENT_CATEGORY
    # An inquest is a coroner's finding, not a criminal case ("Inquest jury
    # clears police after fatal chase"): leave it to the full-text scoring.
    if re.search(r"\binquests?\b", title, re.I):
        return ""
    if _HEADLINE_CRIME_RE.search(title):
        return "crime"
    # A tribute to someone who died is a community story, even when it names
    # the crash that took them (editor, 7 Dec 2026: the Will Place tribute for
    # a July 2024 crash was filed as Traffic). Crime words above still win.
    # Only deaths: "memorial" or "years on" alone say nothing about section.
    from aftermath import is_memorial_title
    if is_memorial_title(title) and _MEMORIAL_DEATH_RE.search(title):
        return "community"
    for category, pattern in _HEADLINE_RULES:
        # Collisions stay traffic; moorland, grass and waste-site fires stay
        # environment, wherever those words sit in the headline.
        if category == "news" and _HEADLINE_NOT_EMERGENCY_RE.search(title):
            continue
        if pattern.search(title):
            return category
    return ""


def _compute_article_category(article: dict[str, Any]) -> str:
    text = article_text(article)
    ruled = headline_category_rule(plain_text(article.get("title")))
    if ruled:
        return ruled
    if re.search(r"\b(?:kirkholt pantry|community pantry|food bank|foodbank|pantry)\b", text, re.IGNORECASE):
        return "community"
    detected = editorial_category(text, str(article.get("category") or "news"))
    if detected != "news":
        return detected
    if str(article.get("source_kind") or "").lower() == "event":
        return "events"
    return detected


def apply_category_rules(article: dict[str, Any]) -> dict[str, Any]:
    article = normalise_feature(article)
    if is_reserve_feature(article):
        return article
    if str(article.get("source_kind") or "").lower() == "event":
        # An approved ticket event's category is "events" by definition.
        # Text scoring misfiles them: the Black Dyke Band concert's only
        # category keyword was "opening" (the Town Hall's 1871 opening
        # ceremony), which scored it as business on every run, undoing any
        # repair 15 minutes later.
        article["category"] = "events"
        article["types"] = ["events"]
        return article

    # An editor's chosen category is a decision, not a guess, so keyword
    # scoring must not overrule it. scraper.py already honours this flag;
    # this function did not, and it runs later - so a hand-written article
    # filed as politics was re-scored on its own text and moved. A comment
    # piece on the mayoral result went to transport because it discusses the
    # Bee Network and Metrolink, and a festival guide went the same way on
    # the strength of its travel and parking section.
    # The incident rule is blanket: it outranks an editor lock too.
    import incident_rule
    if incident_rule.enforce(article):
        article["police_matter"] = False
        return article
    if article.get("editorial_lock"):
        locked = str(article.get("category") or "news")
        article["category"] = locked
        article["types"] = [locked]
        article["police_matter"] = bool(article.get("police_matter")) and locked == "crime"
        # NHS headlines show Rochdale Infirmary (nhs_image_rule.py).
        import nhs_image_rule
        return nhs_image_rule.apply_if_wanted(incident_rule.apply_card_if_wanted(article))

    category = article_category(article)
    article["category"] = category
    article["types"] = [category]
    if category == "crime":
        article["police_matter"] = True
    else:
        # A stale police_matter flag re-crimes the story at every merge
        # (merge_article_records treats either side's flag as crime) and
        # keeps injecting the Crimestoppers box. Once the category is
        # corrected away from crime, the flag must go with it.
        article["police_matter"] = False
    # Crashes, collisions and health emergencies: the Incident card, section kept.
    # NHS headlines show Rochdale Infirmary (nhs_image_rule.py).
    import nhs_image_rule
    return nhs_image_rule.apply_if_wanted(incident_rule.apply_card_if_wanted(article))



def is_event(article: dict[str, Any]) -> bool:
    return (
        article_category(article) == "events"
        or str(article.get("source_kind") or "").lower() == "event"
    )


def source_domain(article: dict[str, Any]) -> str:
    return (urlparse(str(article.get("source_url") or "")).hostname or "").lower().removeprefix("www.")


def approved_event_source(article: dict[str, Any]) -> bool:
    return source_domain(article) == EVENT_DOMAIN


def is_manual_event(article: dict[str, Any]) -> bool:
    """Editor-curated events (from manual_events.json) are trusted absolutely:
    they enter the events rail regardless of source domain, online/venue checks,
    or locality scoring."""
    return bool(article.get("manual_event") or article.get("editorial_lock"))


def is_manual_article(article: dict[str, Any]) -> bool:
    """Editor-written pieces from manual_articles.json, trusted the same way."""
    return bool(article.get("manual_article"))


def _needs_generated_card(article: dict[str, Any]) -> bool:
    image = str(article.get("image_url") or "").strip()
    return not image or bool(_PLACEHOLDER_IMAGE_RE.search(image))


def ensure_event_card(article: dict[str, Any]) -> None:
    """Give every event the SAME composed area/category card as other stories.

    Events are created in this module (What's Occurrin' listings and injected
    manual events) and never pass through ensure_article_images.py, so without
    this they'd keep the old static category_events.svg — a second, inconsistent
    card style. Events that already carry a real, licensed photograph are left
    untouched.
    """
    if not is_event(article) or not _needs_generated_card(article):
        return
    slug = slugify(str(article.get("slug") or article.get("title") or "event"))
    path, credit = compose_story_card(
        str(article.get("title") or ""),
        article.get("area"),
        "events",
        ARTICLE_IMAGE_DIR / f"{slug}-area-category-card.jpg",
        story_text=str(article.get("excerpt") or "") + " " + str(article.get("event_location") or ""),
    )
    article["image_url"] = path
    article["image_credit"] = credit
    article["image_credit_url"] = "" if credit != "Rochdale Daily" else "https://rochdaledaily.co.uk/"
    article["image_status"] = "area-category-card"


def inject_manual_events(
    merged: list[dict[str, Any]],
    now: datetime,
) -> list[dict[str, Any]]:
    """Merge editor-curated events into the feed just before it is written.

    manual_events.json is read-only to the pipeline, so these records can never
    be stripped by a re-run. Any auto-collected record sharing a manual event's
    id, slug, or source URL is replaced by the manual version (the editor wins).
    """
    manual = load_manual_event_records(now)
    if not manual:
        return merged
    manual_ids = {record["id"] for record in manual}
    manual_slugs = {record["slug"] for record in manual}
    manual_urls = {record["source_url"] for record in manual if record.get("source_url")}
    kept = [
        article
        for article in merged
        if str(article.get("id") or "") not in manual_ids
        and str(article.get("slug") or "") not in manual_slugs
        and str(article.get("source_url") or "") not in manual_urls
    ]
    return manual + kept


def inject_manual_articles(
    merged: list[dict[str, Any]],
    now: datetime,
) -> list[dict[str, Any]]:
    """Merge editor-written articles into the feed just before it is written.

    manual_articles.json is read-only to the pipeline, so a re-run can never
    strip these. Anything auto-collected sharing an id, slug or source URL is
    replaced by the editor's version.
    """
    manual = load_manual_article_records(now)
    if not manual:
        return merged
    manual_ids = {record["id"] for record in manual}
    manual_slugs = {record["slug"] for record in manual}
    manual_urls = {record["source_url"] for record in manual if record.get("source_url")}
    kept = []
    absorbed: dict[str, list[str]] = {}
    for article in merged:
        if (str(article.get("id") or "") not in manual_ids
                and str(article.get("slug") or "") not in manual_slugs
                and str(article.get("source_url") or "") not in manual_urls):
            kept.append(article)
            continue
        # The pipeline may have merged a newer report of the same story (a
        # later outlet's write-up of the sentencing, say) into the record the
        # editor's version now replaces. Record those sources on the editor's
        # article, unrendered, so the rewrite ledger sees the story as covered.
        # Without this, on 29 Nov 2026 a Rochdale Times report of Kyle Howard's
        # sentencing was rewritten six times in three hours, vanished each
        # time and was finally marked "missing from feed".
        owner = next(
            (r["slug"] for r in manual
             if r["id"] == str(article.get("id") or "")
             or r["slug"] == str(article.get("slug") or "")
             or (r.get("source_url") and r["source_url"] == str(article.get("source_url") or ""))),
            "",
        )
        for url in [article.get("source_url"), *(article.get("source_urls") or []),
                    *(article.get("absorbed_source_urls") or [])]:
            if url and owner:
                absorbed.setdefault(owner, [])
                if url not in absorbed[owner]:
                    absorbed[owner].append(str(url))
    if absorbed:
        manual = [dict(record) for record in manual]
        for record in manual:
            own = {record.get("source_url"), *(record.get("source_urls") or [])}
            extra = [u for u in absorbed.get(record["slug"], []) if u not in own]
            if extra:
                record["absorbed_source_urls"] = extra
    return manual + kept


def is_online_event(article: dict[str, Any]) -> bool:
    if not is_event(article):
        return False
    return bool(ONLINE_EVENT_RE.search(article_text(article)))


def has_physical_local_venue(article: dict[str, Any]) -> bool:
    location = plain_text(article.get("event_location"))
    if not location or ONLINE_EVENT_RE.search(location):
        return False
    return bool(LOCAL_EVENT_RE.search(location))


def event_is_current(article: dict[str, Any], now: datetime | None = None) -> bool:
    start = parse_datetime(article.get("event_start_at"))
    if start is None:
        return False
    reference = now or utc_now()
    # Multi-day events stay current until their end date.
    end = parse_datetime(article.get("event_end_at"))
    return max(start, end or start) >= reference - timedelta(hours=12)


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:90] or "local-event"


def stable_id(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:20]


def normalise_url(value: str) -> str:
    parsed = urlparse(str(value or "").strip())
    if not parsed.scheme or not parsed.netloc:
        return ""
    return parsed._replace(fragment="", query="").geturl().rstrip("/")


def area_from_location(location: str) -> str:
    lowered = location.lower()
    for area in (
        "littleborough", "heywood", "middleton", "milnrow", "newhey",
        "wardle", "norden", "castleton", "kirkholt", "spotland", "falinge",
        "deeplish", "bamford", "smallbridge", "firgrove", "whitworth",
        "shawclough", "healey", "hopwood", "balderstone", "rochdale",
    ):
        if re.search(rf"\b{re.escape(area)}\b", lowered):
            return area
    return "rochdale"


def _line_list(soup: BeautifulSoup) -> list[str]:
    return [
        SPACE_RE.sub(" ", line).strip()
        for line in soup.get_text("\n").splitlines()
        if SPACE_RE.sub(" ", line).strip()
    ]


def _event_detail_urls(index_html: str) -> list[str]:
    soup = BeautifulSoup(index_html, "html.parser")
    seen: set[str] = set()
    urls: list[str] = []
    for anchor in soup.select('a[href*="/event-details/"]'):
        url = normalise_url(urljoin(EVENT_SOURCE_URL, anchor.get("href", "")))
        if url and url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def _extract_event_datetime(lines: list[str]) -> tuple[datetime | None, int]:
    patterns = (
        re.compile(r"\b\d{1,2}\s+[A-Za-z]{3,9}\s+20\d{2},\s*\d{1,2}:\d{2}\b"),
        re.compile(r"\b[A-Za-z]{3}\s+\d{1,2}\s+[A-Za-z]{3}\s+20\d{2},\s*\d{1,2}:\d{2}\b"),
    )
    for index, line in enumerate(lines):
        for pattern in patterns:
            match = pattern.search(line)
            if not match:
                continue
            parsed = dateparser.parse(
                match.group(0),
                settings={
                    "TIMEZONE": "Europe/London",
                    "RETURN_AS_TIMEZONE_AWARE": True,
                    "PREFER_DATES_FROM": "future",
                },
            )
            if parsed:
                return parsed.astimezone(timezone.utc), index
    return None, -1


def _extract_event_location(lines: list[str], date_index: int) -> str:
    if date_index >= 0:
        for line in lines[date_index + 1 : date_index + 8]:
            lowered = line.lower()
            if lowered in {"about the event", "tickets", "time & location", "show more"}:
                continue
            if LOCAL_EVENT_RE.search(line) and not ONLINE_EVENT_RE.search(line):
                return line
    for line in lines:
        if LOCAL_EVENT_RE.search(line) and not ONLINE_EVENT_RE.search(line):
            if len(line) <= 180:
                return line
    return ""


def _extract_event_summary(soup: BeautifulSoup, lines: list[str]) -> str:
    paragraphs = [plain_text(node.get_text(" ", strip=True)) for node in soup.find_all("p")]
    paragraphs = [
        paragraph for paragraph in paragraphs
        if len(paragraph) >= 45
        and not ONLINE_EVENT_RE.search(paragraph)
        and "privacy" not in paragraph.lower()
        and "newsletter" not in paragraph.lower()
    ]
    if paragraphs:
        return " ".join(paragraphs[:2])[:900]

    try:
        start = next(index for index, line in enumerate(lines) if line.lower() == "about the event")
    except StopIteration:
        start = -1
    if start >= 0:
        chosen: list[str] = []
        for line in lines[start + 1 :]:
            if line.lower() in {"show more", "tickets", "share this event"}:
                break
            if len(line) >= 35:
                chosen.append(line)
            if len(chosen) == 3:
                break
        if chosen:
            return " ".join(chosen)[:900]
    return "Ticketed local event listed by What's Occurrin' Events."


def parse_event_detail(url: str, detail_html: str, now: datetime | None = None) -> dict[str, Any] | None:
    soup = BeautifulSoup(detail_html, "html.parser")
    title_node = soup.find("h1")
    title = plain_text(title_node.get_text(" ", strip=True) if title_node else "")
    if not title:
        meta = soup.find("meta", property="og:title")
        title = plain_text(meta.get("content", "") if meta else "")
    if not title:
        return None

    lines = _line_list(soup)
    event_start, date_index = _extract_event_datetime(lines)
    location = _extract_event_location(lines, date_index)
    summary = _extract_event_summary(soup, lines)
    reference = now or utc_now()

    candidate = {
        "title": title,
        "summary": summary,
        "excerpt": summary,
        "event_location": location,
        "event_start_at": iso_utc(event_start) if event_start else "",
        "source_url": url,
        "source_name": "What's Occurrin' Events",
        "source_kind": "event",
        "category": "events",
    }
    if is_online_event(candidate) or not has_physical_local_venue(candidate):
        return None
    if not event_start or event_start < reference - timedelta(hours=12):
        return None

    image_meta = soup.find("meta", property="og:image")
    source_image_candidate_url = str(image_meta.get("content", "") if image_meta else "").strip()
    # No image unless reuse is explicitly licensed. Left empty so the story card
    # is composed later; the previous static category_events.svg was the last
    # remaining piece of the retired second card style.
    image_url = ""
    area = area_from_location(location)
    scraped_at = iso_utc(reference)
    date_label = event_start.astimezone(UK_TZ).strftime("%A %-d %B %Y at %H:%M")
    safe_summary = html.escape(summary)
    safe_location = html.escape(location)
    content_html = (
        f"<p>{safe_summary}</p>"
        f"<p><strong>Date and time:</strong> {html.escape(date_label)}</p>"
        f"<p><strong>Venue:</strong> {safe_location}</p>"
        f'<p><a href="{html.escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">View details and buy tickets</a>.</p>'
    )
    event_id = stable_id(url)
    return {
        "id": event_id,
        "story_key": build_story_key(candidate),
        "title": title,
        "slug": slugify(title),
        "excerpt": summary[:320],
        "summary": summary[:320],
        "content_html": content_html,
        "area": area,
        "ward": "",
        "category": "events",
        "types": ["events"],
        "published_at": scraped_at,
        "first_published_at": scraped_at,
        "last_updated_at": scraped_at,
        "scraped_at": scraped_at,
        "image_url": image_url,
        "image_credit": "Rochdale Daily event artwork",
        "source_image_candidate_url": source_image_candidate_url,
        "source_image_reuse_status": "permission-required" if source_image_candidate_url else "",
        "event_start_at": iso_utc(event_start),
        "event_end_at": "",
        "event_location": location,
        "source_kind": "event",
        "source_name": "What's Occurrin' Events",
        "source_url": url,
        "source_names": ["What's Occurrin' Events"],
        "source_urls": [url],
        "source_count": 1,
        "sensitive_story": False,
        "police_matter": False,
        "requires_approval": False,
        "legal_disclaimer": "Event details can change. Check the organiser's ticket page before travelling.",
        "right_to_reply": "Organisers may request a correction by emailing news@rochdaledaily.co.uk.",
        "byline": "Rochdale Daily What's On",
        "status": "published",
    }


def collect_ticket_events(session: requests.Session | None = None) -> tuple[list[dict[str, Any]], str]:
    client = session or requests.Session()
    client.headers.update({
        "User-Agent": "RochdaleDaily/1.0 (+https://rochdaledaily.co.uk)",
        "Accept-Language": "en-GB,en;q=0.9",
    })
    try:
        response = client.get(EVENT_SOURCE_URL, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        urls = _event_detail_urls(response.text)
        events: list[dict[str, Any]] = []
        for url in urls[:30]:
            try:
                detail = client.get(url, timeout=REQUEST_TIMEOUT)
                detail.raise_for_status()
                event = parse_event_detail(url, detail.text)
                if event:
                    events.append(event)
            except requests.RequestException:
                continue
        return events, ""
    except requests.RequestException as exc:
        return [], str(exc)



def load_event_dates() -> dict[str, str]:
    payload = read_json(EVENT_DATES_PATH, {})
    if not isinstance(payload, dict):
        return {}
    return {
        str(key): str(value)
        for key, value in payload.items()
        if key and value
    }


def save_event_dates(dates: dict[str, str]) -> None:
    write_json_atomic(
        EVENT_DATES_PATH,
        dict(sorted(dates.items())),
    )


def earliest_known_event_date(
    ledger: dict[str, str],
    key: str,
    candidate: datetime | None,
) -> datetime | None:
    """Return the earliest date known for this event, ledger or candidate.

    The ledger is consulted independently of whatever articles.json happens
    to contain in this run's checkout, so a lost git push race against a
    concurrent workflow can never make an event's date look newer than it
    truly is — only ever confirm or correct it earlier.
    """
    ledger_value = parse_datetime(ledger.get(key))
    candidates = [value for value in (ledger_value, candidate) if value is not None]
    return min(candidates) if candidates else None


def load_blocklist() -> dict[str, list[str]]:
    payload = read_json(BLOCKLIST_PATH, {})
    if not isinstance(payload, dict):
        payload = {}
    return {
        "title_patterns": [str(value).lower() for value in payload.get("title_patterns", []) if value],
        "source_urls": [normalise_url(str(value)) for value in payload.get("source_urls", []) if value],
        "slugs": [str(value).lower() for value in payload.get("slugs", []) if value],
    }


def is_blocked_article(article: dict[str, Any], blocklist: dict[str, list[str]]) -> bool:
    title = plain_text(article.get("title")).lower()
    slug = str(article.get("slug") or "").lower()
    source_url = normalise_url(str(article.get("source_url") or ""))
    if slug and slug in set(blocklist.get("slugs", [])):
        return True
    if source_url and source_url in set(blocklist.get("source_urls", [])):
        return True
    return any(pattern and pattern in title for pattern in blocklist.get("title_patterns", []))


def cleanup_stale_article_pages(
    articles: list[dict[str, Any]],
    blocklist: dict[str, list[str]] | None = None,
) -> int:
    """Delete article pages ONLY for editorially blocklisted slugs.

    A story dropping out of the live articles.json — through freshness
    pruning, a duplicate merge, or headline/slug drift on a rewrite — must
    NOT remove its page. Published URLs stay online permanently and become
    archive background for newer entries; deleting them 404s already-indexed
    pages and destroys the site's search long tail. (The previous behaviour
    deleted every page whose slug was not in the current articles.json,
    which gave published pages a median lifespan of 4.3 hours.)

    Deletion is reserved for deliberate takedowns via the "slugs" list in
    story_blocklist.json.
    """
    if not ARTICLE_PAGES_DIR.exists():
        return 0
    blocked = {
        str(slug).lower()
        for slug in (blocklist or {}).get("slugs", [])
        if slug
    }
    if not blocked:
        return 0
    removed = 0
    for path in ARTICLE_PAGES_DIR.glob("*.html"):
        if path.stem.lower() in blocked:
            path.unlink()
            removed += 1
    return removed

def _extract_paragraphs(article: dict[str, Any]) -> list[str]:
    soup = BeautifulSoup(str(article.get("content_html") or ""), "html.parser")
    paragraphs = [plain_text(node.get_text(" ", strip=True)) for node in soup.find_all("p")]
    if not paragraphs:
        fallback = plain_text(article.get("excerpt") or article.get("summary"))
        paragraphs = [fallback] if fallback else []
    return [
        paragraph for paragraph in paragraphs
        if paragraph
        and "ongoing story" not in paragraph.lower()
        and "sources used" not in paragraph.lower()
        and not paragraph.lower().startswith("date and time:")
    ]


def _token_set(value: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", value.lower()))


def _near_duplicate_text(left: str, right: str) -> bool:
    if plain_text(left).lower() == plain_text(right).lower():
        return True
    left_tokens, right_tokens = _token_set(left), _token_set(right)
    if not left_tokens or not right_tokens:
        return False
    return len(left_tokens & right_tokens) / len(left_tokens | right_tokens) >= 0.82


def _unique_paragraphs(records: Iterable[dict[str, Any]], limit: int = 16) -> list[str]:
    output: list[str] = []
    for record in records:
        for paragraph in _extract_paragraphs(record):
            if len(paragraph) < 30:
                continue
            if any(_near_duplicate_text(paragraph, existing) for existing in output):
                continue
            output.append(paragraph)
            if len(output) >= limit:
                return output
    return output


def _ages(article: dict[str, Any]) -> set[str]:
    values: set[str] = set()
    for match in AGE_RE.finditer(article_text(article)):
        values.update(value for value in match.groups() if value)
    return values


def _genders(article: dict[str, Any]) -> set[str]:
    canonical = {
        "man": "male", "male": "male", "boy": "male", "father": "male", "dad": "male",
        "woman": "female", "female": "female", "girl": "female", "mother": "female", "mum": "female",
    }
    return {canonical[match.group(1).lower()] for match in GENDER_RE.finditer(article_text(article))}


def _vehicles(article: dict[str, Any]) -> set[str]:
    return {SPACE_RE.sub(" ", match.group(0).lower()).strip() for match in VEHICLE_RE.finditer(article_text(article))}


def extended_incident_match(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Add age/vehicle support without using ethnicity as an identity signal."""
    if not categories_compatible(left, right) or hours_apart(left, right) > 72:
        return False
    shared_incidents = incident_tokens(left) & incident_tokens(right)
    if not shared_incidents:
        return False

    left_precise, right_precise = precise_locations(left), precise_locations(right)
    if left_precise and right_precise:
        shared_location = left_precise & right_precise
    else:
        shared_location = incident_locations(left) & incident_locations(right)
    if not shared_location:
        return False

    shared_people = named_entities(left) & named_entities(right)
    shared_ages = _ages(left) & _ages(right)
    shared_genders = _genders(left) & _genders(right)
    shared_vehicles = _vehicles(left) & _vehicles(right)

    if shared_people or shared_vehicles:
        return True
    return bool(shared_ages and shared_genders)


def records_match(left: dict[str, Any], right: dict[str, Any]) -> bool:
    # Official keyed records (FSA ratings) are one story per record, whatever the wording.
    left_key, right_key = keyed_record_identity(left), keyed_record_identity(right)
    if left_key and right_key:
        return left_key == right_key
    person_match = missing_person_match(left, right)
    if person_match is not None:
        return person_match
    return (
        build_story_key(left) == build_story_key(right)
        or same_story(left, right)
        or extended_incident_match(left, right)
    )


def _timeline_label(article: dict[str, Any]) -> str:
    value = parse_datetime(article.get("published_at") or article.get("scraped_at"))
    if value is None:
        return "Date unavailable"
    return value.astimezone(UK_TZ).strftime("%-d %B %Y, %H:%M %Z")


_ONGOING_LABEL_RE = re.compile(r'<p class="ongoing-label">.*?</p>', re.S)
_TIMELINE_RE = re.compile(r"<h2>\s*Update timeline\s*</h2>.*", re.S)
_LATEST_SECTION_RE = re.compile(r"<h2>\s*Latest update\s*</h2>(.*?)(?=<h2>|$)", re.S)
_MERGE_HEADING_RE = re.compile(r"<h2>\s*(?:Latest update|Earlier developments)\s*</h2>", re.S)
_FIRST_PARAGRAPH_RE = re.compile(r"\s*<p>(.*?)</p>", re.S)


def _canonical_body(record: dict[str, Any], overview: str = "") -> str:
    """Return a record's article body with any previous merge scaffolding removed.

    merge_group writes its output back into content_html, and the next run
    reads that same field. So a story that has been merged once arrives at the
    next merge already carrying an ONGOING banner, Latest/Earlier headings and
    a timeline. Reusing that body verbatim reprints the duplication forever and
    compounds the source count - which is how a single story reached ninety
    combined updates.

    Where the old structure is present, the "Latest update" section is the most
    recent source's own account, so that is what survives; the "Earlier
    developments" pile is the duplication and is dropped. Once no stored body
    carries the old headings this branch stops firing on its own.
    """
    body = str(record.get("content_html") or "")
    if not body:
        return ""

    body = _ONGOING_LABEL_RE.sub("", body)
    body = _TIMELINE_RE.sub("", body)

    section = _LATEST_SECTION_RE.search(body)
    if section:
        body = section.group(1)
    else:
        body = _MERGE_HEADING_RE.sub("", body)

    body = body.strip()

    # Drop a leading paragraph that merely restates the standfirst.
    if overview:
        first = _FIRST_PARAGRAPH_RE.match(body)
        if first and plain_text(first.group(1)).strip() == overview.strip():
            body = body[first.end():].strip()

    return body


def merge_group(group: list[dict[str, Any]]) -> dict[str, Any]:
    if len(group) == 1:
        single = preserve_publication_dates(dict(group[0]))
        single["story_key"] = build_story_key(single)
        return single

    ordered = sorted(
        group,
        key=lambda item: parse_datetime(item.get("published_at")) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    merged = dict(group[0])
    for record in group[1:]:
        merged = merge_article_records(merged, record)

    merged["title"] = strip_publisher_suffix(str(merged.get("title") or ordered[0].get("title") or "Local news update"))
    paragraphs = _unique_paragraphs(ordered)
    overview = plain_text(merged.get("excerpt") or merged.get("summary") or (paragraphs[0] if paragraphs else ""))
    update_count = max(
        len(group),
        int(merged.get("source_count") or 1),
        int(merged.get("update_count") or 1),
    )
    updated = max(
        (parse_datetime(item.get("published_at") or item.get("scraped_at")) for item in group),
        default=utc_now(),
        key=lambda value: value or datetime.min.replace(tzinfo=timezone.utc),
    ) or utc_now()

    # The body is the newest record's own article, not a pool of paragraphs
    # sliced into "Latest update" and "Earlier developments" buckets.
    #
    # Those headings asserted a chronology the slice never produced. Each
    # record already contains a complete account of the story, so with two
    # sources the first four pooled paragraphs were source one's whole
    # article and the next eight were source two's whole article. Readers
    # got the same events twice under headings implying they were separate
    # developments - and where the two sources characterised something
    # differently, the page carried both characterisations of one fact.
    #
    # The overview is no longer emitted as a paragraph either: the article
    # template already renders `excerpt` as the standfirst, so writing it
    # into the body printed the same sentence twice on every merged page.
    #
    # Selecting one coherent article does lose detail that appeared only in
    # the other records. That is deliberate and it is a real cost: a shorter
    # accurate article beats a longer duplicated one. Recovering that detail
    # properly means regenerating a single body from every source record in
    # editorial_upgrade.py, which is where it belongs. This function has no
    # model and cannot write; it can only choose.
    body = ""
    for record in ordered:
        body = _canonical_body(record, overview)
        if body:
            break

    parts = [
        f'<p class="ongoing-label"><strong>ONGOING STORY</strong> — Updated {html.escape(updated.astimezone(UK_TZ).strftime("%-d %B %Y at %H:%M %Z"))}. {update_count} source updates have been combined into this article.</p>'
    ]
    if body:
        parts.append(body)

    parts.append("<h2>Update timeline</h2><ul>")
    seen_timeline: set[tuple[str, str]] = set()
    for record in ordered:
        label = _timeline_label(record)
        title = strip_publisher_suffix(str(record.get("title") or "Update"))
        key = (label, title.lower())
        if key in seen_timeline:
            continue
        seen_timeline.add(key)
        parts.append(f"<li><strong>{html.escape(label)}:</strong> {html.escape(title)}</li>")
    parts.append("</ul>")

    merged["content_html"] = "".join(parts)
    merged["excerpt"] = overview[:320] if overview else plain_text(merged.get("excerpt"))[:320]
    merged["summary"] = merged["excerpt"]
    merged["is_ongoing"] = True
    merged["ongoing_label"] = "ONGOING"
    merged["update_count"] = update_count
    merged["last_updated_at"] = iso_utc(updated)
    merged = preserve_publication_dates(merged, *group)
    merged["story_key"] = build_story_key(merged)
    return merged


def _two_editor_articles(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Two of the editor's own articles are separate stories by her decision.

    story_identity._records_match has refused these merges since 4 Nov 2026,
    but the two loops in this file did not. Measured on the live feed of
    15 Nov 2026: this step grouped 64 of her articles into 26 groups on every
    run (a road reopening with a girls' rugby session and a community cafe;
    six unrelated crime stories). 43 of the 66 pairs matched because both
    cite the same bare homepage as their source - facebook.com, gmp.police.uk
    - which story_similarity scores as the same link, 1.0. A later step put
    her articles back, so none was lost, but an automated story matching such
    a group would have been. An automated copy may still fold into hers.
    """
    return is_editor_record(left) and is_editor_record(right)


def _mergeable(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Decide whether two feed records are the same story.

    Ticket events have canonical per-event URLs on the approved feed, so an
    event record is only ever the same event as another when the URLs match.
    Fuzzy matching is disabled for them: same-venue events share boilerplate
    ("Live Music, Great Food…"), which chained Oktoberfest, Pure 80s,
    Monsters of Rock and the Littlebrewer Ale Festival into a single record
    on the live site.
    """
    # A briefing lists the day's stories, so its text matches each of them.
    # story_identity._records_match already refused these merges, but this
    # loop did not: on 7-8 Nov the Baguley Crescent fire and both Lonsdale
    # Court fire reports were folded into Morning Briefings and their pages
    # took the briefing's title. A roundup is only ever the same as itself.
    if _is_roundup_like(left) or _is_roundup_like(right):
        return any(left.get(f) and left.get(f) == right.get(f) for f in ("id", "slug"))
    if _two_editor_articles(left, right):
        return any(left.get(f) and left.get(f) == right.get(f) for f in ("id", "slug"))
    left_event = is_event(left)
    right_event = is_event(right)
    if left_event or right_event:
        if not (left_event and right_event):
            return False
        left_url = normalise_url(str(left.get("source_url") or ""))
        right_url = normalise_url(str(right.get("source_url") or ""))
        return bool(left_url) and left_url == right_url
    return records_match(left, right)



# --------------------------------------------------------------------------
# Per-story memo for the duplicate clustering loops (9 Nov 2026)
# --------------------------------------------------------------------------
# merge_duplicate_articles and _dedupe_by_url compare every pair of stories
# (~580 stories = ~168,000 pairs). Each comparison re-derived BOTH stories'
# story key, named entities, tokens and plain text from scratch, so one
# story's HTML was re-parsed hundreds of times. Profiled on real data:
# 187 of 270 seconds of the front-page pipeline, which runs twice in every
# push-race rebuild - the rebuild took ~13 minutes and lost to the next
# commit on main, so scrapes were thrown away (12:00 and 12:16 runs, 9 Nov).
#
# Inside these loops the stories are never changed, and every function listed
# is a pure function of one story, so each value is computed once per story
# and the answers are identical. The cache exists only while a loop runs.
_MEMO_STORY_FUNCTIONS = (
    "text_fields", "combined_text", "named_entities", "primary_entity", "missing_person_report",
    "_story_subject_parts", "build_story_key", "title_tokens", "content_tokens", "subject_tokens",
    "incident_tokens", "precise_locations", "incident_locations",
)
_MEMO_PIPELINE_FUNCTIONS = (
    "article_text", "plain_text", "article_category", "is_event", "build_story_key", "named_entities",
    "incident_locations", "incident_tokens", "precise_locations", "_ages", "_genders", "_vehicles",
)


def _memo_one(function):
    cache: dict[Any, tuple[Any, Any]] = {}

    def wrapper(item, *args, **kwargs):
        if isinstance(item, dict):
            key = (id(item), args, tuple(sorted(kwargs.items())))
        elif isinstance(item, str):
            key = ("s", item, args, tuple(sorted(kwargs.items())))
        else:
            return function(item, *args, **kwargs)
        hit = cache.get(key)
        # The item is kept in the entry, so its id cannot be reused by another.
        if hit is None or (isinstance(item, dict) and hit[0] is not item):
            hit = (item, function(item, *args, **kwargs))
            cache[key] = hit
        value = hit[1]
        # Callers get their own copy of a mutable result.
        if isinstance(value, (set, list, dict)):
            return value.copy()
        return value

    wrapper.__wrapped__ = function
    return wrapper


@contextmanager
def _story_memo():
    import sys
    import story_identity as _si
    targets = [(_si, name) for name in _MEMO_STORY_FUNCTIONS]
    targets += [(sys.modules[__name__], name) for name in _MEMO_PIPELINE_FUNCTIONS]
    saved = []
    for module, name in targets:
        original = getattr(module, name, None)
        if callable(original):
            saved.append((module, name, original))
            setattr(module, name, _memo_one(original))
    try:
        yield
    finally:
        for module, name, original in reversed(saved):
            setattr(module, name, original)


def merge_duplicate_articles(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse duplicate records using complete-linkage clustering.

    A record only joins a cluster when it matches EVERY existing member.
    This mirrors story_identity.dedupe_article_records: transitive
    (union-find) clustering was removed there because a single contaminated
    bridge record chained unrelated stories together on every run, but this
    function kept the union-find variant and reproduced the same defect on
    the front-page feed. The feed is small, so O(n²) is harmless.
    """
    records = [dict(item) for item in items]
    clusters: list[list[dict[str, Any]]] = []
    with _story_memo():
        for record in records:
            best_cluster: list[dict[str, Any]] | None = None
            best_size = 0
            for cluster in clusters:
                if len(cluster) > best_size and all(
                    _mergeable(record, member) for member in cluster
                ):
                    best_cluster = cluster
                    best_size = len(cluster)
            if best_cluster is None:
                clusters.append([record])
            else:
                best_cluster.append(record)
    return [merge_group(cluster) for cluster in clusters]


def _event_identity_trustworthy(previous: dict[str, Any]) -> bool:
    """Only inherit id/slug from a previous record whose identity is sane.

    Identity carry-over keeps an event's URL stable across re-scrapes, but
    it also perpetuates corruption forever: after the union-find merge
    fused several events, a fresh Monsters of Rock scrape inherited the
    Littlebrewer Ale Festival's slug and id from the contaminated record it
    replaced, and every subsequent run re-inherited the borrowed identity.
    A previous record is trusted only when it carries a single source URL
    and its slug is the slug of its own title.
    """
    urls = [url for url in previous.get("source_urls") or [] if url]
    if len(urls) > 1:
        return False
    slug = str(previous.get("slug") or "")
    title = str(previous.get("title") or "")
    return bool(slug) and slug == slugify(title)


def clean_and_integrate_events(
    articles: list[dict[str, Any]],
    scraped_events: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    existing_approved: dict[str, dict[str, Any]] = {}
    retained: list[dict[str, Any]] = []
    kept_other_source = 0
    removed_online = 0
    removed_no_venue = 0
    event_dates = load_event_dates()
    ledger_corrections = 0

    for article in articles:
        if not is_event(article):
            retained.append(article)
            continue
        if not approved_event_source(article):
            # Editor's decision 6 Nov 2026: a story filed as events is kept
            # whatever its source. Only ticket listings from the approved
            # box office go through the listing checks below; news about an
            # event (a panto, a bonfire, a comedy night) stays on the paper
            # under Events instead of being deleted.
            retained.append(article)
            kept_other_source += 1
            continue
        if is_online_event(article):
            removed_online += 1
            continue
        if not has_physical_local_venue(article) or not event_is_current(article):
            removed_no_venue += 1
            continue
        existing_approved[normalise_url(str(article.get("source_url") or ""))] = article

    for event in scraped_events:
        key = normalise_url(str(event.get("source_url") or ""))
        previous = existing_approved.get(key)
        if previous and _event_identity_trustworthy(previous):
            event["id"] = previous.get("id") or event["id"]
            event["slug"] = previous.get("slug") or event["slug"]
            unchanged = _event_fingerprint(event) == _event_fingerprint(previous)
            event = preserve_publication_dates(event, previous)
            # A re-scrape of an unchanged listing is not an update: keep the
            # stored dates. A real change (time, venue, text) is recorded.
            if unchanged:
                event["last_updated_at"] = previous.get("last_updated_at") or event.get("published_at")
                if previous.get("content_updated_at"):
                    event["content_updated_at"] = previous["content_updated_at"]
            else:
                event["content_updated_at"] = event.get("scraped_at") or event.get("last_updated_at")
        else:
            event = preserve_publication_dates(event)
        # The ledger is the last line of defence against a lost git push
        # race: even when no trustworthy "previous" record survived in
        # THIS run's checkout of articles.json, an earlier run may already
        # have recorded this event's true first-seen date, and that
        # commit's ledger entry can outlive articles.json losing a race.
        if key:
            corrected = earliest_known_event_date(
                event_dates, key, original_publication_date(event)
            )
            if corrected is not None:
                corrected_iso = iso_utc(corrected)
                if corrected_iso != event.get("published_at"):
                    ledger_corrections += 1
                event["published_at"] = corrected_iso
                event["first_published_at"] = corrected_iso
                event_dates[key] = corrected_iso
        existing_approved[key] = event

    save_event_dates(event_dates)
    retained.extend(existing_approved.values())
    return retained, {
        "events_kept_other_source": kept_other_source,
        "online_events_rejected": removed_online,
        "events_rejected_missing_physical_local_venue": removed_no_venue,
        "approved_ticket_events": len(existing_approved),
        "event_dates_corrected_from_ledger": ledger_corrections,
    }


def _frontpage_first_published(article: dict[str, Any]) -> datetime | None:
    """Use only the permanent original publication time for freshness."""
    return original_publication_date(article)


def _age_eligible(article: dict[str, Any], cutoff: datetime) -> bool:
    # Events belong in the separate What's On feed, not the news homepage.
    if is_event(article):
        return False

    if article.get("exclude_from_frontpage") is True:
        return False

    first_published = _frontpage_first_published(article)
    if first_published is None:
        return False

    frontpage_until = parse_datetime(article.get("frontpage_until"))
    if article.get("featured") is True and frontpage_until:
        return frontpage_until >= utc_now()

    return first_published >= cutoff


def _article_rank(article: dict[str, Any], now: datetime) -> tuple[Any, ...]:
    category = article_category(article)

    first_published = (
        _frontpage_first_published(article)
        or datetime.min.replace(tzinfo=timezone.utc)
    )

    latest_update = first_published

    age_hours = max(
        0.0,
        (now - first_published).total_seconds() / 3600,
    )

    importance = {
        "crime": 100,
        "traffic": 80,
        "transport": 75,
        "politics": 72,
        "health": 70,
        "education": 65,
        "community": 60,
        "news": 58,
        "business": 55,
        "environment": 52,
        "sport": 50,
        "events": 35,
    }.get(category, 50)

    if editorial_word_count(article) >= 200 or is_event(article):
        importance += 18
    else:
        importance -= 25

    importance += min(
        6,
        int(article.get("source_count") or 1),
    )

    # Strongly demote stories according to when the story first appeared,
    # rather than resetting their age every time another source is merged.
    importance -= min(72, age_hours * 3)

    # Editor pin. arrange_frontpage() takes ranked[0] as the lead story, so a
    # first tuple element sorted ahead of everything else is all that is needed
    # to place a story at the top of the homepage by hand.
    #
    # This reuses the existing `featured` flag rather than inventing a second
    # vocabulary for the same idea. Paired with `frontpage_until` it already
    # keeps a story on the front page past the normal cutoff; now it also
    # decides where. Set both and the piece leads until the date passes.
    #
    # Deliberately a boolean, not a numeric weight: a pin is an editorial
    # decision that either applies or does not. Competing pins fall back to the
    # ordinary importance score below.
    pin_until = parse_datetime(article.get("frontpage_until"))
    pinned = bool(article.get("featured") is True and pin_until and pin_until >= now)

    feature = is_reserve_feature(article)
    return (pinned and not feature, not feature, importance, latest_update)


def _cap_selected(items: list[dict[str, Any]], target: int) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    category_counts: Counter[str] = Counter()
    ward_counts: Counter[str] = Counter()
    source_counts: Counter[str] = Counter()

    for item in items:
        category = category_key(item)
        ward = ward_for_item(item) or "borough-wide"
        source = source_key(item)
        if category_counts[category] >= CATEGORY_CAPS.get(category, 5):
            continue
        if source_counts[source] >= 4:
            continue
        if ward_counts[ward] >= 3 and len({ward_for_item(x) for x in selected if ward_for_item(x)}) < 10:
            continue
        selected.append(item)
        category_counts[category] += 1
        ward_counts[ward] += 1
        source_counts[source] += 1
        if len(selected) >= target:
            return selected

    # Relax ward/source caps before relaxing category caps.
    for item in items:
        if item in selected:
            continue
        category = category_key(item)
        if category_counts[category] >= CATEGORY_CAPS.get(category, 5):
            continue
        selected.append(item)
        category_counts[category] += 1
        if len(selected) >= target:
            return selected

    for item in items:
        if item not in selected:
            selected.append(item)
        if len(selected) >= target:
            break
    return selected


def arrange_frontpage(items: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    if not items:
        return []
    ranked = sorted(items, key=lambda item: _article_rank(item, now), reverse=True)
    lead = ranked[0]
    remaining = ranked[1:]
    by_category: dict[str, deque[dict[str, Any]]] = defaultdict(deque)
    for item in remaining:
        by_category[category_key(item)].append(item)

    category_order = deque(
        category for category in PUBLISH_CATEGORIES
        if by_category.get(category)
    )
    arranged = [lead]
    while category_order:
        category = category_order.popleft()
        queue = by_category[category]
        if queue:
            arranged.append(queue.popleft())
        if queue:
            category_order.append(category)

    arranged = [a for a in arranged if not is_reserve_feature(a)] + [a for a in arranged if is_reserve_feature(a)]
    for index, article in enumerate(arranged):
        article["frontpage_rank"] = index
        article["frontpage_priority"] = max(1, 1000 - index)
        if index == 0:
            article["slot"] = "lead"
        elif index == 1:
            article["slot"] = "secondary-1"
        elif index == 2:
            article["slot"] = "secondary-2"
        else:
            article["slot"] = ""
    return arranged


def select_frontpage(articles: list[dict[str, Any]], now: datetime | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    reference = now or utc_now()
    base = [
        article for article in articles
        if str(article.get("status") or "published") == "published"
        and not is_job_or_career_post(article)
    ]
    primary_cutoff = reference - timedelta(days=PRIMARY_DAYS)
    fallback_cutoff = reference - timedelta(days=FALLBACK_DAYS)

    primary = [
        article
        for article in base
        if _age_eligible(article, primary_cutoff)
    ]
    fallback = [
        article
        for article in base
        if _age_eligible(article, fallback_cutoff)
    ]

    # Prefer the last 24 hours, but use the wider fallback window whenever
    # it is needed to fill the requested front-page capacity.
    pool = primary if len(primary) >= FRONTPAGE_TARGET else fallback
    pool = sorted(pool, key=lambda item: _article_rank(item, reference), reverse=True)

    longform_pool = [
        item for item in pool
        if is_event(item) or editorial_word_count(item) >= 200
    ]
    if len(longform_pool) >= min(FRONTPAGE_TARGET, len(pool)):
        pool = longform_pool

    balanced, diagnostics = balanced_select(
        pool,
        limit=min(FRONTPAGE_TARGET, len(pool)),
        max_per_source=4,
        max_per_category=6,
    )
    target = min(FRONTPAGE_TARGET, len(pool))
    capped = _cap_selected(
        balanced + [item for item in pool if item not in balanced],
        target,
    )
    capped = enforce_category_minimums(
        capped,
        pool,
        target,
        category_key,
        DEFAULT_CATEGORY_MINIMUMS,
    )
    arranged = arrange_frontpage(capped, reference)
    diagnostics = dict(diagnostics)
    diagnostics.update({
        "pool_size": len(pool),
        "primary_pool_size": len(primary),
        "selection_window_days": PRIMARY_DAYS if len(primary) >= FRONTPAGE_TARGET else FALLBACK_DAYS,
        "frontpage_count": len(arranged),
        "selected_by_category": dict(Counter(category_key(item) for item in arranged)),
        "selected_by_ward": dict(Counter(ward_for_item(item) or "borough-wide" for item in arranged)),
        "selected_by_source": dict(Counter(source_key(item) for item in arranged)),
    })
    return arranged, diagnostics


def build_category_archives(
    articles: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Build complete category archives without pruning older stories."""
    archives: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for article in articles:
        if str(article.get("status") or "published").lower() != "published":
            continue
        if is_event(article):
            continue
        archives[article_category(article)].append(article)

    for items in archives.values():
        items.sort(
            key=lambda item: original_publication_date(item)
            or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
    return dict(archives)


def build_area_archives(
    articles: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Build complete town/area archives without pruning older stories."""
    archives: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for article in articles:
        if str(article.get("status") or "published").lower() != "published":
            continue
        if is_event(article):
            continue
        area = str(article.get("area") or "rochdale").strip().lower()
        archives[area or "rochdale"].append(article)

    for items in archives.values():
        items.sort(
            key=lambda item: original_publication_date(item)
            or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
    return dict(archives)


def write_archive_views(
    articles: list[dict[str, Any]],
    approved_events: list[dict[str, Any]],
    generated_at: str,
) -> None:
    """Write derived archive feeds while leaving articles.json intact."""
    for category, items in build_category_archives(articles).items():
        write_json_atomic(
            CATEGORY_ARCHIVE_DIR / f"{category}.json",
            {
                "generated_at": generated_at,
                "category": category,
                "count": len(items),
                "articles": items,
            },
        )

    import category_latest
    category_latest.write(CATEGORY_ARCHIVE_DIR.parent.parent, articles, generated_at)

    for area, items in build_area_archives(articles).items():
        write_json_atomic(
            AREA_ARCHIVE_DIR / f"{area}.json",
            {
                "generated_at": generated_at,
                "area": area,
                "count": len(items),
                "articles": items,
            },
        )

    write_json_atomic(
        WHATS_ON_PATH,
        {
            "generated_at": generated_at,
            "count": len(approved_events),
            "events": approved_events,
            "event_source": EVENT_SOURCE_URL,
        },
    )


FRONTPAGE_TITLE_STOPWORDS = {
    "a", "an", "the", "to", "for", "of", "in", "on", "at", "and", "or",
    "is", "are", "was", "were", "be", "been", "being", "will", "would",
    "could", "should", "set", "scheduled", "take", "takes", "taking",
    "place", "planned", "plans", "due", "latest", "update", "updates",
}


def _frontpage_title_tokens(article: dict[str, Any]) -> set[str]:
    """Return the meaningful words used to compare front-page headlines."""
    title = strip_publisher_suffix(
        plain_text(article.get("title") or "")
    ).lower()
    return {
        token
        for token in re.findall(r"[a-z0-9]+", title)
        if len(token) > 1 and token not in FRONTPAGE_TITLE_STOPWORDS
    }


def _same_frontpage_story(
    left: dict[str, Any],
    right: dict[str, Any],
) -> bool:
    """Catch duplicate stories that were assigned different categories."""
    # A briefing is never a duplicate of a story it lists (see _mergeable).
    if _is_roundup_like(left) or _is_roundup_like(right):
        return any(left.get(f) and left.get(f) == right.get(f) for f in ("id", "slug"))
    if _two_editor_articles(left, right):
        return any(left.get(f) and left.get(f) == right.get(f) for f in ("id", "slug"))
    person_match = missing_person_match(left, right)
    if person_match is not None:
        return person_match
    left_event = is_event(left)
    right_event = is_event(right)

    # Approved ticket events remain separate unless their canonical URLs match.
    if left_event or right_event:
        if not (left_event and right_event):
            return False
        left_url = normalise_url(str(left.get("source_url") or ""))
        right_url = normalise_url(str(right.get("source_url") or ""))
        return bool(left_url and left_url == right_url)

    left_key = str(
        left.get("story_key") or build_story_key(left)
    ).lower()
    right_key = str(
        right.get("story_key") or build_story_key(right)
    ).lower()
    if left_key and left_key == right_key:
        return True

    left_area = str(left.get("area") or "rochdale").lower()
    right_area = str(right.get("area") or "rochdale").lower()

    # A borough-wide Rochdale record may match a more specific township record.
    if (
        left_area != right_area
        and "rochdale" not in {left_area, right_area}
    ):
        return False

    if hours_apart(left, right) > 72:
        return False

    left_tokens = _frontpage_title_tokens(left)
    right_tokens = _frontpage_title_tokens(right)
    smaller_title = min(len(left_tokens), len(right_tokens))
    shared_tokens = left_tokens & right_tokens

    return (
        smaller_title >= 3
        and len(shared_tokens) >= 3
        and len(shared_tokens) / smaller_title >= 0.80
    )


def _dedupe_by_slug(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One record per page address. Two records with one slug can only render
    one page, so they are the same record and are combined.

    Measured 4 Nov 2026: the live ticket-event import added an event copy of
    "Rock Classics by Candlelight" under the existing article's id and slug;
    articles.json was written with both and the SEO feed gate failed main.
    """
    order: list[str] = []
    by_slug: dict[str, dict[str, Any]] = {}
    unslugged: list[dict[str, Any]] = []
    for item in items:
        slug = str(item.get("slug") or "")
        if not slug:
            unslugged.append(item)
            continue
        if slug in by_slug:
            by_slug[slug] = merge_article_records(by_slug[slug], item)
        else:
            by_slug[slug] = item
            order.append(slug)
    return [by_slug[slug] for slug in order] + unslugged


def _dedupe_by_url(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Final cross-category duplicate protection for the published feeds."""
    clusters: list[list[dict[str, Any]]] = []

    with _story_memo():
        for item in items:
            matching_cluster = next(
                (
                    cluster
                    for cluster in clusters
                    if all(
                        _same_frontpage_story(item, existing)
                        for existing in cluster
                    )
                ),
                None,
            )

            if matching_cluster is None:
                clusters.append([item])
            else:
                matching_cluster.append(item)

    return [merge_group(cluster) for cluster in clusters]


def update_status(status: dict[str, Any], payload: dict[str, Any]) -> None:
    status.update(payload)
    write_json_atomic(STATUS_PATH, status)


def main() -> int:
    now = utc_now()
    articles = read_json(ARTICLES_PATH, [])
    if not isinstance(articles, list):
        raise RuntimeError("articles.json must contain a JSON list")
    blocklist = load_blocklist()
    blocked_before_processing = sum(1 for article in articles if is_blocked_article(article, blocklist))
    articles = [article for article in articles if not is_blocked_article(article, blocklist)]
    low_quality_before_processing = sum(1 for article in articles if is_low_quality_article(article))
    articles = [article for article in articles if not is_low_quality_article(article)]
    articles = [apply_category_rules(article) for article in articles]

    events, event_error = collect_ticket_events()
    cleaned, event_diagnostics = clean_and_integrate_events(articles, events)
    cleaned = [apply_category_rules(article) for article in cleaned]
    merged = merge_duplicate_articles(cleaned)
    merged = [apply_category_rules(article) for article in merged]
    merged = _dedupe_by_url(merged)

    # Recalculate category after cross-category duplicates have been combined.
    merged = [preserve_publication_dates(apply_category_rules(article)) for article in merged]
    # Inject editor-curated events (manual_events.json) after all automatic
    # filtering and immediately before articles.json is written, so they reach
    # both the feed and the events rail and can never be filtered out.
    merged = inject_manual_events(merged, now)
    merged = inject_manual_articles(merged, now)
    # Enforce the cards-only contract AFTER manual/event injection and BEFORE
    # articles.json, frontpage, area/category archives, or article pages are
    # derived. This prevents manual records, remote URLs and the legacy
    # assets/article-images event-card path from re-entering public output.
    merged = [normalise_feature(article) for article in merged]
    for article in merged:
        if str(article.get("status") or "published").lower() == "published":
            enforce_article(article, Path.cwd())
    merged = _dedupe_by_slug(merged)
    # One story, one page (editor, 10 Nov 2026): the pipeline's own copy of a
    # story the editor has already published leaves the feed here, before any
    # front page, section, briefing or Facebook post is derived from it.
    merged, editorial_twins = split_editorial_twins(merged)
    merged.sort(
        key=lambda article: original_publication_date(article)
        or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    # No banned link (gambling, betting, piracy, denied outlets) is ever
    # written to the live feed, from any record, manual or automated.
    import link_ban
    merged = link_ban.strip_value(merged)
    link_ban.recount_sources(merged)
    write_json_atomic(ARTICLES_PATH, merged)
    twin_report = retire_twins(
        editorial_twins,
        pages_dir=ARTICLE_PAGES_DIR,
        redirects_path=ARTICLES_PATH.parent / "_redirects",
        ledger_path=ARTICLES_PATH.parent / "rewrite_ledger.json",
    )
    if editorial_twins:
        print(f"Editorial twins removed: {twin_report}")
    stale_article_pages_removed = cleanup_stale_article_pages(merged, blocklist)

    frontpage, coverage = select_frontpage(merged, now)
    # Never restore yesterday's front page merely to meet a numerical minimum.
    # A smaller genuinely recent homepage is preferable to stale news being
    # presented as current. Older stories remain available in archive views.
    coverage["frontpage_minimum_met"] = len(frontpage) >= FRONTPAGE_MIN

    approved_events = [
        article for article in merged
        if is_event(article)
        and event_is_current(article, now)
        and (
            is_manual_event(article)
            or is_manual_article(article)
            or (
                approved_event_source(article)
                and not is_online_event(article)
                and has_physical_local_venue(article)
            )
        )
    ]
    approved_events.sort(
        key=lambda article: parse_datetime(article.get("event_start_at")) or datetime.max.replace(tzinfo=timezone.utc)
    )
    write_archive_views(merged, approved_events, iso_utc(now))

    crime_headlines = [
        article.get("title") for article in frontpage
        if (article_category(article) == "crime" or article.get("breaking_news")) and article.get("title")
    ][:5]
    payload = {
        "generated_at": iso_utc(now),
        "minimum_articles": FRONTPAGE_MIN,
        "target_articles": FRONTPAGE_TARGET,
        "count": len(frontpage),
        "breaking": "     •     BREAKING     •     ".join(crime_headlines),
        "articles": frontpage,
        # The homepage's "Next seven days" filter reads this list; at 12 the
        # nearest dozen crowded out the rest of the week once December filled
        # up (29 Nov 2026: 17 new listings, most not visible).
        "events": approved_events[:40],
        "coverage": coverage,
        "event_source": EVENT_SOURCE_URL,
        "online_events_rejected": True,
    }
    write_json_atomic(FRONTPAGE_PATH, payload)

    status = read_json(STATUS_PATH, {})
    if not isinstance(status, dict):
        status = {}
    update_status(status, {
        "frontpage_generated_at": iso_utc(now),
        "frontpage_article_count": len(frontpage),
        "frontpage_minimum_met": len(frontpage) >= FRONTPAGE_MIN,
        "frontpage_coverage": coverage,
        "event_ticket_source": EVENT_SOURCE_URL,
        "event_ticket_source_error": event_error,
        "ticket_events_collected_this_run": len(events),
        **event_diagnostics,
        "duplicate_articles_after_postprocessing": len(merged),
        "blocked_articles_removed": blocked_before_processing,
        "low_quality_articles_removed": low_quality_before_processing,
        "stale_article_pages_removed": stale_article_pages_removed,
        "online_events_allowed": False,
        "automated_event_sources_allowed": [EVENT_DOMAIN],
        "category_archive_count": len(build_category_archives(merged)),
        "area_archive_count": len(build_area_archives(merged)),
        "whats_on_event_count": len(approved_events),
    })
    print(
        f"Front page: {len(frontpage)} unique balanced stories; "
        f"approved physical ticket events: {len(approved_events)}; "
        f"archive records after merging: {len(merged)}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
