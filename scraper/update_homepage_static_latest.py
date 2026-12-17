#!/usr/bin/env python3
"""Keep crawlable homepage Latest-news links in the committed HTML.

The homepage JavaScript still replaces this fallback with the live/filterable feed
for human readers. This committed fallback exists so search engines, link previews,
text browsers and readers with failed/disabled JavaScript can discover recent
journalism directly from the homepage.

Crucially, this block is *Latest news*, not an archive. It therefore uses the same
14-hour freshness ceiling as the newsroom. Older useful journalism belongs in the
separate weekly-news layer rather than being presented to crawlers as current.

The same lightweight refresh also removes any legacy inline base64 masthead logo.
The real logo already exists as a cacheable static asset, so embedding roughly
140 KB of PNG data inside the HTML makes every homepage response unnecessarily
large and prevents the browser from caching the logo independently.

It also keeps the homepage category filter compatible with genuinely cross-desk
stories. ``category`` remains the primary section for backwards compatibility,
while optional ``categories`` / ``secondary_category`` values are preserved so a
single canonical article can appear under more than one reader-facing filter.
"""
from __future__ import annotations

import html
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"
ARTICLES = ROOT / "articles.json"
START = "<!-- STATIC_LATEST_START -->"
END = "<!-- STATIC_LATEST_END -->"
MAX_STORIES = 12
LATEST_MAX_AGE_HOURS = 14
SPORT_PREVIEW_MAX_HOURS = 8
LOCAL_TZ = ZoneInfo("Europe/London")

UTILITY_TITLE_PATTERNS = (
    re.compile(r"\blive (?:bus|tram|train) departures?\b", re.I),
    re.compile(r"\bcontact (?:details|information)\b", re.I),
)
UTILITY_URL_PATTERNS = (
    re.compile(r"/live-departures/", re.I),
    re.compile(r"/contact-us/[^?#]*(?:contact|details)", re.I),
)
SPORT_PREVIEW_PATTERN = re.compile(
    r"\b(?:today|this afternoon|this evening|kick[ -]?off|fixture|faces?|match preview)\b",
    re.I,
)
TODAY_DEADLINE_PATTERN = re.compile(
    r"\b(?:until|by|before)\s+(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>am|pm)\s+today\b",
    re.I,
)

INLINE_MASTHEAD_LOGO_RE = re.compile(
    r'(<img\s+class="brand-logo"\s+src=")data:image/(?:png|webp|jpeg);base64,[^"]+("[^>]*>)',
    re.I,
)
MASTHEAD_LOGO_PATH = "/assets/img/logo.png"


def externalise_inline_masthead_logo(text: str) -> str:
    """Replace a legacy inline masthead image with the cacheable static logo."""
    return INLINE_MASTHEAD_LOGO_RE.sub(
        lambda match: f'{match.group(1)}{MASTHEAD_LOGO_PATH}{match.group(2)}',
        text,
        count=1,
    )


def enable_multi_category_homepage(text: str) -> str:
    """Teach the committed homepage JS to honour cross-desk category metadata.

    ``index.html`` contains its live-feed renderer inline. Rather than duplicating
    an article record (and therefore creating duplicate cards/URLs), this small,
    exact patch preserves a primary category plus any optional secondary values.
    The replacements are idempotent and deliberately narrow: if the surrounding
    homepage code changes, a warning is emitted instead of performing a broad or
    speculative rewrite.
    """
    patches = [
        (
            "multi-category normalisation",
            '''      const category = String(\n        article.category ||\n        (Array.isArray(article.types) && article.types[0]) ||\n        article.section ||\n        "news"\n      ).toLowerCase();\n\n      const body = articleBody(article);''',
            '''      const category = String(\n        article.category ||\n        (Array.isArray(article.types) && article.types[0]) ||\n        article.section ||\n        "news"\n      ).toLowerCase();\n      const categories = Array.from(new Set(\n        [category]\n          .concat(Array.isArray(article.categories) ? article.categories : [])\n          .concat(article.secondary_category ? [article.secondary_category] : [])\n          .concat(Array.isArray(article.secondary_categories) ? article.secondary_categories : [])\n          .map(value => String(value || "").trim().toLowerCase())\n          .filter(Boolean)\n      ));\n\n      const body = articleBody(article);''',
        ),
        (
            "normalised article category list",
            '''        kicker: stripMarkdownText(article.kicker || article.section || category || "News"),\n        category,\n        area: String(article.area || "rochdale").toLowerCase(),''',
            '''        kicker: stripMarkdownText(article.kicker || article.section || category || "News"),\n        category,\n        categories,\n        area: String(article.area || "rochdale").toLowerCase(),''',
        ),
        (
            "desktop category filtering",
            '''        const categoryMatch = activeCategory === "all" || story.category === activeCategory;''',
            '''        const categoryMatch = activeCategory === "all" || story.categories.includes(activeCategory);''',
        ),
        (
            "mobile category picking",
            '''          .filter(story => section.categories.includes(story.category) && !used.has(story.id))''',
            '''          .filter(story => story.categories.some(category => section.categories.includes(category)) && !used.has(story.id))''',
        ),
        (
            "mobile category totals",
            '''        const total = list.filter(story => section.categories.includes(story.category)).length;''',
            '''        const total = list.filter(story => story.categories.some(category => section.categories.includes(category))).length;''',
        ),
    ]

    updated = text
    for label, old, new in patches:
        if new in updated:
            continue
        if old not in updated:
            print(f"WARNING: homepage {label} anchor not found; leaving that part unchanged.")
            continue
        updated = updated.replace(old, new, 1)
    return updated


def parse_dt(value: object) -> datetime:
    text = str(value or "").strip()
    if not text:
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_utility_not_news(row: dict) -> bool:
    """Return True for obvious machine-discovered service/utility endpoints."""
    if row.get("manual_article") is True or str(row.get("source_kind") or "").lower() == "editorial":
        return False
    title = str(row.get("title") or "")
    urls = [str(row.get("source_url") or "")]
    raw_urls = row.get("source_urls") or []
    if isinstance(raw_urls, list):
        urls.extend(str(url) for url in raw_urls)
    return any(pattern.search(title) for pattern in UTILITY_TITLE_PATTERNS) or any(
        pattern.search(url) for url in urls for pattern in UTILITY_URL_PATTERNS
    )


def is_expired_today_deadline(row: dict, now: datetime | None = None) -> bool:
    """Keep expired automated same-day offers/notices out of crawler-facing Latest.

    "Today" is anchored to the story's publication date. Otherwise an offer that
    expired yesterday at 6pm would appear valid again after midnight until 6pm on
    the following day.
    """
    if row.get("manual_article") is True or str(row.get("source_kind") or "").lower() == "editorial":
        return False
    text = " ".join(str(row.get(key) or "") for key in ("title", "excerpt", "summary"))
    match = TODAY_DEADLINE_PATTERN.search(text)
    if not match:
        return False
    hour = int(match.group("hour"))
    minute = int(match.group("minute") or 0)
    if not 1 <= hour <= 12 or not 0 <= minute <= 59:
        return False
    if match.group("ampm").lower() == "pm" and hour != 12:
        hour += 12
    elif match.group("ampm").lower() == "am" and hour == 12:
        hour = 0
    now = now or datetime.now(timezone.utc)
    local_now = now.astimezone(LOCAL_TZ)
    published = parse_dt(row.get("first_published_at") or row.get("published_at"))
    anchor = published.astimezone(LOCAL_TZ) if published.year > 1970 else local_now
    deadline = anchor.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return local_now > deadline


def is_expired_time_sensitive_preview(row: dict, now: datetime | None = None) -> bool:
    """Keep stale pre-match sports previews out of crawler-facing Latest links."""
    if row.get("manual_article") is True or str(row.get("source_kind") or "").lower() == "editorial":
        return False
    if str(row.get("category") or "").strip().lower() not in {"sport", "sports"}:
        return False

    text = " ".join(str(row.get(key) or "") for key in ("title", "excerpt", "summary"))
    if not SPORT_PREVIEW_PATTERN.search(text):
        return False

    now = now or datetime.now(timezone.utc)
    event_start = parse_dt(row.get("event_start_at"))
    if event_start.year > 1970:
        return now >= event_start + timedelta(hours=3)

    published = parse_dt(row.get("first_published_at") or row.get("published_at"))
    if published.year <= 1970:
        return False
    return now >= published + timedelta(hours=SPORT_PREVIEW_MAX_HOURS)


def eligible(row: object, now: datetime | None = None) -> bool:
    if not isinstance(row, dict):
        return False
    if str(row.get("status") or "published").lower() != "published":
        return False
    from frontpage_source_quality import exclusion_reason
    if row.get("exclude_from_frontpage") or exclusion_reason(row):
        return False
    if row.get("requires_approval") is True:
        return False
    if not str(row.get("slug") or "").strip() or not str(row.get("title") or "").strip():
        return False
    if str(row.get("category") or "").strip().lower() in {"event", "events", "what's on", "whats-on"}:
        return False
    now = now or datetime.now(timezone.utc)
    if is_utility_not_news(row):
        return False
    if is_expired_today_deadline(row, now):
        return False
    if is_expired_time_sensitive_preview(row, now):
        return False
    published = parse_dt(row.get("first_published_at") or row.get("published_at"))
    if published.year <= 1970 or published > now:
        return False
    return published >= now - timedelta(hours=LATEST_MAX_AGE_HOURS)


def clean(value: object) -> str:
    return " ".join(str(value or "").split())


def local_card_image(value: object) -> str:
    image = clean(value).lstrip("/")
    if not image.startswith("assets/img/cards/"):
        return ""
    path = ROOT / image
    if not path.is_file():
        return ""
    return image


def card(row: dict) -> str:
    slug = html.escape(clean(row.get("slug")).strip("/"), quote=True)
    title = html.escape(clean(row.get("title")), quote=False)
    excerpt = html.escape(clean(row.get("excerpt") or row.get("summary")), quote=False)
    if len(excerpt) > 220:
        excerpt = excerpt[:217].rstrip() + "..."
    category = clean(row.get("kicker") or row.get("category") or "News").replace("-", " ").title()
    area = clean(row.get("area") or "Rochdale").replace("-", " ").title()
    image = local_card_image(row.get("image_url") or row.get("img"))
    published = parse_dt(row.get("first_published_at") or row.get("published_at"))
    date_label = published.strftime("%d %b %Y") if published.year > 1970 else "Latest"
    datetime_attr = published.isoformat().replace("+00:00", "Z") if published.year > 1970 else ""
    href = f"/articles/{slug}.html"
    image_markup = (
        f'<div class="story-image-wrap"><img src="/{html.escape(image, quote=True)}" alt="{html.escape(clean(row.get("image_alt")) or clean(row.get("title")) or "Rochdale Daily story image", quote=True)}" loading="lazy" decoding="async"></div>\n'
        if image
        else ""
    )
    date_markup = (
        f'<time datetime="{html.escape(datetime_attr, quote=True)}">{html.escape(date_label)}</time>'
        if datetime_attr
        else html.escape(date_label)
    )
    return (
        '              <article class="news-card static-latest-card">\n'
        f'                <a class="story-link" href="{href}">\n'
        f'                  {image_markup}'
        f'                  <span class="story-kicker">{html.escape(category)}</span>\n'
        f'                  <h3 class="card-headline">{title}</h3>\n'
        f'                  <p class="card-summary">{excerpt}</p>\n'
        f'                  <div class="story-meta">{html.escape(area)} · {date_markup}</div>\n'
        '                </a>\n'
        '              </article>'
    )


def article_page_exists(slug: object) -> bool:
    """True when the story has a page a reader could actually open.

    The homepage writes real links into static HTML, so a record whose page is
    missing becomes a 404 in the reader's face and in the crawler's index. A
    headline rewrite that changes the slug is enough to cause it, which is how
    a dead GCSE link ended up in the weekly block on 29 August.
    """
    name = str(slug or "").strip().strip("/")
    if not name:
        return False
    return (ROOT / "articles" / f"{name}.html").is_file() or (
        ROOT / "articles" / name / "index.html"
    ).is_file()


def event_fallback(text: str, events: list, now: datetime) -> str:
    """Write dated links for readers without JavaScript and during feed outages."""
    from story_blocklist import is_blocked_article, load_blocklist

    blocklist = load_blocklist()
    selected = {}
    for row in events:
        if not isinstance(row, dict) or row.get("category") != "events" or row.get("source_kind") != "event":
            continue
        slug = clean(row.get("slug"))
        title = clean(row.get("title"))
        start = parse_dt(row.get("event_start_at"))
        if not (now <= start < now + timedelta(days=7)) or not title:
            continue
        if row.get("status") != "published" or any(row.get(key) for key in (
            "draft", "hidden", "requires_approval", "exclude_from_frontpage", "frontpage_source_quality_reason",
        )):
            continue
        if not re.fullmatch(r"[a-z0-9-]+", slug) or not article_page_exists(slug) or is_blocked_article(row, blocklist):
            continue
        selected.setdefault(slug, (start, title))

    rows = []
    for slug, (start, title) in sorted(selected.items(), key=lambda entry: entry[1][0])[:4]:
        label = start.astimezone(LOCAL_TZ).strftime("%a %d %b")
        rows.append(
            f'<article class="event-card"><div class="event-body"><div class="event-date">{label}</div>'
            f'<h3><a href="/articles/{slug}">{html.escape(title, quote=False)}</a></h3></div></article>'
        )
    prefix = '<div class="events-grid" id="events-grid">'
    begin, end = '<!-- STATIC_EVENTS_START -->', '<!-- STATIC_EVENTS_END -->'
    block = begin + "\n" + "\n".join(rows) + "\n" + end
    if begin in text and end in text:
        return re.sub(re.escape(begin) + r".*?" + re.escape(end), lambda _: block, text, count=1, flags=re.S)
    return text.replace(prefix + "</div>", prefix + block + "</div>", 1)


def main() -> int:
    rows = json.loads(ARTICLES.read_text(encoding="utf-8"))
    now = datetime.now(timezone.utc)
    candidates = [r for r in rows if eligible(r, now) and article_page_exists(r.get("slug"))]
    candidates.sort(
        key=lambda r: parse_dt(r.get("first_published_at") or r.get("published_at")),
        reverse=True,
    )
    # Same order as the live front page (editor lead, crime block, pins), so
    # crawlers that do not run JavaScript see what readers see (30 Nov 2026).
    from frontpage_order import live_order, rank_map
    rank = rank_map(live_order(ROOT))
    if rank:
        candidates.sort(key=lambda r: rank.get(clean(r.get("slug")), len(rank)))
    chosen = []
    seen = set()
    for row in candidates:
        slug = clean(row.get("slug"))
        if slug in seen:
            continue
        seen.add(slug)
        chosen.append(row)
        if len(chosen) >= MAX_STORIES:
            break

    if chosen:
        body = "\n".join(card(r) for r in chosen)
    else:
        body = (
            '              <p class="feed-empty static-latest-empty">'
            'Latest verified local stories are being refreshed.</p>'
        )
    block = START + "\n" + body + "\n            " + END
    text = INDEX.read_text(encoding="utf-8")

    if START in text and END in text:
        updated = re.sub(
            re.escape(START) + r".*?" + re.escape(END),
            block,
            text,
            count=1,
            flags=re.S,
        )
    else:
        needle = '<div class="news-grid" id="news-grid"></div>'
        replacement = '<div class="news-grid" id="news-grid">\n            ' + block + '\n            </div>'
        if needle not in text:
            raise SystemExit("Homepage news-grid placeholder not found; refusing a broad HTML rewrite")
        updated = text.replace(needle, replacement, 1)

    front = ROOT / "articles" / "frontpage.json"
    if front.is_file():
        snapshot = json.loads(front.read_text(encoding="utf-8"))
        updated = event_fallback(updated, snapshot.get("events") or [], now)
    updated = externalise_inline_masthead_logo(updated)
    updated = enable_multi_category_homepage(updated)

    if updated != text:
        INDEX.write_text(updated, encoding="utf-8")
        print(
            f"Updated crawlable homepage Latest fallback with {len(chosen)} stories "
            f"inside the {LATEST_MAX_AGE_HOURS}-hour window, normalised masthead asset "
            "and multi-category filter support."
        )
    else:
        print("Homepage static Latest fallback, masthead asset and category filter already current.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
