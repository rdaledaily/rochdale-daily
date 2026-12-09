"""Fail loudly when the autonomous newsroom is stale, starved or losing borough coverage."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from enforce_frontpage_freshness import (
    is_expired_time_sensitive_preview,
    is_expired_today_deadline,
    is_thin_utility_not_frontpage,
)
from enforce_frontpage_freshness import first_published as selector_first_published
from enforce_frontpage_freshness import active_pin as selector_active_pin
from enforce_frontpage_freshness import _position as _frontpage_position
from feature_policy import is_daily_briefing, is_reserve_feature, is_traffic_notice
from search_queries import CATEGORY_QUERIES, ROCHDALE_WARDS

ROOT = Path(__file__).resolve().parents[1]
STATUS_PATH = ROOT / "scraper_status.json"
ARTICLES_PATH = ROOT / "articles.json"
FRONTPAGE_PATH = ROOT / "articles" / "frontpage.json"
HEALTH_PATH = ROOT / "scraper_health.json"
MIN_LIVE_STORIES = int(os.getenv("MIN_LIVE_STORIES", "40"))
MIN_FRESH_FRONTPAGE_STORIES = int(os.getenv("MIN_FRESH_FRONTPAGE_STORIES", "0"))
FRONTPAGE_MIN_ARTICLES = int(os.getenv("FRONTPAGE_MIN_ARTICLES", "12"))
MAX_FRESH_AGE_HOURS = int(os.getenv("SCRAPER_HEALTH_FRESH_HOURS", "24"))
TOP_STORY_FRESH_HOURS = int(os.getenv("SCRAPER_HEALTH_TOP_FRESH_HOURS", "6"))


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)


def published_at(article: dict[str, Any]) -> datetime | None:
    """Return the original publication time, never a scrape/re-render timestamp."""
    return parse_dt(article.get("first_published_at") or article.get("published_at"))


def verified_development_at(article: dict[str, Any]) -> datetime | None:
    """Return the newest explicit timestamped update for a developing story.

    `last_updated_at` and `scraped_at` are deliberately ignored here. Several
    maintenance steps normalise those fields, so treating them as freshness
    would let a re-render make an old story look new. Only a story explicitly
    marked live/breaking/ongoing and carrying a timestamp in `live_updates[]`
    may earn freshness from an update.
    """
    if not (
        article.get("live_story") is True
        or article.get("breaking_news") is True
        or article.get("is_ongoing") is True
    ):
        return None
    raw_updates = article.get("live_updates") or []
    if not isinstance(raw_updates, list):
        return None
    timestamps: list[datetime] = []
    for update in raw_updates:
        if not isinstance(update, dict):
            continue
        parsed = parse_dt(
            update.get("timestamp")
            or update.get("updated_at")
            or update.get("published_at")
        )
        if parsed is not None:
            timestamps.append(parsed)
    return max(timestamps) if timestamps else None


def freshness_at(article: dict[str, Any]) -> datetime | None:
    """The homepage selector's own freshness clock: first publication.

    A timestamped live update does not renew a story's homepage window; that
    is the selector's deliberate rule (enforce_frontpage_freshness:
    is_recent_live_update, pinned by test_recent_live_edit_does_not_renew_
    original_publication_window). This audit used to count the update as
    fresh anyway, so it disagreed with the page it audits: measured 5-6 Nov
    2026, 22 fast-lane runs failed with "homepage has 11 stories despite 12
    eligible" because of one old story carrying a new update. The failure
    came BEFORE the commit step, so nothing those runs found was published
    and the paper froze through both mornings. One clock, owned by the
    selector, so the two can never disagree again.
    """
    return selector_first_published(article)


def required_live_articles(configured_minimum: int, eligible_fresh_count: int) -> int:
    """Never require stale/junk publication merely to satisfy a numeric floor.

    The live scrape snapshot cannot be expected to contain eight publishable
    current stories when only two genuinely fresh eligible stories exist. When
    supply supports the configured floor, the full floor still applies.
    """
    if configured_minimum <= 0 or eligible_fresh_count <= 0:
        return 0
    return min(configured_minimum, eligible_fresh_count)


def is_eligible_news_article(article: Any) -> bool:
    if not isinstance(article, dict):
        return False
    if str(article.get("status") or "published").lower() != "published":
        return False
    if article.get("requires_approval"):
        return False
    if article.get("exclude_from_frontpage") is True:
        return False
    # A paid-for advertisement feature is not news. It is held below the top
    # nine homepage positions, so it must not be counted as fresh news that
    # ought to be in the top three.
    if article.get("sponsored") is True:
        return False
    if str(article.get("source_kind") or "").lower() == "event":
        return False
    if str(article.get("category") or "").lower() == "events":
        return False
    return True


def is_frontpage_eligible_news_article(article: Any, now: datetime) -> bool:
    """Use the same editorial exclusions as the final homepage freshness pass."""
    if not is_eligible_news_article(article):
        return False
    assert isinstance(article, dict)
    if is_thin_utility_not_frontpage(article):
        return False
    if is_expired_today_deadline(article, now):
        return False
    if is_expired_time_sensitive_preview(article, now):
        return False
    return True


def can_lead_homepage(article: dict[str, Any]) -> bool:
    """Whether the homepage selector may put this story in the top three.

    The selector never lifts a quiet-news reserve feature (editor's rule,
    24 Oct 2026) or a Morning Briefing / Evening Wrap-Up (held below the top
    nine, ensure_manual_frontpage) into the top three, so a fresh one is not
    evidence of a missing lead. Measured 8 Nov 2026: the 09:04 morning
    briefing was the only story under six hours old, sat at position 6 as
    designed, and failed the fast-lane run."""
    # Traffic notices are held below the top nine too (9 Nov 2026), so a fresh
    # roadworks notice outside the top three is the rule working, not a fault.
    return (
        not is_reserve_feature(article)
        and not is_daily_briefing(article)
        and not is_traffic_notice(article)
    )


def zero_new_attempts_are_starvation(
    *,
    attempted_rewrites: int,
    new_articles: int,
    collector_errors: Any,
    fresh_frontpage_count: int,
    required_fresh_frontpage: int,
) -> bool:
    """Distinguish a broken rewrite lane from a correctly selective newsroom.

    Finding five candidate leads does not create an obligation to publish five
    stories. They may all be adverts, non-local, unsupported, duplicate or fail
    copying/legal/editorial checks. If the current edition still meets the
    achievable freshness requirement and collection itself is healthy, zero new
    publications is a valid outcome and must not encourage junk or stale filler.

    It becomes starvation when the run also lacks the required fresh homepage
    supply, or when collector failures mean the zero result may be technical.
    """
    if attempted_rewrites < 5 or new_articles > 0:
        return False
    has_collector_errors = bool(collector_errors)
    lacks_fresh_supply = fresh_frontpage_count < required_fresh_frontpage
    return has_collector_errors or lacks_fresh_supply


def plan_coverage(records: list[Any], wards: set[str]) -> tuple[set[str], set[str]]:
    """Categories and wards a search plan covers.

    Coverage is judged on the full alternating rotation (search_plan.py runs
    half the rotating searches per run), and a ward counts as covered when it
    has its own search or is named inside a grouped ``wards:N`` search.
    """
    categories: set[str] = set()
    covered: set[str] = set()
    lowered = {ward: ward.lower() for ward in wards}
    for item in records:
        if not isinstance(item, dict):
            continue
        category = str(item.get("category") or "").strip().lower()
        label = str(item.get("label") or "")
        if label.startswith("category:"):
            categories.add(label.split(":", 1)[1].strip().lower())
        elif category:
            categories.add(category)
        ward = str(item.get("ward") or "").strip()
        if ward:
            covered.add(ward)
        query = str(item.get("query") or "").lower()
        for name, low in lowered.items():
            if f'"{low}"' in query:
                covered.add(name)
    return categories, covered


def main() -> None:
    status = read_json(STATUS_PATH, {})
    frontpage = read_json(FRONTPAGE_PATH, {})
    public_feed = read_json(ARTICLES_PATH, [])
    articles = frontpage.get("articles", []) if isinstance(frontpage, dict) else []
    if not isinstance(articles, list):
        articles = []
    if not isinstance(public_feed, list):
        public_feed = []

    now = datetime.now(timezone.utc)
    fresh_cutoff = now - timedelta(hours=MAX_FRESH_AGE_HOURS)
    top_fresh_cutoff = now - timedelta(hours=TOP_STORY_FRESH_HOURS)
    epoch_floor = datetime.min.replace(tzinfo=timezone.utc)

    valid_articles = [article for article in articles if isinstance(article, dict)]
    eligible_news_feed = [article for article in public_feed if is_eligible_news_article(article)]
    frontpage_eligible_feed = [
        article for article in eligible_news_feed if is_frontpage_eligible_news_article(article, now)
    ]
    eligible_fresh_feed = [
        article
        for article in frontpage_eligible_feed
        if (freshness_at(article) or epoch_floor) >= fresh_cutoff
    ]
    fresh = [
        article
        for article in valid_articles
        if (freshness_at(article) or epoch_floor) >= fresh_cutoff
    ]
    top_three = valid_articles[:3]
    top_three_fresh = [
        article
        for article in top_three
        if (freshness_at(article) or epoch_floor) >= top_fresh_cutoff
    ]
    lead_first_published = published_at(valid_articles[0]) if valid_articles else None
    lead_freshness = freshness_at(valid_articles[0]) if valid_articles else None
    eligible_top_fresh = [
        article
        for article in frontpage_eligible_feed
        if can_lead_homepage(article)
        and (freshness_at(article) or epoch_floor) >= top_fresh_cutoff
    ]

    raw_candidates = int(status.get("raw_candidates") or 0)
    new_articles = int(status.get("new_articles") or 0)
    live_articles = int(status.get("live_articles") or 0)
    attempted_rewrites = int(status.get("attempted_rewrites") or 0)
    collector_errors = status.get("collector_errors") or {}

    search_records = status.get("search_queries") or []
    if not isinstance(search_records, list):
        search_records = []
    coverage_records = status.get("search_plan_rotation") or search_records
    if not isinstance(coverage_records, list):
        coverage_records = search_records
    required_categories = {str(category).lower() for category, _query in CATEGORY_QUERIES}
    required_wards = set(ROCHDALE_WARDS)
    searched_categories, searched_wards = plan_coverage(coverage_records, required_wards)
    missing_categories = sorted(required_categories - searched_categories)
    missing_wards = sorted(required_wards - searched_wards)

    required_fresh_frontpage = min(
        MIN_FRESH_FRONTPAGE_STORIES,
        len(eligible_fresh_feed),
    ) if MIN_FRESH_FRONTPAGE_STORIES > 0 else 0
    required_live_this_run = required_live_articles(
        MIN_LIVE_STORIES,
        len(eligible_fresh_feed),
    )

    zero_new_after_editorial_rejection = (
        attempted_rewrites >= 5
        and new_articles == 0
        and not zero_new_attempts_are_starvation(
            attempted_rewrites=attempted_rewrites,
            new_articles=new_articles,
            collector_errors=collector_errors,
            fresh_frontpage_count=len(fresh),
            required_fresh_frontpage=required_fresh_frontpage,
        )
    )

    failures: list[str] = []
    if raw_candidates > 0 and not search_records:
        failures.append("discovery produced candidates but recorded no search-query execution plan")
    if search_records and missing_categories:
        failures.append("search plan missed required categories: " + ", ".join(missing_categories))
    if search_records and missing_wards:
        failures.append("search plan missed required wards: " + ", ".join(missing_wards))

    if zero_new_attempts_are_starvation(
        attempted_rewrites=attempted_rewrites,
        new_articles=new_articles,
        collector_errors=collector_errors,
        fresh_frontpage_count=len(fresh),
        required_fresh_frontpage=required_fresh_frontpage,
    ):
        failures.append(
            f"automated newsroom attempted {attempted_rewrites} rewrites, published no new articles, "
            "and the run also shows a freshness shortfall or collector failure"
        )

    if live_articles < required_live_this_run:
        failures.append(
            f"live article count {live_articles} is below achievable minimum "
            f"{required_live_this_run} (configured {MIN_LIVE_STORIES}; "
            f"{len(eligible_fresh_feed)} fresh eligible stories available)"
        )
    if raw_candidates > 0 and len(fresh) < required_fresh_frontpage:
        failures.append(
            f"fresh homepage count {len(fresh)} is below achievable minimum "
            f"{required_fresh_frontpage} within {MAX_FRESH_AGE_HOURS} hours "
            f"({len(eligible_fresh_feed)} eligible fresh reservoir stories available)"
        )
    if raw_candidates > 0 and new_articles > 0 and not fresh:
        failures.append(
            "discovery produced new articles but the homepage contains no story first published "
            "or materially updated in the last "
            f"{MAX_FRESH_AGE_HOURS} hours"
        )
    # The selector never overrides an editor's explicit slot choice; if all
    # three top slots carry an active frontpage_position pin, that is a
    # decision, not a fault (arrange_top_stories in the selector).
    top_three_editor_positioned = len(top_three) == 3 and all(
        selector_active_pin(article, now) and 1 <= _frontpage_position(article) <= 3
        for article in top_three
    )
    if (
        raw_candidates > 0
        and new_articles > 0
        and eligible_top_fresh
        and not top_three_fresh
        and not top_three_editor_positioned
    ):
        failures.append(
            "the public feed contains eligible news first published or materially updated in the last "
            f"{TOP_STORY_FRESH_HOURS} hours but none appears in the top three homepage stories"
        )
    # Editor, 18 Nov 2026: every active editor pin leads, however old the
    # story (the selector does exactly that). An old pinned lead is a decision,
    # not a fault: it is reported as a warning naming the pin and its expiry.
    # Until 9 Dec 2026 it failed the run, so nothing that run found was saved.
    stale_pinned_lead = None
    if raw_candidates > 0 and new_articles > 0 and valid_articles and (
        lead_freshness is None or lead_freshness < fresh_cutoff
    ) and selector_active_pin(valid_articles[0], now):
        stale_pinned_lead = valid_articles[0]
    elif raw_candidates > 0 and new_articles > 0 and valid_articles and (
        lead_freshness is None or lead_freshness < fresh_cutoff
    ):
        failures.append(
            "discovery produced new articles but the homepage lead has neither a recent first publication "
            "nor a recent verified timestamped development"
        )

    if (
        FRONTPAGE_MIN_ARTICLES > 0
        and len(eligible_fresh_feed) >= FRONTPAGE_MIN_ARTICLES
        and len(valid_articles) < FRONTPAGE_MIN_ARTICLES
    ):
        failures.append(
            f"homepage has {len(valid_articles)} stories despite "
            f"{len(eligible_fresh_feed)} eligible fresh reservoir stories; "
            f"configured minimum is {FRONTPAGE_MIN_ARTICLES}"
        )

    collapse_floor = min(3, len(eligible_fresh_feed))
    if len(valid_articles) < collapse_floor:
        failures.append(
            f"homepage collapsed to {len(valid_articles)} stories despite "
            f"{len(eligible_fresh_feed)} eligible stories inside the "
            f"{MAX_FRESH_AGE_HOURS}-hour freshness window"
        )

    # Every floor above is deliberately clamped to achievable supply, so that a
    # quiet borough never forces junk or stale filler onto the page. That clamp
    # also means a collection famine renders a "healthy" three-story edition
    # without a word of complaint. These warnings state the unclamped shortfall
    # so the run log is honest, while leaving publication itself unblocked --
    # the supply watchdog is what fails and notifies.
    warnings: list[str] = []
    if stale_pinned_lead is not None:
        warnings.append(
            "homepage lead is an editor pin older than "
            f"{MAX_FRESH_AGE_HOURS} hours: {str(stale_pinned_lead.get('title') or '')[:90]!r} "
            f"(pinned until {stale_pinned_lead.get('frontpage_until')})"
        )
    if FRONTPAGE_MIN_ARTICLES > 0 and len(valid_articles) < FRONTPAGE_MIN_ARTICLES:
        warnings.append(
            f"homepage rendered {len(valid_articles)} stories against a configured minimum of "
            f"{FRONTPAGE_MIN_ARTICLES}; only {len(eligible_fresh_feed)} eligible stories exist inside "
            f"the {MAX_FRESH_AGE_HOURS}-hour window, so this is a supply shortfall, not a render fault"
        )
    if MIN_LIVE_STORIES > 0 and live_articles < MIN_LIVE_STORIES:
        warnings.append(
            f"this run published {live_articles} live stories against a configured minimum of "
            f"{MIN_LIVE_STORIES}"
        )
    if MIN_FRESH_FRONTPAGE_STORIES > 0 and len(fresh) < MIN_FRESH_FRONTPAGE_STORIES:
        warnings.append(
            f"homepage carries {len(fresh)} stories fresh within {MAX_FRESH_AGE_HOURS} hours "
            f"against a configured minimum of {MIN_FRESH_FRONTPAGE_STORIES}"
        )

    payload = {
        "checked_at": now.isoformat().replace("+00:00", "Z"),
        "raw_candidates": raw_candidates,
        "attempted_rewrites": attempted_rewrites,
        "new_articles": new_articles,
        "live_articles": live_articles,
        "search_query_count": len(search_records),
        "required_category_count": len(required_categories),
        "searched_category_count": len(required_categories & searched_categories),
        "missing_categories": missing_categories,
        "required_ward_count": len(required_wards),
        "searched_ward_count": len(required_wards & searched_wards),
        "missing_wards": missing_wards,
        "eligible_published_news_records": len(eligible_news_feed),
        "frontpage_eligible_news_records": len(frontpage_eligible_feed),
        "eligible_fresh_news_records": len(eligible_fresh_feed),
        "frontpage_articles": len(valid_articles),
        "fresh_frontpage_articles": len(fresh),
        "fresh_top_three_articles": len(top_three_fresh),
        "eligible_top_fresh_feed_articles": len(eligible_top_fresh),
        "configured_minimum_live_articles": MIN_LIVE_STORIES,
        "required_live_articles_this_run": required_live_this_run,
        "configured_minimum_frontpage_articles": FRONTPAGE_MIN_ARTICLES,
        "configured_minimum_fresh_frontpage_articles": MIN_FRESH_FRONTPAGE_STORIES,
        "required_fresh_frontpage_articles_this_run": required_fresh_frontpage,
        "freshness_window_hours": MAX_FRESH_AGE_HOURS,
        "top_story_freshness_hours": TOP_STORY_FRESH_HOURS,
        "lead_first_published_at": lead_first_published.isoformat().replace("+00:00", "Z") if lead_first_published else None,
        "lead_freshness_at": lead_freshness.isoformat().replace("+00:00", "Z") if lead_freshness else None,
        "collector_errors": collector_errors,
        "zero_new_after_editorial_rejection": zero_new_after_editorial_rejection,
        "frontpage_minimum_met": len(valid_articles) >= FRONTPAGE_MIN_ARTICLES,
        "supply_shortfall": bool(warnings),
        "warnings": warnings,
        "status": "failed" if failures else ("short" if warnings else "healthy"),
        "failures": failures,
    }
    HEALTH_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    for warning in warnings:
        print(f"::warning title=Rochdale Daily supply shortfall::{warning}")

    if failures:
        raise SystemExit("; ".join(failures))


if __name__ == "__main__":
    main()
