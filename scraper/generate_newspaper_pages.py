"""Generate Rochdale Daily pages with newsroom-style front-page selection.

The underlying archive remains untouched. This runtime patch changes only the
front-page editorial behaviour before delegating to generate_pages.py:

* fresh verified briefs are allowed on the homepage without a 200-word rule;
* manual/editorial stories have no word-count gate once they contain story text;
* minimum useful length varies by story type instead of one blanket threshold;
* source-led fallbacks are judged on their actual text, not rejected by route;
* the configured live-news freshness window is enforced in the generator itself;
* older material remains in archive/category/area pages, not the live homepage;
* only explicitly time-limited editor pins extend the original publication window;
* automated same-day deadline notices and stale sports previews cannot reappear;
* freshness bands outrank category prestige and stale featured flags;
* related stories favour the same locality and subject, not category alone.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
import os
import re

import enforce_cards_only_images as cards_policy
import enforce_frontpage_freshness as freshness_guard
import frontpage_pipeline as fp
import generate_pages


FRONTPAGE_FRESH_HOURS = int(os.getenv("FRONTPAGE_FRESH_HOURS", "14"))

RELATED_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "after", "before", "by", "for",
    "from", "has", "have", "in", "into", "is", "it", "its", "new", "of",
    "on", "over", "rochdale", "says", "the", "to", "under", "with",
}


def _newsroom_low_quality(article):
    return bool(fp.LOW_QUALITY_ARTICLE_RE.search(fp.article_text(article)))


def _newsroom_eligible(article) -> bool:
    if fp.is_event(article):
        return False
    text = fp.article_text(article).strip()
    if not text:
        return False
    if article.get("manual_article") or article.get("editorial_lock"):
        return True
    if article.get("rewrite_quality_checked") is True:
        return True
    route = str(article.get("publication_route") or "").lower()
    if route in {"ai-grounded-rewrite", "editorial-upgrade", "official-data"}:
        return True
    return fp.editorial_word_count(article) >= 40


def _newsroom_rank(article, now: datetime):
    first = fp._frontpage_first_published(article) or datetime.min.replace(tzinfo=timezone.utc)
    latest = first
    age_hours = max(0.0, (now - first).total_seconds() / 3600)

    if age_hours <= 3:
        freshness = 5
    elif age_hours <= 6:
        freshness = 4
    elif age_hours <= 12:
        freshness = 3
    elif age_hours <= 24:
        freshness = 2
    elif age_hours <= 48:
        freshness = 1
    else:
        freshness = 0

    importance = {
        "crime": 100,
        "traffic": 92,
        "transport": 88,
        "health": 84,
        "politics": 80,
        "education": 72,
        "community": 68,
        "news": 66,
        "business": 62,
        "environment": 60,
        "sport": 58,
        "events": 40,
    }.get(fp.article_category(article), 60)

    importance += min(6, int(article.get("source_count") or 1))

    # An active editor pin (featured + frontpage_until in the future) leads
    # outright (editor, 18 Nov 2026). With freshness first, a pinned update to
    # an older story (the Middleton nursery death, first published 2 Nov) sat
    # 11th behind newer, lesser stories. Stale featured flags without a live
    # frontpage_until are not pins and still rank by freshness.
    pinned = freshness_guard.active_pin(article, now)
    return (pinned, freshness, importance, first, latest)


def _keep_on_live_homepage(article, reference: datetime, cutoff: datetime) -> bool:
    """Own the final live-homepage invariant inside page generation.

    A standalone freshness pass runs earlier in several workflows, but page
    generation rewrites frontpage.json. Time-sensitive expiry rules therefore
    have to be enforced here as well or an expired ticket offer/match preview can
    be reintroduced into the final published snapshot.
    """
    if freshness_guard.is_expired_today_deadline(article, reference):
        return False
    if freshness_guard.is_expired_time_sensitive_preview(article, reference):
        return False

    first = fp._frontpage_first_published(article)
    if first is not None and first >= cutoff:
        return True

    until = fp.parse_datetime(article.get("frontpage_until"))
    if article.get("featured") is True and until is not None and until >= reference:
        return True

    return False


def _normalised_area(article) -> str:
    return str(article.get("area") or "").strip().lower().replace("_", " ")


def _headline_terms(article) -> set[str]:
    text = " ".join(
        str(article.get(field) or "")
        for field in ("title", "excerpt", "searched_location_name")
    ).lower()
    return {
        token for token in re.findall(r"[a-z0-9][a-z0-9'-]{2,}", text)
        if token not in RELATED_STOPWORDS
    }


def _article_types(article) -> set[str]:
    raw = article.get("types") or []
    if isinstance(raw, str):
        raw = [raw]
    return {str(value).strip().lower() for value in raw if str(value).strip()}


def _related_features(article):
    return (
        _normalised_area(article),
        str(fp.ward_for_item(article) or "").strip().lower(),
        fp.article_category(article),
        _article_types(article),
        _headline_terms(article),
        int(bool(article.get("manual_article") or article.get("editorial_lock"))),
        generate_pages.parse_iso(generate_pages.first_published_at(article)),
    )


def _related_score(current, candidate):
    return _feature_score(_related_features(current), _related_features(candidate))


def _feature_score(current, candidate):
    area, ward, category, types, terms, _, _ = current
    other_area, other_ward, other_category, other_types, other_terms, bonus, published = candidate
    score = bonus
    if area and area == other_area:
        score += 8
    if ward and ward == other_ward:
        score += 10
    if category == other_category:
        score += 5
    score += min(3, len(types & other_types) * 2)
    score += min(8, len(terms & other_terms) * 2)
    return score, published


from datetime import timezone as _tz
_EPOCH = __import__('datetime').datetime(1970, 1, 1, tzinfo=_tz.utc)


# --------------------------------------------------------------------------
# End-of-story recirculation.
#
# The reader has just finished. That is the moment they are most likely to read
# another story, and it was being spent on a legal note with the only onward
# links ~7,900px further down on a phone, capped at four.
#
# Ward first: only 43 of 146 stories carry a formal ward, but every story
# carries an `area` tag, so the area itself is the locality key. The ward page
# is linked only where ward_areas.json actually maps that area to one.
# --------------------------------------------------------------------------

_WARD_BY_AREA: dict[str, str] | None = None


def _ward_lookup() -> dict[str, str]:
    global _WARD_BY_AREA
    if _WARD_BY_AREA is None:
        mapping: dict[str, str] = {}
        try:
            import json as _json
            from pathlib import Path as _Path
            raw = _json.loads((_Path(__file__).resolve().parent.parent / "ward_areas.json").read_text(encoding="utf-8"))
            for ward, config in (raw.get("wards") or {}).items():
                for area in (config.get("areas") or []):
                    mapping[str(area).strip().lower()] = ward
        except Exception:
            mapping = {}
        _WARD_BY_AREA = mapping
    return _WARD_BY_AREA


def _area_key(article) -> str:
    return str(article.get("area") or "").strip().lower()


def _area_label(area: str) -> str:
    if not area:
        return ""
    return area.replace("-", " ").replace(" and ", " & ").title()


def _area_destination(area: str) -> str:
    """Ward page when the area really maps to one, else the archive."""
    ward = _ward_lookup().get(area)
    if not ward:
        return ""
    slug = "".join(ch if ch.isalnum() else "-" for ch in ward.lower()).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return f"/wards/{slug}.html"


class _Edition(list):
    """Prepare the unchanged edition once for all article pages, including the sidebar."""

    def __init__(self, articles):
        super().__init__(articles)
        self.eligible = _eligible_recommendations(self)
        self.ordinary = [row for row in self.eligible if not _sensitive(row)]
        # Keep the data in this render pass. In particular, an edit with the
        # same body length on a later pass must trigger a fresh ward lookup.
        self.by_record = {id(row): _related_features(row) for row in self.eligible}

    def features(self, row):
        return self.by_record.get(id(row)) or _related_features(row)


def _eligible_recommendations(all_articles):
    seen = set()
    now = datetime.now(timezone.utc)
    pool = []
    for candidate in all_articles:
        slug = candidate.get("slug")
        if (not slug or slug in seen or not candidate.get("title")
                or str(candidate.get("status") or "published") != "published"
                or candidate.get("draft") or candidate.get("hidden") or candidate.get("requires_approval")
                or candidate.get("briefing_slot") or candidate.get("sponsored")
                or candidate.get("frontpage_source_quality_reason")
                or generate_pages.parse_iso(generate_pages.first_published_at(candidate)) > now
                or _BRIEFING_TITLE.search(str(candidate["title"]))
                or fp.is_event(candidate) or generate_pages.article_should_noindex(candidate)):
            continue
        seen.add(slug)
        pool.append(candidate)
    return pool


def _recirc_pool(article, all_articles):
    if isinstance(all_articles, _Edition):
        pool = all_articles.eligible if _sensitive(article) else all_articles.ordinary
    else:
        pool = _eligible_recommendations(all_articles)
        if not _sensitive(article):
            pool = [row for row in pool if not _sensitive(row)]
    slug = article.get("slug")
    return [row for row in pool if row["slug"] != slug]


def _newest_first(items):
    return sorted(
        items,
        key=lambda c: generate_pages.parse_iso(generate_pages.first_published_at(c)) or _EPOCH,
        reverse=True,
    )


def _recirc_card(item, kicker=""):
    title = generate_pages.esc(item.get("title") or "Local news update")
    item_slug = generate_pages.esc(item.get("slug") or "")
    image = generate_pages.esc(generate_pages.absolute_url(item.get("image_url") or ""))
    label = generate_pages.esc(_area_label(_area_key(item)) or "Rochdale borough")
    alt = generate_pages.esc(generate_pages.image_alt_text(item, item.get("image_url") or ""))
    media = f'<img src="{image}" alt="{alt}" loading="lazy" decoding="async">' if image else ""
    kick = f'<span class="rn-kicker">{generate_pages.esc(kicker)}</span>' if kicker else ""
    return (
        f'<a class="rn-card" href="{item_slug}.html">{media}'
        f'<span class="rn-text">{kick}<span class="rn-title">{title}</span>'
        f'<span class="rn-meta">{label}</span></span></a>'
    )


def _recirc_list(items, heading, destination=""):
    if not items:
        return ""
    # Each line carries a small picture (measured 6 Nov 2026: the onward
    # lists were text only, so nothing at the foot of a story caught the eye).
    # A generated place card shows no story, so it gets no thumbnail.
    def thumb(item):
        src = generate_pages.absolute_url(item.get("image_url") or "")
        if not src or generate_pages.is_generated_card(src):
            return ""
        alt = generate_pages.esc(generate_pages.image_alt_text(item, src))
        return (f'<img class="rn-thumb" src="{generate_pages.esc(src)}" alt="{alt}" '
                f'width="72" height="48" loading="lazy" decoding="async">')
    links = "".join(
        f'<a class="rn-item" href="{generate_pages.esc(item.get("slug"))}.html">'
        f'{thumb(item)}<span class="rn-item-title">{generate_pages.esc(item.get("title"))}</span></a>'
        for item in items
    )
    more = (
        f'<a class="rn-more" href="{destination}">See all &rsaquo;</a>' if destination else ""
    )
    return (
        f'<div class="rn-col"><h3 class="rn-heading">{generate_pages.esc(heading)}{more}</h3>{links}</div>'
    )


_BRIEFING_TITLE = re.compile(r"^(?:morning briefing|evening (?:briefing|wrap)|rochdale at 7)", re.I)


def _read_next_pool(article, all_articles):
    """Same category only (Sarah, 1 Dec 2026: a Rochdale AFC sport story's Read
    next offered "Is Rochdale Town Hall haunted?" and a Buckley Hall police
    story). Measured that day on the newest 200 pages: 879 of 2,186 Read next
    links were another category, 425 put a crime, police or sensitive story
    beside an ordinary one (against the 6 Nov rule) and 238 offered a briefing.
    Crime pages may still offer other crime stories."""
    category = str(article.get("category") or "").strip().lower()
    if not category:
        return []
    from generate_afc_hub import is_dale_story
    dale = is_dale_story(article)
    return [
        c for c in _recirc_pool(article, all_articles)
        if str(c.get("category") or "").strip().lower() == category
        and (not dale or is_dale_story(c))
    ]


def _newsroom_read_next_markup(article, all_articles):
    pool = _read_next_pool(article, all_articles)
    if not pool:
        return ""

    from generate_afc_hub import is_dale_story
    dale = is_dale_story(article)
    area = "" if dale else _area_key(article)
    category = str(article.get("category") or "").strip().lower()
    category_name = "Rochdale AFC" if dale else generate_pages.category_label(category)
    destination = "/rochdale-afc" if dale else f"/news/{generate_pages.esc(category)}.html"

    # Match the subject first, within the same kind of story.
    from reader_relevance import relevance
    # Only the date breaks ties here. Avoid recomputing ward, area,
    # category and headline similarity for every pair of stories.
    lead = max(pool, key=lambda candidate: (
        relevance(article, candidate),
        generate_pages.parse_iso(generate_pages.first_published_at(candidate)),
    ))
    used = {lead.get("slug")}

    newest = [c for c in _newest_first(pool) if c.get("slug") not in used]
    area_rest = [c for c in newest if area and _area_key(c) == area][:5]
    used.update(c.get("slug") for c in area_rest)
    cat_rest = [c for c in newest if c.get("slug") not in used][:5]

    columns = ""
    if area_rest:
        columns += _recirc_list(area_rest, f"More {category_name} from {_area_label(area)}",
                                f"/news/{generate_pages.esc(category)}.html")
    if cat_rest:
        columns += _recirc_list(
            cat_rest,
            f"More {category_name}" if not area_rest else f"More {category_name} across the borough",
            destination,
        )

    return (
        '<section class="read-next" aria-labelledby="read-next-title">'
        '<h2 class="rn-lead-heading" id="read-next-title">Read next</h2>'
        + _recirc_card(lead, category_name)
        + (f'<div class="rn-cols">{columns}</div>' if columns else "")
        + '<a class="rn-all" href="/archive.html">Browse all Rochdale Daily stories &rsaquo;</a>'
        + "</section>"
    )


def _sensitive(article) -> bool:
    from inline_related import SENSITIVE
    return (
        fp.article_category(article) == "crime"
        or bool(article.get("police_matter") or article.get("sensitive_story"))
        or bool(generate_pages.CRIME_HEADLINE.search(str(article.get("title") or "")))
        or bool(SENSITIVE.search(str(article.get("title") or "")))
    )


def _newsroom_related_stories_markup(article, all_articles):
    # Shared eligibility prevents a hidden, sponsored or duplicate record
    # reappearing in the sidebar after being excluded from Read next.
    from generate_afc_hub import is_dale_story
    dale = is_dale_story(article)
    related = [candidate for candidate in _recirc_pool(article, all_articles)
               if not dale or is_dale_story(candidate)]
    features = all_articles.features if isinstance(all_articles, _Edition) else _related_features
    current = features(article)
    related.sort(key=lambda candidate: _feature_score(current, features(candidate)), reverse=True)
    related = related[:6]
    if not related:
        return ""

    items = []
    for item in related:
        title = generate_pages.esc(item.get("title") or "Local news update")
        item_slug = generate_pages.esc(item.get("slug") or item.get("id") or "")
        image = generate_pages.esc(generate_pages.absolute_url(item.get("image_url") or ""))
        image_markup = (
            f'<img src="{image}" alt="{generate_pages.esc(generate_pages.image_alt_text(item, item.get("image_url") or ""))}" loading="lazy" decoding="async">'
            if image else ""
        )
        items.append(
            f'<a class="related-story" href="{item_slug}.html">'
            f'{image_markup}<span class="related-title">{title}</span></a>'
        )
    return '<div class="sidebar-box"><h3 class="rail-title">More local reporting</h3>' + "".join(items) + "</div>"


def _newsroom_select_frontpage(articles, now=None):
    reference = now or fp.utc_now()
    base = [
        article for article in articles
        if str(article.get("status") or "published") == "published"
        and not fp.is_job_or_career_post(article)
        and _newsroom_eligible(article)
    ]

    primary_cutoff = reference - timedelta(days=fp.PRIMARY_DAYS)
    fallback_cutoff = reference - timedelta(days=fp.FALLBACK_DAYS)
    primary = [article for article in base if fp._age_eligible(article, primary_cutoff)]
    fallback = [article for article in base if fp._age_eligible(article, fallback_cutoff)]

    primary = sorted(primary, key=lambda item: _newsroom_rank(item, reference), reverse=True)
    fallback = sorted(fallback, key=lambda item: _newsroom_rank(item, reference), reverse=True)

    pool = list(primary)
    if len(pool) < fp.FRONTPAGE_MIN:
        for item in fallback:
            if item in pool:
                continue
            pool.append(item)
            if len(pool) >= fp.FRONTPAGE_MIN:
                break

    pool = sorted(pool, key=lambda item: _newsroom_rank(item, reference), reverse=True)
    target = min(fp.FRONTPAGE_TARGET, len(pool))
    balanced, diagnostics = fp.balanced_select(
        pool,
        limit=target,
        max_per_source=4,
        max_per_category=6,
    )
    capped = fp._cap_selected(
        balanced + [item for item in pool if item not in balanced],
        target,
    )
    capped = fp.enforce_category_minimums(
        capped,
        pool,
        target,
        fp.category_key,
        fp.DEFAULT_CATEGORY_MINIMUMS,
    )
    arranged = fp.arrange_frontpage(capped, reference)

    homepage_cutoff = reference - timedelta(hours=FRONTPAGE_FRESH_HOURS)
    arranged = [
        item for item in arranged
        if _keep_on_live_homepage(item, reference, homepage_cutoff)
    ]

    fresh_24h_cutoff = reference - timedelta(hours=24)
    diagnostics = dict(diagnostics)
    diagnostics.update({
        "pool_size": len(pool),
        "primary_pool_size": len(primary),
        "fallback_stories_used": max(0, len(pool) - len(primary)),
        "selection_window_days": fp.PRIMARY_DAYS if len(pool) == len(primary) else fp.FALLBACK_DAYS,
        "frontpage_count": len(arranged),
        "homepage_freshness_hours": FRONTPAGE_FRESH_HOURS,
        "fresh_under_24h": sum(
            1 for item in arranged
            if (fp._frontpage_first_published(item) or datetime.min.replace(tzinfo=timezone.utc)) >= fresh_24h_cutoff
        ),
        "fresh_under_homepage_window": sum(
            1 for item in arranged
            if (fp._frontpage_first_published(item) or datetime.min.replace(tzinfo=timezone.utc)) >= homepage_cutoff
        ),
        "short_briefs_selected": sum(
            1 for item in arranged if fp.editorial_word_count(item) < 200
        ),
        "selected_by_category": dict(Counter(fp.category_key(item) for item in arranged)),
        "selected_by_ward": dict(Counter(fp.ward_for_item(item) or "borough-wide" for item in arranged)),
        "selected_by_source": dict(Counter(fp.source_key(item) for item in arranged)),
    })
    return arranged, diagnostics


def main() -> None:
    # frontpage_pipeline injects editor-written records while rebuilding
    # articles.json. Make that post-injection image boundary use the canonical
    # cards-only normalizer rather than the general image matcher, so a manual
    # source URL cannot re-enter the generated site after initial normalisation.
    fp.enforce_article = cards_policy.enforce_article
    fp.is_low_quality_article = _newsroom_low_quality
    fp._article_rank = _newsroom_rank
    fp.select_frontpage = _newsroom_select_frontpage
    generate_pages.prepare_recommendations = _Edition
    generate_pages.related_stories_markup = _newsroom_related_stories_markup
    generate_pages.read_next_markup = _newsroom_read_next_markup
    generate_pages.main()


if __name__ == "__main__":
    main()

