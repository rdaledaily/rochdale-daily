"""Rochdale-first runtime configuration for the autonomous news pipeline.

The production goal is a borough-wide newsroom, not a narrow fast-scrape lane.
Every run therefore reserves discovery capacity for every configured news beat
and every official Rochdale ward, supplements that with high-value searches,
keeps useful leads between runs, rejects obvious non-news sources before they
consume rewrite capacity, and still applies the strict locality/editorial gates
before publication.
"""
from __future__ import annotations

from dataclasses import fields as dataclass_fields
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from urllib.parse import urlparse

import scraper as core
from search_queries import (
    CATEGORY_QUERIES,
    ROCHDALE_WARDS as SEARCH_WARDS,
    SearchQuery,
    build_search_query_specs,
    ward_query,
)


MIXED_SOURCE_NAMES = {
    "Roch Valley Radio",
    "Roch Valley Radio Local News",
    "Roch Valley Radio Notices",
    "Greater Manchester Police",
    "Greater Manchester Fire and Rescue Service",
    "TfGM Newsroom",
    "TfGM Travel Alerts",
    "Northern News",
    "Northern Service Updates",
    "GMCA News",
    "BBC Manchester",
    "About Manchester",
    "The Independent — Rochdale",
    "Groundwork Greater Manchester",
}

DIRECT_LOCAL_POLITICAL_SOURCES = [
    {
        "name": "Rochdale Labour",
        "url": "https://rochdale.laboursites.org/",
        "default_area": "rochdale",
        "default_category": "politics",
        "trusted_local": True,
        "link_pattern": "/",
    },
    {
        "name": "Rochdale Liberal Democrats",
        "url": "https://www.rochdalelibdems.org.uk/news",
        "default_area": "rochdale",
        "default_category": "politics",
        "trusted_local": True,
        "link_pattern": "/news/|/news/article/",
    },
    {
        "name": "Rochdale Green Party",
        "url": "https://rochdale.greenparty.org.uk/",
        "default_area": "rochdale",
        "default_category": "politics",
        "trusted_local": True,
        "link_pattern": "/",
    },
    {
        "name": "Heywood Middleton North and Rochdale Conservatives",
        "url": "https://www.hmnrconservatives.org.uk/news",
        "default_category": "politics",
        "link_pattern": "/news/",
    },
]

PRIORITY_SEARCHES = [
    SearchQuery("priority:reform-rochdale", 'site:reformparty.uk Rochdale', "politics"),
    SearchQuery("priority:reform-rochdale-local", 'Rochdale "Reform UK" councillor', "politics"),
    SearchQuery("priority:restore-rochdale", 'site:restorebritain.org.uk Rochdale', "politics"),
    SearchQuery("priority:workers-party-rochdale", 'site:workerspartygb.org Rochdale councillor', "politics"),
    SearchQuery("priority:labour-rochdale", 'site:rochdale.laboursites.org Rochdale', "politics"),
    SearchQuery("priority:libdem-rochdale", 'site:rochdalelibdems.org.uk Rochdale', "politics"),
    SearchQuery("priority:green-rochdale", 'site:rochdale.greenparty.org.uk Rochdale', "politics"),
    SearchQuery("priority:conservative-rochdale", 'site:hmnrconservatives.org.uk Rochdale', "politics"),
    SearchQuery(
        "priority:planning-rochdale",
        '(Rochdale OR Heywood OR Middleton OR Littleborough OR Milnrow) '
        '("planning application" OR "planning permission" OR demolition OR development OR HMO)',
        "environment",  # planning folds into environment (3 Sep 2026)
    ),
    SearchQuery(
        "priority:planning-council",
        'site:rochdale.gov.uk (planning OR development OR demolition) '
        '(Rochdale OR Heywood OR Middleton OR Littleborough)',
        "environment",  # planning folds into environment (3 Sep 2026)
    ),
    SearchQuery(
        "priority:crime-fast",
        'site:gmp.police.uk (Rochdale OR Heywood OR Middleton OR Littleborough OR Milnrow) '
        '(arrest OR appeal OR murder OR robbery OR burglary OR assault OR collision OR missing OR wanted)',
        "crime",
    ),
    SearchQuery(
        "priority:crime-web",
        '(Rochdale OR Heywood OR Middleton OR Littleborough OR Milnrow) '
        '(arrested OR jailed OR charged OR police OR stabbing OR shooting OR collision OR crash)',
        "crime",
    ),
    SearchQuery(
        "priority:water",
        '(Rochdale OR Heywood OR Middleton OR Littleborough OR Milnrow OR Newhey) '
        '("water off" OR "no water" OR "burst main" OR "low pressure" OR "United Utilities")',
        "news",
    ),
    SearchQuery(
        "priority:power",
        '(Rochdale OR Heywood OR Middleton OR Littleborough OR Milnrow OR Newhey) '
        '("power cut" OR outage OR electricity OR "Electricity North West")',
        "news",
    ),
    SearchQuery(
        "priority:roads",
        '(Rochdale OR Heywood OR Middleton OR Littleborough OR Milnrow OR Newhey) '
        '(collision OR crash OR "road closed" OR "road closure" OR incident)',
        "traffic",
    ),
    SearchQuery(
        "priority:environment",
        '(Rochdale OR Heywood OR Middleton OR Littleborough OR Milnrow OR Newhey) '
        '(pollution OR landfill OR flooding OR river OR reservoir OR sewage OR wildlife OR environment)',
        "environment",
    ),
]

RESERVOIR_FILE = Path(core.ROOT) / "newsroom_candidates.json"
RESERVOIR_HOURS = max(24, int(os.getenv("CANDIDATE_RESERVOIR_HOURS", "96")))
CANDIDATE_FIELD_NAMES = {item.name for item in dataclass_fields(core.Candidate)}

LOW_VALUE_SOURCE_DOMAINS = {
    "1xbet.com",
    "flashscore.co.uk",
    "jobijoba.co.uk",
    "jobs24.co.uk",
    "simplyhired.co.uk",
    "simplyhired.com",
}
LOW_VALUE_SOURCE_NAMES = (
    "1xbet",
    "flashscore",
    "jobijoba",
    "jobs24",
    "simplyhired",
    "eat jobs",
    # Spam publisher repeatedly entering Google News with fake Rochdale-match livestream links.
    "узнай москву",
)
NON_NEWS_PATH_RE = re.compile(
    r"/(?:contact-us|noindex|privacy|terms|cookies?|police-custody-suites|"
    r"sessions/fitness-classes|live-departures)(?:/|$)",
    re.I,
)
NON_NEWS_TITLE_RE = re.compile(
    r"\b(?:contact details|contact information|how to contact|opening times|"
    r"privacy policy|cookie policy|terms and conditions|live departures|"
    r"fitness classes?|custody centre information)\b",
    re.I,
)
NEWS_ACTION_RE = re.compile(
    r"\b(?:announc|launch|open(?:ed|ing|s)?|clos(?:ed|ing|ure|es)|appoint|"
    r"resign|arrest|charg|jailed|sentenc|appeal|missing|found|collision|crash|"
    r"fire|flood|warning|investigat|prosecut|award|funding|grant|planning|"
    r"approved|refused|vote|election|strike|protest|disruption|cancel)\w*\b",
    re.I,
)
# Share/print/email-a-friend forms repeat a real story's headline ("Email a
# friend — Lisa Riley opens new Peacocks store", Roch Valley Radio
# /news-features/email-friend/1040, 19 Oct 2026), so NEWS_ACTION_RE would
# exempt them. They are never stories in their own right: no exemption.
UTILITY_PAGE_PATH_RE = re.compile(
    r"/(?:email-?(?:a-)?friend|send-to-(?:a-)?friend|share|print)(?:/|$)",
    re.I,
)
UTILITY_PAGE_TITLE_RE = re.compile(
    r"^\W*(?:email\s+(?:this\s+to\s+)?a\s+friend|send\s+to\s+a\s+friend|"
    r"share\s+this|print\s+this)\b",
    re.I,
)


def _candidate_text(candidate) -> str:
    return " ".join(
        str(getattr(candidate, field, "") or "")
        for field in (
            "source_title",
            "source_summary",
            "source_body_excerpt",
            "event_location",
            "source_name",
            "source_url",
        )
    )


def _selection_rank(item) -> tuple[datetime, int, int]:
    """Newest first; prefer grounded publisher material on equal timestamps."""
    published = core.parse_datetime(getattr(item, "source_published_at", ""))
    if published is None:
        published = datetime.min.replace(tzinfo=timezone.utc)
    source_url = str(getattr(item, "source_url", "") or "")
    resolved = 0 if core.is_google_wrapper(source_url) else 1
    source_text = core.normalise_ws(
        " ".join(
            str(getattr(item, field, "") or "")
            for field in ("source_summary", "source_body_excerpt")
        )
    )
    return published, resolved, min(len(source_text), 5000)


def _append_unique(target: list[SearchQuery], seen: set[str], spec: SearchQuery) -> None:
    key = spec.query.casefold().strip()
    if not key or key in seen:
        return
    seen.add(key)
    target.append(spec)


def configure_sources() -> None:
    """Use local sources broadly but require mixed-region publishers to prove locality."""
    # This ticket seller is not a newsroom source. Dedicated event ingestion remains
    # available elsewhere; it must not consume ordinary news discovery/rewrite slots.
    core.DISCOVERY_PAGES[:] = [
        source for source in core.DISCOVERY_PAGES
        if source.get("name") != "What's Occurrin' Events"
    ]

    for source in [*core.DISCOVERY_PAGES, *core.RSS_SOURCES]:
        if source.get("name") in MIXED_SOURCE_NAMES:
            source.pop("trusted_local", None)
            source["default_area"] = ""

    existing_names = {str(source.get("name") or "") for source in core.DISCOVERY_PAGES}
    for source in DIRECT_LOCAL_POLITICAL_SOURCES:
        if source["name"] not in existing_names:
            core.DISCOVERY_PAGES.append(dict(source))

    # The old /news/local-news/ and /news/notices/ indexes now 404. Crawl
    # the functioning news homepage and keep strict per-article borough checks
    # because this publisher also covers Bury and Bolton.
    core.DISCOVERY_PAGES[:] = [
        source for source in core.DISCOVERY_PAGES
        if source.get("name") != "Roch Valley Radio Notices"
    ]
    for source in core.DISCOVERY_PAGES:
        if source.get("name") == "Roch Valley Radio Local News":
            source["url"] = "https://www.rochvalleyradio.com/"
            source["link_pattern"] = "/news-features/"
            source.pop("trusted_local", None)
            source["default_area"] = ""
    core.DISCOVERY_LISTING_OVERRIDES["Roch Valley Radio Local News"] = [
        "https://www.rochvalleyradio.com/"
    ]


def configure_runtime_depth() -> None:
    """Respect the workload budget selected by each production workflow.

    The fast and deep lanes intentionally use different limits in GitHub Actions.
    Do not raise those environment-driven values here: doing so silently turns the
    bounded fast lane back into a broad crawl and can also inflate the deep lane
    until it hits its workflow timeout.
    """
    core.log.info(
        "Runtime budget: timeout=%ss discovery_links=%s rss_items=%s pages=%s "
        "balanced_limit=%s slow_failure_threshold=%s slow_bench_hours=%s",
        core.REQUEST_TIMEOUT,
        core.DISCOVERY_LINKS_PER_SOURCE,
        core.RSS_ITEMS_PER_SOURCE,
        core.DISCOVERY_PAGE_LIMIT,
        core.MIN_BALANCED_SELECTION_LIMIT,
        getattr(core, "SLOW_DOMAIN_FAILURE_THRESHOLD", "n/a"),
        getattr(core, "SLOW_DOMAIN_BENCH_HOURS", "n/a"),
    )


def configure_source_quality_gate() -> None:
    """Stop betting, jobs and scoreboards from masquerading as journalism."""
    original = core.source_is_denied

    def denied(source_name: str = "", source_url: str = "") -> bool:
        host = (urlparse(str(source_url or "")).hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        if any(host == domain or host.endswith("." + domain) for domain in LOW_VALUE_SOURCE_DOMAINS):
            return True
        lowered_name = core.normalise_ws(source_name).casefold()
        if any(marker in lowered_name for marker in LOW_VALUE_SOURCE_NAMES):
            return True
        return original(source_name, source_url)

    core.source_is_denied = denied


TRUSTED_NEWS_DESK_SEARCHES = (
    SearchQuery("source:roch-valley-radio", "site:rochvalleyradio.com/news-features/ (Rochdale OR Heywood OR Middleton OR Littleborough OR Milnrow OR Newhey)"),
    SearchQuery("source:manchester-evening-news", "site:manchestereveningnews.co.uk (Rochdale OR Heywood OR Middleton OR Littleborough OR Milnrow OR Newhey)"),
    SearchQuery("source:rochdale-times", "site:rochdaletimes.co.uk (Rochdale OR Heywood OR Middleton OR Littleborough OR Milnrow OR Newhey)"),
)


def configure_searches(now: datetime | None = None) -> None:
    """Guarantee borough breadth inside the 68-query Google News safety ceiling.

    The previous half-hour wrapper concatenated two quarter-hour shards and then
    truncated the combined list to 68. In practice the priority/always-on front
    of the list consumed the budget and the second shard -- including many ward
    and category searches -- never ran. The new plan reserves slots explicitly:
    every configured category, every official ward, then all high-value searches.
    Remaining capacity rotates through the deeper topic/source/councillor matrix.
    """
    current = now or datetime.now(timezone.utc)
    combined: list[SearchQuery] = []
    seen: set[str] = set()

    # First-class newsroom coverage: never allow priorities to crowd these out.
    for category, query in CATEGORY_QUERIES:
        _append_unique(combined, seen, SearchQuery(f"category:{category}", query, category))
    for ward in SEARCH_WARDS:
        _append_unique(combined, seen, ward_query(ward))

    # Always include the three accepted local news publishers, even when
    # rotated general-source searches are crowded out by category and ward slots.
    for spec in TRUSTED_NEWS_DESK_SEARCHES:
        _append_unique(combined, seen, spec)

    # Breaking/high-value desk searches, including EXTRA_FRESH_SEARCHES appended
    # by run_newspaper_pipeline.py before configure() is called.
    for spec in PRIORITY_SEARCHES:
        _append_unique(combined, seen, spec)

    # Fill the remaining safe capacity from both logical quarter-hour shards so
    # detailed topics, named places, councillors and source-specific queries keep
    # rotating without sacrificing the guaranteed borough matrix above.
    synthetic_minutes = (5, 20) if current.minute < 30 else (35, 50)
    for minute in synthetic_minutes:
        synthetic = current.replace(minute=minute, second=0, microsecond=0)
        for spec in build_search_query_specs(max_queries=68, now=synthetic):
            _append_unique(combined, seen, spec)

    # Honour the fast workflow's actual query budget. A hard-coded 68 here
    # previously overrode GOOGLE_SEARCH_QUERY_LIMIT=36, forcing dozens of
    # sequential RSS fetches before the newsroom could process any story.
    # Preserve guaranteed category, ward and accepted-local-publisher slots.
    guaranteed_slots = (
        len(CATEGORY_QUERIES) + len(SEARCH_WARDS) + len(TRUSTED_NEWS_DESK_SEARCHES)
    )
    search_limit = min(68, max(guaranteed_slots, core.GOOGLE_SEARCH_QUERY_LIMIT))
    combined = combined[:search_limit]
    # Merge the never-matching single-ward / single-site searches and rotate
    # the rest, so Google stops answering with block pages (search_plan.py).
    import search_plan
    combined = search_plan.plan(
        combined,
        lambda label, query, category: SearchQuery(label, query, category),
        current,
    )
    core.SEARCH_QUERY_SPECS = combined
    core.SEARCH_PLAN_ROTATION = list(search_plan.LAST_ROTATION)
    core.SEARCH_GROUPS = [spec.query for spec in core.SEARCH_QUERY_SPECS]
    core.log.info(
        "Borough search plan: %d queries; guaranteed categories=%d wards=%d; priority=%d",
        len(core.SEARCH_QUERY_SPECS),
        len(CATEGORY_QUERIES),
        len(SEARCH_WARDS),
        len(PRIORITY_SEARCHES),
    )


def _candidate_to_record(candidate) -> dict:
    return {
        name: getattr(candidate, name)
        for name in CANDIDATE_FIELD_NAMES
    }


def _candidate_from_record(record: dict):
    if not isinstance(record, dict):
        return None
    kwargs = {name: record.get(name) for name in CANDIDATE_FIELD_NAMES if name in record}
    try:
        return core.Candidate(**kwargs)
    except (TypeError, ValueError):
        return None


def _candidate_identity(candidate) -> str:
    url = core.canonicalise_url(str(getattr(candidate, "source_url", "") or ""))
    if url:
        return url
    return "|".join(
        (
            core.normalise_ws(getattr(candidate, "source_name", "")).casefold(),
            core.normalise_ws(getattr(candidate, "source_title", "")).casefold(),
            str(getattr(candidate, "source_published_at", "") or ""),
        )
    )


def _candidate_richness(candidate) -> tuple[int, datetime]:
    text = core.normalise_ws(
        f"{getattr(candidate, 'source_summary', '')} {getattr(candidate, 'source_body_excerpt', '')}"
    )
    published = core.parse_datetime(getattr(candidate, "source_published_at", ""))
    return len(text), published or datetime.min.replace(tzinfo=timezone.utc)


def _is_bare_site_name_page(candidate) -> bool:
    """True for a page whose only content is the publisher's own name.

    publicaccess.rochdale.gov.uk/online-applications/ arrived 19 Oct 2026 with
    title, summary and body all reading "Rochdale Borough Council". Real
    planning-application pages on the same host carry an address and a
    proposal, so this keys on the absence of content, not on the host.
    """
    name = core.normalise_ws(str(getattr(candidate, "source_name", "") or "")).casefold()
    title = core.normalise_ws(str(getattr(candidate, "source_title", "") or "")).casefold()
    if not name:
        return False
    for separator in (" - ", " | ", " — ", " – "):
        while title.endswith(separator + name):
            title = title[: -len(separator + name)].strip()
    if title not in {"", name}:
        return False
    rest = core.normalise_ws(
        f"{getattr(candidate, 'source_summary', '') or ''} "
        f"{getattr(candidate, 'source_body_excerpt', '') or ''}"
    ).casefold().replace(name, " ")
    return len(core.normalise_ws(rest)) < 40


def reservoir_junk_reason(candidate, blocklist=None) -> str:
    """Name the reason a lead must never sit in the reservoir, or return "".

    Until 19 Oct 2026 the reservoir only checked event kind, denied source and
    age, then was saved BEFORE deduplicate_and_cross_reference applied the
    editorial blocklist. Blocked and static pages were therefore dropped from
    each run yet kept for 96 hours and re-loaded every run, and the candidate
    autopsy (which reads the file) counted them as "would publish": 8 of 102
    leads on 19 Oct. Every check here is one the pipeline already makes later;
    running it at the door keeps the reservoir and the autopsy honest.
    """
    source_name = str(getattr(candidate, "source_name", "") or "")
    source_url = str(getattr(candidate, "source_url", "") or "")
    publisher_url = str(getattr(candidate, "publisher_home_url", "") or "")
    title = str(getattr(candidate, "source_title", "") or "")
    if core.source_is_denied(source_name, source_url):
        return "denied source"
    # Google News wrappers hide the real host; the entry's own publisher URL
    # does not (uco.es piracy pages: denied by host, but arriving as
    # news.google.com links).
    if publisher_url and core.source_is_denied("", publisher_url):
        return "denied publisher host"
    if core.is_own_publication(candidate):
        return "Rochdale Daily's own article"
    if blocklist is None:
        blocklist = core.load_story_blocklist()
    if core.is_blocked_text(title, source_url, blocklist):
        return "editorial blocklist or stream spam"
    path = urlparse(source_url).path or ""
    if UTILITY_PAGE_PATH_RE.search(path) or UTILITY_PAGE_TITLE_RE.search(title):
        return "share/print utility page"
    if _looks_like_static_non_news(candidate):
        return "static non-news page"
    if _is_bare_site_name_page(candidate):
        return "page carries only the site name"
    return ""


def _reservoir_candidate_allowed(candidate, blocklist=None) -> bool:
    if str(getattr(candidate, "source_kind", "") or "") == "event":
        return False
    reason = reservoir_junk_reason(candidate, blocklist)
    if reason:
        core.log.info(
            "Kept out of candidate reservoir (%s): %s | %s",
            reason,
            getattr(candidate, "source_title", ""),
            getattr(candidate, "source_url", ""),
        )
        return False
    published = core.parse_datetime(getattr(candidate, "source_published_at", ""))
    if published is None:
        return False
    age = datetime.now(timezone.utc) - published
    return timedelta(minutes=-30) <= age <= timedelta(hours=RESERVOIR_HOURS)


def _load_reservoir() -> list:
    if not RESERVOIR_FILE.exists():
        return []
    try:
        payload = json.loads(RESERVOIR_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    records = payload.get("candidates", []) if isinstance(payload, dict) else payload
    candidates = []
    blocklist = core.load_story_blocklist()
    for record in records if isinstance(records, list) else []:
        candidate = _candidate_from_record(record)
        if candidate is not None and _reservoir_candidate_allowed(candidate, blocklist):
            candidates.append(candidate)
    return candidates


def _save_reservoir(candidates: list) -> None:
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "retention_hours": RESERVOIR_HOURS,
        "count": len(candidates),
        "candidates": [_candidate_to_record(candidate) for candidate in candidates],
    }
    temporary = RESERVOIR_FILE.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(RESERVOIR_FILE)


def configure_candidate_reservoir() -> None:
    """Keep discovered leads until processed or stale instead of losing them per run."""
    original = core.deduplicate_and_cross_reference

    def with_reservoir(current_candidates):
        previous = _load_reservoir()
        # Deep/browser runs get another chance to resolve wrappers first seen by
        # fast runs. Fast runs retain them for the next resolver rather than
        # throwing the lead away because its snippet is too short.
        if previous and bool(getattr(core, "BROWSER_RENDER_ENABLED", False)):
            try:
                core.apply_google_news_resolution(previous)
            except Exception as exc:
                core.log.debug("Reservoir wrapper resolution failed: %s", exc)

        merged: dict[str, object] = {}
        blocklist = core.load_story_blocklist()
        for candidate in [*previous, *list(current_candidates)]:
            if not _reservoir_candidate_allowed(candidate, blocklist):
                continue
            key = _candidate_identity(candidate)
            if not key:
                continue
            prior = merged.get(key)
            if prior is None or _candidate_richness(candidate) >= _candidate_richness(prior):
                merged[key] = candidate

        durable = sorted(merged.values(), key=_selection_rank, reverse=True)
        _save_reservoir(durable)

        # The durable file can retain 96h for deep recovery, while each run only
        # sends candidates through today's configured freshness window (14h in
        # the fast lane). This cannot reintroduce stale homepage material.
        active = [
            candidate for candidate in durable
            if core.is_fresh(core.parse_datetime(getattr(candidate, "source_published_at", "")))
        ]
        core.log.info(
            "Candidate reservoir: %d retained, %d eligible in this run's %dh window",
            len(durable),
            len(active),
            int(core.MAX_NEWS_AGE_HOURS),
        )
        return original(active)

    core.deduplicate_and_cross_reference = with_reservoir


def _looks_like_static_non_news(candidate) -> bool:
    title = core.normalise_ws(str(getattr(candidate, "source_title", "") or ""))
    text = _candidate_text(candidate)
    path = urlparse(str(getattr(candidate, "source_url", "") or "")).path or ""
    if NEWS_ACTION_RE.search(text):
        return False
    return bool(NON_NEWS_PATH_RE.search(path) or NON_NEWS_TITLE_RE.search(title))


def configure_pre_rewrite_locality_gate() -> None:
    """Reject rival geography, static service pages and unusable wrappers before AI spend."""
    original = core.candidate_is_rewrite_eligible

    def rochdale_first(candidate, existing_by_story):
        text = _candidate_text(candidate)
        if _looks_like_static_non_news(candidate):
            core.log.info(
                "Rejected static/non-news page before rewrite: %s | %s",
                getattr(candidate, "source_title", ""),
                getattr(candidate, "source_url", ""),
            )
            return False
        if core.has_disqualifying_evidence(text, candidate.source_name, candidate.source_url):
            return False

        host = (urlparse(str(candidate.source_url or "")).hostname or "").lower().removeprefix("www.")
        is_roch_valley_radio = host == "rochvalleyradio.com" or host.endswith(".rochvalleyradio.com") or str(candidate.source_name).startswith("Roch Valley Radio")
        if is_roch_valley_radio:
            # The publisher covers neighbouring towns. Require locality in the
            # story's own headline/summary, not the outlet name, RSS default
            # area, or homepage boilerplate captured in a long body excerpt.
            lead = core.normalise_ws(f"{candidate.source_title} {candidate.source_summary}")
            if not core.is_local(lead, candidate.source_name, candidate.source_url):
                return False
        if candidate.source_name in MIXED_SOURCE_NAMES or is_roch_valley_radio:
            probe = {
                "title": candidate.source_title,
                "excerpt": candidate.source_summary,
                "summary": candidate.source_summary,
                "content_html": candidate.source_body_excerpt,
                "event_location": candidate.event_location,
                "source_name": candidate.source_name,
                "source_url": candidate.source_url,
                "area": "",
            }
            if not core.article_is_local(probe) and not core.rochdale_traffic_area(text):
                if not core.BOROUGH_FINISHED_LOCATION_RE.search(core.normalise_ws(text)):
                    return False

        if core.is_google_wrapper(str(candidate.source_url or "")):
            substance = core.normalise_ws(
                f"{candidate.source_summary or ''} {candidate.source_body_excerpt or ''}"
            )
            if len(substance) < 500:
                return False

        return original(candidate, existing_by_story)

    core.candidate_is_rewrite_eligible = rochdale_first


def configure_fresh_selection() -> None:
    """Make every balanced-selection reservation choose the freshest candidate."""
    original = core.balanced_select

    def freshest_first(items, *args, **kwargs):
        ordered = sorted(list(items), key=_selection_rank, reverse=True)
        return original(ordered, *args, **kwargs)

    core.balanced_select = freshest_first


def configure() -> None:
    configure_source_quality_gate()
    configure_sources()
    configure_runtime_depth()
    configure_searches()
    configure_candidate_reservoir()
    configure_pre_rewrite_locality_gate()
    configure_fresh_selection()


if __name__ == "__main__":
    configure()
    raise SystemExit(core.main())
