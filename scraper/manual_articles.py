"""Editor-written articles for Rochdale Daily.

Legacy stories remain in manual_articles.json. New stories can be added safely as
individual JSON files under manual_articles.d/. The loader reads both sources,
normalises them identically and deduplicates by article id.

Manual articles remain editorially authoritative, but they are not duplicate
islands. Before injection, each manual article is compared with non-manual records
already present in articles.json. When the normal story matcher is confident that
a scraped record is the same underlying story, the manual article keeps its
headline, body, category and canonical slug while absorbing the scraped source
attribution and live identity. The final injector can then replace the scraped
record instead of publishing a second article.

An individual entry may set ``allow_scrape_merge`` to true to act as a one-time
editorial seed. Once that exact live record has reached articles.json, subsequent
runs leave it unlocked in the ordinary story-merging pipeline so verified scraped
updates can refresh its details.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from story_identity import same_story
from excerpt_clip import clip

MANUAL_ARTICLES_PATH = Path("manual_articles.json")
MANUAL_ARTICLES_DIR = Path("manual_articles.d")
ARTICLES_FEED_PATH = Path("articles.json")

VALID_CATEGORIES = {
    "news", "crime", "politics", "traffic", "transport", "sport", "business",
    "health", "education", "environment", "community", "events",
}


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")[:80]


def _stable_id(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:18]


def _parse_dt(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# The Morning Briefing is assembled by daily_briefing.py from the paper's own
# headlines: a lead sentence, a heading, a list of linked stories with their
# summaries, the weather and a footer. Rebuilt from its tag-stripped "body" it
# became one unpunctuated paragraph in which each headline ran into its area
# and summary ("...to Begin on 2 November 2026 Middleton Rochdale Borough
# Council has announced..."). Its HTML is accepted only when EVERY tag is one
# of these; anything else falls back to the plain-text route below.
_BRIEFING_TAG_RE = re.compile(
    r'</?(?:p|h2|ul|li|strong)>|<br>|<p class="brief-foot">|<span class="brief-area">|</span>'
    r'|<a href="/(?:articles/[a-z0-9-]+|contact)(?:\.html)?">|</a>'
)


def _briefing_html(entry: dict[str, Any]) -> str:
    if entry.get("publication_route") != "daily-briefing":
        return ""
    value = str(entry.get("content_html") or "")
    tags = re.findall(r"<[^>]*>", value)
    if not value or not tags or any(not _BRIEFING_TAG_RE.fullmatch(tag) for tag in tags):
        return ""
    return _drop_taken_down_items(value, taken_down_slugs())


def _drop_taken_down_items(value: str, taken_down: set[str]) -> str:
    """Remove briefing list items that point at a taken-down story.

    A briefing is written once and stored, so a story removed later stayed
    listed in it with its headline and summary (4 Nov 2026: a story taken
    down at 11:33 was still in that morning's briefing on the homepage).
    """
    if not taken_down:
        return value

    def keep(match: "re.Match[str]") -> str:
        slug = match.group(1).lower()
        return "" if slug in taken_down else match.group(0)

    return re.sub(
        r'<li>(?:(?!</li>).)*?<a href="/articles/([a-z0-9-]+)(?:\.html)?">(?:(?!</li>).)*</li>',
        keep,
        value,
        flags=re.S,
    )


# Other local news outlets (18 Nov 2026). Crediting them stays; passing them
# search ranking does not: Ahrefs counted 116 followed links from us to
# Rochdale Times, in a market where links are the paper's main bottleneck.
COMPETITOR_HOSTS = ("rochdaletimes.co.uk", "manchestereveningnews.co.uk", "rochvalleyradio.com",
                    "rochdaleobserver.co.uk", "bbc.co.uk", "bbc.com")


def _is_competitor_url(url: str) -> bool:
    host = re.sub(r"^https?://", "", url, flags=re.I).split("/", 1)[0].split(":", 1)[0].lower()
    host = host[4:] if host.startswith("www.") else host
    return any(host == h or host.endswith("." + h) for h in COMPETITOR_HOSTS)


# "Location:", "Homes:" and similar rows in the housing-site profiles are
# fact rows, not subheadings.
_FACT_ROW = re.compile(
    r"^(?:location|homes|land|planning stage|let or for sale|tenure|developer|status|cost|date|time|venue|price)s?:\s",
    re.I,
)


def _looks_like_heading(raw_parts: list[str], index: int) -> bool:
    """A short standalone line with no closing punctuation, followed by more text.

    Measured on 18 Dec 2026 against every manual article: this catches the
    pasted subheadings ("What happens next", "THE BOTTOM LINE") and leaves out
    sentences, the lede, the last paragraph, multi-line lists, addresses and
    date lines (both carry commas), URLs and "Location: ..." fact rows.
    Headings phrased as questions cannot be told apart from questions in the
    copy, so those need the "## " marker.
    """
    if index == 0 or index >= len(raw_parts) - 1:
        return False
    raw = raw_parts[index].strip()
    if "\n" in raw or raw.startswith("## "):
        return False
    words = raw.split()
    if not 1 <= len(words) <= 12 or len(raw) > 90:
        return False
    if not re.match(r"[A-Z\u2018\u201c\"']", raw):
        return False
    if re.search(r"[.!?:;,\"\u201d\u2019)\u2026]$", raw) or "," in raw:
        return False
    if "http" in raw or "@" in raw or ";" in raw or _FACT_ROW.match(raw):
        return False
    if re.match(r"(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day\b", raw):
        return False  # date lines in event guides
    return True


def _content_html(entry: dict[str, Any]) -> str:
    briefing = _briefing_html(entry)
    if briefing:
        return briefing
    body = str(entry.get("body") or entry.get("content") or entry.get("description") or "")
    paragraphs = [
        html.escape(re.sub(r"\s+", " ", part).strip())
        for part in re.split(r"\n\s*\n", body)
        if part.strip()
    ]
    # Editor-written research includes plain-text source and series URLs. Link
    # only HTTPS/HTTP text after escaping the paragraph; never accept raw HTML.
    def link_urls(match: re.Match[str]) -> str:
        value = match.group(0)
        url = value.rstrip(".,;:!?)")
        suffix = value[len(url):]
        rel = "nofollow noopener" if _is_competitor_url(url) else "noopener"
        return f'<a href="{url}" rel="{rel}">{url}</a>{suffix}'

    linked = [re.sub(r"https?://[^\s<>\"']+", link_urls, part) for part in paragraphs]
    raw_parts = [part for part in re.split(r"\n\s*\n", body) if part.strip()]
    # A paragraph starting "## " is a subheading (guides and listings). A
    # plain-text subheading the editor pastes without the marker is a heading
    # too (editor, 18 Dec 2026: "all other articles with headings are
    # formatted"); see _looks_like_heading for what counts.
    blocks = [
        f"<h2>{part[3:].strip()}</h2>" if part.startswith("## ")
        else f"<h2>{part}</h2>" if _looks_like_heading(raw_parts, i)
        else f"<p>{part}</p>"
        for i, part in enumerate(linked)
    ]
    items = entry.get("gallery") if isinstance(entry.get("gallery"), list) else []
    # A photo with "after" (the opening words of a paragraph) sits straight
    # under that paragraph, beside the text it shows (editor, 30 Nov 2026).
    # No match, or no "after", and it joins the gallery before the source line.
    unplaced = []
    for item in items:
        anchor = _clean(item.get("after")) if isinstance(item, dict) else ""
        figure = _gallery_html([item]) if anchor else ""
        index = next(
            (i for i, part in enumerate(paragraphs) if anchor and part.startswith(html.escape(anchor))),
            None,
        )
        if figure and index is not None:
            blocks[index] = blocks[index] + figure
        else:
            unplaced.append(item)
    gallery = _gallery_html(unplaced)
    if gallery:
        # Before the closing source line, so the photographs sit with the story.
        at = len(blocks) - 1 if blocks and re.match(r"<p>Sources?:", blocks[-1]) else len(blocks)
        blocks.insert(at, gallery)
    return "".join(blocks)


_GALLERY_SRC_RE = re.compile(r"assets/img/cards/[a-z0-9][a-z0-9_-]*\.(?:jpe?g|png|webp)")


def _gallery_html(gallery: Any) -> str:
    """Extra editor-supplied photographs for a manual story.

    `gallery` is a list of {"src", "alt", "caption"}; src must be a photo in
    assets/img/cards that exists. Anything else is ignored, never raw HTML."""
    if not isinstance(gallery, list):
        return ""
    root = Path(__file__).resolve().parents[1]
    figures = []
    for item in gallery:
        if not isinstance(item, dict):
            continue
        src = str(item.get("src") or "").strip().lstrip("/")
        if not _GALLERY_SRC_RE.fullmatch(src) or not (root / src).is_file():
            continue
        alt = html.escape(_clean(item.get("alt") or item.get("caption")), quote=True)
        caption = html.escape(_clean(item.get("caption")))
        figures.append(
            f'<figure class="article-gallery-item"><img src="/{src}" alt="{alt}" loading="lazy" decoding="async">'
            + (f"<figcaption>{caption}</figcaption>" if caption else "")
            + "</figure>"
        )
    return f'<div class="article-gallery">{"".join(figures)}</div>' if figures else ""


def _excerpt(entry: dict[str, Any]) -> str:
    explicit = _clean(entry.get("excerpt") or entry.get("summary"))
    if explicit:
        return clip(explicit)
    body = str(entry.get("body") or entry.get("content") or entry.get("description") or "")
    first = next((part.strip() for part in re.split(r"\n\s*\n", body) if part.strip()), "")
    return clip(_clean(first))


def _normalise(entry: dict[str, Any], now: datetime) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None
    if entry.get("draft") or entry.get("enabled") is False:
        return None

    title = _clean(entry.get("title"))
    content_html = _content_html(entry)
    if not title or not content_html:
        # Never drop an editor's article silently: name it and the reason.
        # The body must be plain text in "body" (raw HTML is never accepted).
        ident = _clean(entry.get("slug")) or title or _clean(entry.get("id")) or "unknown"
        missing = "title" if not title else 'plain-text "body"'
        print(f"Manual article rejected, missing {missing}: {ident}")
        return None

    slug = _slugify(entry.get("slug") or title)
    source_url = _clean(entry.get("source_url") or entry.get("url"))
    published_at = _parse_dt(entry.get("first_published_at")) or _parse_dt(entry.get("published_at"))
    if published_at is None:
        # A build time is not a publication date. Existing undated entries are
        # repaired from their canonical record by the loader below; new entries
        # must supply a date instead of becoming "new" on every publish.
        print(f"Manual article missing a stable publication date: {slug}")
        return None

    category = _clean(entry.get("category")).lower() or "news"
    if category not in VALID_CATEGORIES:
        category = "news"

    source_name = _clean(entry.get("source_name")) or "Rochdale Daily"
    # A story from a press release names the press office that issued it as
    # its source (editor's rule, 12 Nov 2026). The organisation it speaks for
    # stays as a second source name.
    press_office = _clean(entry.get("press_office"))
    organisation = source_name
    if press_office:
        source_name = press_office
    image_url = _clean(entry.get("image_url") or entry.get("img"))
    allow_scrape_merge = entry.get("allow_scrape_merge") is True

    record: dict[str, Any] = {
        "id": _clean(entry.get("id")) or _stable_id(slug or source_url),
        "slug": slug,
        "story_key": f"manual-article:{slug}",
        "title": title,
        "excerpt": _excerpt(entry),
        "content_html": content_html,
        "area": _clean(entry.get("area")).lower() or "rochdale",
        "category": category,
        "types": [category],
        "source_kind": "editorial",
        "status": "published",
        "published_at": _iso(published_at),
        "first_published_at": _iso(published_at),
        "last_updated_at": _iso(_parse_dt(entry.get("last_updated_at")) or published_at),
        "scraped_at": _iso(now),
        "source_name": source_name,
        "source_url": source_url,
        "source_names": [source_name] + (
            [organisation] if press_office and organisation not in ("Rochdale Daily", press_office) else []
        ),
        # Every URL the record lists, not only the first: a correction that
        # adds a follow-up report must publish that report as a source.
        "source_urls": _unique_strings(source_url, entry.get("source_urls")),
        "image_url": image_url,
        "image_credit": _clean(entry.get("image_credit")) or "Rochdale Daily",
        "image_credit_url": _clean(entry.get("image_credit_url")),
        "byline": _clean(entry.get("byline")) or "Rochdale Daily Newsdesk",
        "manual_article": True,
        "editorial_lock": not allow_scrape_merge,
        "allow_scrape_merge": allow_scrape_merge,
        "publication_route": "editorial-live-seed" if allow_scrape_merge else "editorial",
        "rewrite_quality_checked": True,
    }

    if category == "crime":
        record["police_matter"] = True
        record["legal_disclaimer"] = _clean(entry.get("legal_disclaimer")) or (
            "No finding of guilt should be inferred from an arrest, allegation or charge. "
            "Anyone accused is presumed innocent unless and until convicted."
        )
    if entry.get("legal_disclaimer"):
        record["legal_disclaimer"] = _clean(entry.get("legal_disclaimer"))
    if entry.get("right_to_reply"):
        record["right_to_reply"] = _clean(entry.get("right_to_reply"))

    raw_corrections = entry.get("corrections")
    if isinstance(raw_corrections, list):
        cleaned: list[dict[str, str]] = []
        for item in raw_corrections:
            if isinstance(item, str):
                text = _clean(item)
                if text:
                    cleaned.append({"date": "", "note": text})
            elif isinstance(item, dict):
                text = _clean(item.get("note") or item.get("text"))
                if text:
                    cleaned.append({"date": _clean(item.get("date")), "note": text})
        if cleaned:
            record["corrections"] = cleaned

    if entry.get("publication_route") == "daily-briefing" and entry.get("briefing_slot") in ("morning", "evening"):
        # The newsletter sender finds the day's briefing by this field.
        record["briefing_slot"] = entry["briefing_slot"]

    if press_office:
        record["press_release"] = True
        record["press_office"] = press_office

    # Hand-written SEO title and meta description (editor's request, 12 Nov 2026).
    if entry.get("seo_title"):
        record["seo_title"] = _clean(entry.get("seo_title"))[:70]
    if entry.get("meta_description"):
        record["meta_description"] = _clean(entry.get("meta_description"))[:160]
    if entry.get("image_alt"):
        record["image_alt"] = _clean(entry.get("image_alt"))[:200]
    if isinstance(entry.get("tags"), list):
        # Editor SEO keywords: article:tag, keywords and news_keywords.
        tags = [_clean(tag)[:60] for tag in entry["tags"] if _clean(tag)]
        if tags:
            record["tags"] = list(dict.fromkeys(tags))[:10]
    if entry.get("social_headline"):
        # The editor's own Facebook line (reader_copy.py rules apply on post).
        record["social_headline"] = _clean(entry.get("social_headline"))[:160]
    if entry.get("kicker"):
        record["kicker"] = _clean(entry.get("kicker"))[:40]
    if entry.get("featured") is True:
        record["featured"] = True
    if entry.get("frontpage_position"):
        record["frontpage_position"] = entry.get("frontpage_position")
    for flag in ("is_ongoing", "breaking_news", "developing", "police_matter", "incident_card"):
        if entry.get(flag) is True:
            record[flag] = True
    # "incident_card": false keeps the story's own photo (incident_rule.py).
    if entry.get("incident_card") is False:
        record["incident_card"] = False
    # The editor's own photo is marked so the Incident card's crash/health
    # path leaves it alone (editor, 18 Nov 2026: her photo over the card).
    # A dedicated flag, because image_policy is rewritten by the image stages.
    if _clean(entry.get("image_policy")) == "editor-supplied-photo" and image_url:
        record["editor_photo"] = True
    if entry.get("ongoing_label"):
        record["ongoing_label"] = _clean(entry["ongoing_label"])
    # Live timeline of an updating incident (live_format.py renders it with
    # the LIVE light and times). Added by the follow-up desk or by hand;
    # until 15 Nov 2026 this field was silently dropped from hand-written
    # stories, so their timelines never reached the page.
    timeline = []
    rows = entry.get("live_updates") if isinstance(entry.get("live_updates"), list) else []
    for row in rows:
        if isinstance(row, dict) and _parse_dt(row.get("timestamp")) and _clean(row.get("text")):
            item = {"timestamp": _iso(_parse_dt(row.get("timestamp"))), "text": _clean(row.get("text"))[:1500]}
            for key in ("id", "title", "source_url", "image_url", "image_credit"):
                if _clean(row.get(key)):
                    item[key] = _clean(row.get(key))
            timeline.append(item)
    if timeline:
        record["live_updates"] = timeline[:50]
        record["update_count"] = len(timeline)
    for key in ("live_ended_at", "content_updated_at"):
        if _parse_dt(entry.get(key)):
            record[key] = _iso(_parse_dt(entry.get(key)))
    if isinstance(entry.get("key_points"), list):
        record["key_points"] = [_clean(p)[:220] for p in entry["key_points"] if _clean(p)][:6]
    if isinstance(entry.get("previous_titles"), list):
        record["previous_titles"] = [_clean(t) for t in entry["previous_titles"] if _clean(t)][:10]
    if entry.get("frontpage_until"):
        record["frontpage_until"] = _clean(entry.get("frontpage_until"))
    # Editor-requested Facebook repost with her own wording (18 Nov 2026).
    if entry.get("facebook_caption") and entry.get("facebook_repost_id"):
        record["facebook_caption"] = _clean(entry.get("facebook_caption"))
        record["facebook_repost_id"] = _clean(entry.get("facebook_repost_id"))
    if entry.get("exclude_from_frontpage") is True:
        record["exclude_from_frontpage"] = True
    if entry.get("sponsored") is True:
        # A paid-for advertisement feature. The flag travels with the record so
        # the news sitemap can leave it out: paid content must never be
        # submitted to Google News as journalism. The reader-facing label lives
        # in the headline, byline and disclaimer the entry itself carries.
        record["sponsored"] = True

    # Reader sections such as "Older Rochdale" (reader_sections.py).
    from reader_sections import clean_sections
    sections = clean_sections(entry.get("sections"))
    if sections:
        record["sections"] = sections

    # Optional "What it means for <place>" box (local_impact.py): the same
    # restate-only checks as the writer's box, applied to the editor's points.
    import local_impact
    record = local_impact.apply_to_editorial(record, entry)

    return record


def _read_payload(path: Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(payload, dict):
        return [payload]
    if isinstance(payload, list):
        return [entry for entry in payload if isinstance(entry, dict)]
    return []


def _live_feed_records() -> list[dict[str, Any]]:
    return _read_payload(ARTICLES_FEED_PATH)


def _unique_strings(*values: Any) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        items = value if isinstance(value, list) else [value]
        for item in items:
            text = _clean(item)
            if not text or text in seen:
                continue
            seen.add(text)
            result.append(text)
    return result


def _headline_corroborates(manual: dict[str, Any], scraped: dict[str, Any]) -> bool:
    """A scrape may only be folded into an editor's story if the headlines agree.

    same_story() also accepts the incident-fact route (same place, same kind of
    incident, same victim gender within 72 hours). That suits short incident
    reports, but a long editorial piece mentions many incidents in passing. On
    14 Nov 2026 a 2,000-word analysis of Buckley Hall prison ("assault", "men",
    "Rochdale") absorbed an unrelated sexual-assault witness appeal: it became
    crime, ONGOING, took the police photo and the appeal's sources, with zero
    headline words in common. Measured the same day over all 330 manual
    records against 247 scraped ones, that was the only absorption live, so
    requiring headline evidence removes no genuine merge.

    Evidence is any of: the same source URL, a shared named entity, or at
    least one shared significant headline word.
    """
    from story_identity import canonicalise_url, named_entities, title_tokens

    left_url = canonicalise_url(manual.get("source_url") or "")
    right_url = canonicalise_url(scraped.get("source_url") or "")
    if left_url and left_url == right_url:
        return True
    if named_entities(manual) & named_entities(scraped):
        return True
    return bool(title_tokens(manual) & title_tokens(scraped))


def _absorb_scraped_match(
    manual: dict[str, Any], scraped: dict[str, Any]
) -> dict[str, Any]:
    """Keep editorial copy canonical while absorbing a same-story scrape.

    The scraped id is deliberately adopted because frontpage_pipeline's final
    manual injection removes existing records by id/slug/source URL. Adopting
    the scrape id therefore turns what used to be two records into one without
    sacrificing the editor-selected canonical slug.
    """
    merged = dict(manual)
    canonical_manual_id = _clean(manual.get("id"))
    scraped_id = _clean(scraped.get("id"))
    if scraped_id:
        merged["manual_canonical_id"] = canonical_manual_id
        merged["id"] = scraped_id

    merged["source_names"] = _unique_strings(
        manual.get("source_names"),
        manual.get("source_name"),
        scraped.get("source_names"),
        scraped.get("source_name"),
    )
    merged["source_urls"] = _unique_strings(
        manual.get("source_urls"),
        manual.get("source_url"),
        scraped.get("source_urls"),
        scraped.get("source_url"),
    )
    merged["source_count"] = len(merged["source_urls"])

    update_candidates = [
        _parse_dt(manual.get("last_updated_at")),
        _parse_dt(scraped.get("last_updated_at")),
        _parse_dt(scraped.get("published_at")),
    ]
    updates = [value for value in update_candidates if value is not None]
    if updates:
        merged["last_updated_at"] = _iso(max(updates))

    if merged["source_count"] > 1 or scraped.get("is_ongoing"):
        merged["is_ongoing"] = True
        merged["ongoing_label"] = "ONGOING"
        merged["update_count"] = max(
            merged["source_count"],
            int(scraped.get("update_count") or 1),
        )

    merged["merged_scrape_duplicate"] = True
    return merged


def taken_down_slugs() -> set[str]:
    """Slugs listed for deliberate takedown in story_blocklist.json.

    A takedown always wins over a manual file. Until 24 Oct 2026 manual records
    were injected after the blocklist filter, so two taken-down stories stayed
    in articles.json (and on the section pages) for a week while their pages
    were deleted, leaving links that 404.
    """
    try:
        payload = json.loads(Path("story_blocklist.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    if not isinstance(payload, dict):
        return set()
    return {_slugify(str(value)) for value in payload.get("slugs", []) if value}


def load_manual_article_records(now: datetime | None = None) -> list[dict[str, Any]]:
    """Return manual records, folded into matching scraped stories when found."""
    reference = now or datetime.now(timezone.utc)
    entries: list[dict[str, Any]] = []
    taken_down = taken_down_slugs()

    if MANUAL_ARTICLES_PATH.exists():
        entries.extend(_read_payload(MANUAL_ARTICLES_PATH))

    if MANUAL_ARTICLES_DIR.exists():
        for path in sorted(MANUAL_ARTICLES_DIR.rglob("*.json")):
            entries.extend(_read_payload(path))

    live = _live_feed_records()
    live_ids = {_clean(item.get("id")) for item in live if _clean(item.get("id"))}
    live_slugs = {_slugify(item.get("slug") or "") for item in live if item.get("slug")}

    records: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    import email_hold  # editor's rule, 15 Dec 2026: news@ emails wait for approval
    email_slugs = email_hold.email_sourced_slugs()
    for entry in entries:
        if email_hold.is_held(entry, email_slugs):
            continue
        if not (_parse_dt(entry.get("first_published_at")) or _parse_dt(entry.get("published_at"))):
            entry_id = _clean(entry.get("id"))
            entry_slug = _slugify(entry.get("slug") or entry.get("title") or "")
            previous_dates = [
                _parse_dt(item.get("first_published_at")) or _parse_dt(item.get("published_at"))
                for item in live
                if (entry_id and _clean(item.get("id")) == entry_id)
                or (entry_slug and _slugify(item.get("slug")) == entry_slug)
            ]
            known_dates = [value for value in previous_dates if value is not None]
            if known_dates:
                entry = {**entry, "published_at": _iso(min(known_dates))}
        record = _normalise(entry, reference)
        if record is None:
            continue
        if record["slug"] in taken_down:
            continue

        # A live-seed article stops being re-injected only when its own exact
        # canonical identity has already reached articles.json. A different
        # scraped version of the same story must still be folded into it below.
        if record.get("allow_scrape_merge") and (
            record["id"] in live_ids or record["slug"] in live_slugs
        ):
            continue

        # Exclude already-injected manual/editorial records from matching. We
        # only want an independent scrape to trigger the fold-in behaviour.
        scraped_matches = [
            item for item in live
            if not item.get("manual_article")
            and str(item.get("source_kind") or "").lower() != "editorial"
            and same_story(record, item)
            and _headline_corroborates(record, item)
        ]

        if scraped_matches:
            # Automatic records have already been deduplicated before manual
            # injection, so normally there is one. If more survive, absorb the
            # most recently updated first; adopting its id is enough for the
            # final injector to remove that canonical scraped record.
            scraped_matches.sort(
                key=lambda item: (
                    _parse_dt(item.get("last_updated_at"))
                    or _parse_dt(item.get("scraped_at"))
                    or _parse_dt(item.get("published_at"))
                    or datetime.min.replace(tzinfo=timezone.utc)
                ),
                reverse=True,
            )
            record = _absorb_scraped_match(record, scraped_matches[0])
            for extra in scraped_matches[1:]:
                # Extra sources are retained for attribution even though only
                # one scraped identity is needed to collapse the live record.
                record["source_names"] = _unique_strings(
                    record.get("source_names"), extra.get("source_names"), extra.get("source_name")
                )
                record["source_urls"] = _unique_strings(
                    record.get("source_urls"), extra.get("source_urls"), extra.get("source_url")
                )
                record["source_count"] = len(record["source_urls"])

        if record["id"] in seen_ids:
            continue
        seen_ids.add(record["id"])
        records.append(record)
    return records
