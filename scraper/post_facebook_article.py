#!/usr/bin/env python3
"""Post Rochdale Daily's strongest fresh stories to its Facebook Page.

Rebuilt 28 October 2026 from the reader-behaviour report:

* GA (9-27 Oct): 894 readers came from Facebook and stayed 9 seconds; 890
  never returned. Story views by type: crime and court 11.7 per story,
  council money 9.7, events 6.9, roadworks 5.6, folklore 4.3, Morning
  Briefings 2.6.
* Meta is testing a cap of two link posts a month for unverified Pages; links
  in comments are not capped, and only about 2% of Facebook's most-viewed
  posts carry a link.

So each post is now a PHOTO post (the story's own image: the source
organisation's original where Rochdale Daily holds its permission, cached
under assets/img/cards/ by licensed_source_images.py) carrying the social
headline and the key facts, with the article link placed as the Page's first
comment. Posts go out in six fixed local-time slots, at most seven a day, and
the strongest story wins each slot.

It does not automate likes, follows, messages or comments on anyone else's
posts. The only comment it writes is the Page's own link under its own post.

Required environment variables:
  FACEBOOK_PAGE_ACCESS_TOKEN  (Page token with pages_manage_posts and
                               pages_manage_engagement)

Optional:
  FACEBOOK_GRAPH_VERSION (default: v26.0)
  FACEBOOK_STATE_PATH (default: facebook/facebook_posted.json)
  FACEBOOK_RESULT_PATH (default: facebook/facebook_last_result.json)
  FACEBOOK_MAX_ARTICLE_AGE_HOURS (default: 36; 0 disables age filtering)
  FACEBOOK_SCHEDULE (default: slots; "as-published" posts each story as it goes live)
  FACEBOOK_MIN_POST_INTERVAL_MINUTES (default: 60 in slots mode, 20 as-published)
  FACEBOOK_SLOT_HOURS (default: "7,12,15,17,20,22", Europe/London; slots mode)
  FACEBOOK_POSTING_HOURS (default: "7-22", Europe/London; as-published mode)
  FACEBOOK_MAX_POSTS_PER_DAY (default: 7 in slots mode, 30 as-published)
  FACEBOOK_TODAY_MAX_AGE_HOURS (default: 12; how long a story that affects
                               readers today stays in the immediate lane)
  FACEBOOK_DRY_RUN (1/true/yes to avoid the Graph API calls)

FACEBOOK_SCHEDULE=as-published (editor, 17 Nov 2026: "every other newspaper
is beating us by about 12 hours") replaces the six fixed slots. Measured 7-17
Nov: 76 stories qualified for Facebook, 47 were posted a median 3.0 hours
after they went live (p90 20.3h) and 29 never posted at all, because six
slots a day cannot carry 7-8 stories a day. In as-published mode the newest
unposted story goes out on the first run after it is live, one per run, with
FACEBOOK_MIN_POST_INTERVAL_MINUTES between posts, inside
FACEBOOK_POSTING_HOURS (default "7-22", UK time) and up to
FACEBOOK_MAX_POSTS_PER_DAY. Replaying the same ten days with a 20-minute gap
posts all 76, a median 0.3 hours after they go live. FACEBOOK_SCHEDULE=slots
keeps the old programme.

Stories that affect readers TODAY (traffic incidents, power cuts, school,
nursery and college closures, missing persons, public warnings; see
affects_today.py) skip the slots entirely (editor, 17 Nov 2026). They post on
the first run after they go live, at any hour, every one of them, and they do
not use up a slot, the cooldown or the daily limit, so the scheduled
programme carries on around them.
"""
from __future__ import annotations

import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reader_copy import clean_social_headline, split_sentences  # noqa: E402
from affects_today import today_kind  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ARTICLES_PATH = ROOT / "articles.json"
SITE = "https://rochdaledaily.co.uk"
SITE_BASE = SITE + "/articles/"
LONDON = ZoneInfo("Europe/London")

# Measured mean views per story, 9-27 Oct 2026 (reader-behaviour report),
# scaled to a weight. Briefings, sponsored items and filler features are not
# eligible at all.
CATEGORY_WEIGHT = {
    "crime": 3.0, "court": 3.0, "politics": 2.6, "council": 2.6, "health": 2.2,
    "education": 2.2, "news": 2.0, "community": 2.0, "business": 1.9,
    "sport": 1.9, "environment": 1.8, "housing": 2.2, "events": 1.6,
    "traffic": 1.3, "transport": 1.3, "roadworks": 1.2, "weather": 1.2,
}
REAL_PHOTO_STATUSES = {
    "editorial-photo", "source-photo-cached", "commons-photo-cached",
    "cards-library-photo",
}
NO_COMMENT_INVITE = {"crime", "court"}


def env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def truthy(name: str) -> bool:
    return env(name).lower() in {"1", "true", "yes", "on"}


def int_env(name: str, default: int, minimum: int = 0) -> int:
    try:
        return max(minimum, int(env(name, str(default)) or str(default)))
    except ValueError:
        return default


def slot_hours() -> tuple[int, ...]:
    hours: list[int] = []
    for part in env("FACEBOOK_SLOT_HOURS", "7,12,15,17,20,22").split(","):
        try:
            value = int(part.strip())
        except ValueError:
            continue
        if 0 <= value <= 23:
            hours.append(value)
    return tuple(sorted(set(hours))) or (7, 12, 15, 17, 20, 22)


def schedule_mode() -> str:
    """'as-published' or 'slots' (the old six-slot programme)."""
    mode = env("FACEBOOK_SCHEDULE", "slots").lower().replace("_", "-")
    return "as-published" if mode in {"as-published", "live", "immediate"} else "slots"


def posting_hours() -> tuple[int, int]:
    """First and last UK clock hour in which as-published posts may go out."""
    raw = env("FACEBOOK_POSTING_HOURS", "7-22")
    try:
        first, last = (int(part) for part in raw.split("-", 1))
    except ValueError:
        return 7, 22
    if not (0 <= first <= 23 and 0 <= last <= 23 and first <= last):
        return 7, 22
    return first, last


def parse_dt(value: Any) -> datetime:
    text = str(value or "").strip()
    if not text:
        return datetime.max.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return datetime.max.replace(tzinfo=timezone.utc)


MISSING = datetime.max.replace(tzinfo=timezone.utc)


def article_key(article: dict[str, Any]) -> str:
    return str(article.get("id") or article.get("story_key") or article.get("slug") or "").strip()


def canonical_url(article: dict[str, Any]) -> str:
    """The clean address: /articles/x.html answers 308 to /articles/x."""
    slug = str(article.get("slug") or "").strip().strip("/")
    return f"{SITE_BASE}{slug}"


def image_url(article: dict[str, Any]) -> str:
    raw = str(article.get("image_url") or article.get("img") or "").strip()
    if not raw:
        return ""
    if raw.startswith(("http://", "https://")):
        return raw
    return SITE + "/" + raw.lstrip("/")


def one_line(value: Any) -> str:
    return " ".join(html.unescape(str(value or "")).split())


def is_urgent(article: dict[str, Any]) -> bool:
    title = str(article.get("title") or "").lower()
    return bool(
        article.get("featured") is True
        or article.get("breaking") is True
        or article.get("breaking_news") is True
        or article.get("live") is True
        or article.get("live_story") is True
        or title.startswith("live:")
    )


def eligible(article: Any, max_age_hours: int, now: datetime | None = None) -> bool:
    if not isinstance(article, dict):
        return False
    if str(article.get("status") or "published").lower() != "published":
        return False
    if article.get("requires_approval") is True:
        return False
    if not str(article.get("title") or "").strip() or not str(article.get("slug") or "").strip():
        return False
    if not article_key(article):
        return False
    published = parse_dt(article.get("first_published_at") or article.get("published_at"))
    now = now or datetime.now(timezone.utc)
    # Missing publication timestamps must not cause archive stories to be reposted.
    if published == MISSING or published > now:
        return False
    if max_age_hours > 0 and published < now - timedelta(hours=max_age_hours):
        return False
    return True


# A Facebook post is a photo post: the picture IS the post. Measured 6 Nov
# 2026: of the last 15 posts, 4 carried the beige place card (a word such as
# "Middleton" on a blank background) and 5 a stock picture shared by many
# stories (rochdale-town-hall.jpg was on 26 of the last 200). Neither shows
# the story, so neither earns a click. A story is posted only with a photo of
# the story itself; anything else waits, and the run reports how many.
# Town photos (a varied Geograph photo of the story's town, used on no more
# than two stories) are part of the article and post too (editor, 7 Nov 2026).
STORY_PHOTO_STATUSES = {"editorial-photo", "source-photo-cached", "commons-photo-cached", "cards-library-photo",
                        "town-file-photo"}
SHARED_STOCK_LIMIT = 2


def image_usage(articles: list[Any]) -> dict[str, int]:
    """How many published stories use each image file."""
    usage: dict[str, int] = {}
    for row in articles:
        if not isinstance(row, dict):
            continue
        name = str(row.get("image_url") or row.get("img") or "").split("?")[0].rsplit("/", 1)[-1].lower()
        if name:
            usage[name] = usage.get(name, 0) + 1
    return usage


POLICE_STOCK_PHOTO = "assets/img/cards/police-card.jpg"
INCIDENT_CARD = "assets/img/cards/incident-card.jpg"


# Every generated card format the site produces, by file name and by status:
# the beige place card, placeholders, and story_image.compose_story_card's
# "<area>-area-category-card.jpg" (the same markers as
# generate_pages.is_generated_card). 7 Nov 2026 review: the area-category
# card was missing and would have counted as a photo.
_CARD_NAME_MARKERS = ("generated", "placeholder", "area-category-card")
_CARD_STATUS_MARKERS = ("generated", "placeholder", "area-category-card")


def _real_photo_name(article: dict[str, Any]) -> str:
    raw = str(article.get("image_url") or article.get("img") or "").split("?")[0]
    name = raw.rsplit("/", 1)[-1].lower()
    status = str(article.get("image_status") or "").lower()
    if not name or name.endswith(".svg") or any(m in name for m in _CARD_NAME_MARKERS):
        return ""
    if any(m in status for m in _CARD_STATUS_MARKERS):
        return ""
    return name


def is_crime_story(article: dict[str, Any]) -> bool:
    return (str(article.get("category") or "").lower() in {"crime", "courts"}
            or bool(article.get("police_matter")))


def has_story_photo(article: dict[str, Any], usage: dict[str, int]) -> bool:
    """A story posts when it carries a real photo of any kind, stock photos
    included, or is a crime/police story (editor, 7 Nov 2026: crime is one of
    the most-read sections and is never held back; a stock photo used on many
    stories, such as the police photo, still earns the click there). Only a
    non-crime story still on a beige card waits."""
    return bool(_real_photo_name(article)) or is_crime_story(article)


def post_photo(article: dict[str, Any]) -> str:
    """The photo for the post: the story's own, or for a crime/police story
    on a beige card, the standard police photo."""
    if _real_photo_name(article):
        return image_url(article)
    if is_crime_story(article):
        return SITE + "/" + POLICE_STOCK_PHOTO
    return ""


def roundup_eligible(article: Any, max_age_hours: int, now: datetime | None = None,
                     need_image: bool = True) -> bool:
    """Name kept for older callers: is this story allowed on Facebook at all?"""
    if not eligible(article, max_age_hours, now):
        return False
    if article.get("sponsored") or article.get("paid_submission"):
        return False
    if article.get("briefing_slot"):
        return False
    route = str(article.get("publication_route") or "").lower()
    if route in {"daily-briefing", "evergreen_fallback"}:
        return False
    if article.get("is_evergreen") or article.get("feature_category"):
        # Quiet-day filler features are never front-page news (24 Oct 2026),
        # and they are not what a Facebook follower comes for either.
        return False
    if str(article.get("source_kind") or "").lower() in {
        "paid_reader_submission", "advertisement", "utility", "weather",
    }:
        return False
    if need_image and not image_url(article) and not is_crime_story(article):
        return False
    return True


def score(article: dict[str, Any], now: datetime) -> float:
    category = str(article.get("category") or "news").lower()
    weight = CATEGORY_WEIGHT.get(category, 1.8)
    if str(article.get("image_status") or "") in REAL_PHOTO_STATUSES:
        weight += 0.6
    if article.get("manual_article"):
        weight += 0.5
    if is_urgent(article):
        weight += 2.0
    published = parse_dt(article.get("first_published_at") or article.get("published_at"))
    age_hours = max(0.0, (now - published).total_seconds() / 3600) if published != MISSING else 48
    # Half the pull every 12 hours: today's story beats yesterday's.
    return weight * (0.5 ** (age_hours / 12))


# Words that carry no news on their own. A sentence is judged by what is left.
_CAPTION_STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "of", "to", "in", "on", "at", "for",
    "by", "with", "from", "as", "is", "are", "was", "were", "be", "been", "has",
    "have", "had", "it", "its", "this", "that", "these", "those", "after",
    "following", "over", "about", "against", "into", "up", "out", "who",
    "which", "their", "they", "his", "her", "he", "she", "has", "not", "no",
    "said", "says", "say", "will", "would", "can", "could", "also", "than",
    "issued", "issue", "issues", "involving", "amid", "ahead", "local",
}
# A sentence that shares this much of its content with the headline restates
# it. Measured on the post Sarah flagged (15 Nov 2026): the excerpt "Police
# warn about the dangers of illegal e-bikes and e-scooters following a tragic
# incident involving a local teenager" shares 6 of its 9 content words with
# the social headline. A sentence that adds a name, a date or a cause sits
# well under half.
ECHO_THRESHOLD = 0.5
MAX_FACT_SENTENCES = 2
MAX_FACTS_CHARS = 420


def _stem(word: str) -> str:
    for suffix in ("ings", "ing", "ers", "er", "ies", "es", "ed", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def content_words(text: str) -> set[str]:
    tokens = re.findall(r"[a-z0-9][a-z0-9'\-]*", html.unescape(text).casefold())
    return {_stem(t.strip("'-")) for t in tokens if t.strip("'-") and t not in _CAPTION_STOPWORDS}


def echoes(sentence: str, reference: set[str]) -> bool:
    """True when the sentence mostly restates words the reader already has."""
    words = content_words(sentence)
    if not words:
        return True
    return len(words & reference) / len(words) >= ECHO_THRESHOLD


def body_sentences(article: dict[str, Any]) -> list[str]:
    """Sentences from the article body, paragraph by paragraph. Headings,
    labels and list fragments (blocks with no closing full stop) are left
    out, so a section title can never run into the next sentence."""
    body = article.get("body") or article.get("content_html") or article.get("content") or ""
    if isinstance(body, list):
        body = "\n\n".join(str(part) for part in body)
    body = re.sub(r"<(?:/p|br\s*/?|/h\d|/li|/div|/blockquote)\s*>", "\n\n", str(body), flags=re.I)
    body = re.sub(r"<[^>]+>", " ", body)
    sentences: list[str] = []
    for block in re.split(r"\n\s*\n", body):
        block = one_line(block)
        if not block or not re.search(r"[.!?][\"'”’)]*$", block):
            continue
        sentences.extend(split_sentences(block))
    return sentences


def additional_facts(article: dict[str, Any], headline: str, title: str) -> str:
    """Up to two sentences the headline does not already tell the reader.

    Draws from the excerpt first, then the article body, skipping any sentence
    that restates the headline (or the verified title) or a sentence already
    chosen. Returns '' when the copy has nothing new: a post with just the
    headline beats one that says the same thing twice."""
    seen = content_words(headline) | content_words(title)
    chosen: list[str] = []
    excerpt = one_line(article.get("excerpt") or article.get("summary"))
    for sentence in split_sentences(excerpt) + body_sentences(article):
        sentence = sentence.strip()
        if len(sentence) < 20 or echoes(sentence, seen):
            continue
        if len(" ".join(chosen + [sentence])) > MAX_FACTS_CHARS:
            if chosen:
                break
            continue
        chosen.append(sentence)
        seen |= content_words(sentence)
        if len(chosen) >= MAX_FACT_SENTENCES:
            break
    return " ".join(chosen)


def compose_caption(article: dict[str, Any]) -> str:
    """Social headline, any facts it does not already give, and where the
    full story is.

    The second block must add detail (a name, a cause, a date, what happens
    next) or be left out: it is never a reworded headline. No link in the post
    body (the link goes in the first comment), no emoji, no engagement bait.
    Crime and court posts carry no comment invitation: comments are closed on
    those stories on the site too."""
    # Editor's own wording for a one-off repost (editor, 18 Nov 2026): used
    # exactly as written, followed only by where the full story is.
    custom = str(article.get("facebook_caption") or "").strip()
    if custom and article.get("facebook_repost_id"):
        return custom + "\n\nFull story in the first comment."
    title = one_line(article.get("title"))
    headline = clean_social_headline(article.get("social_headline"), title) or title
    facts = additional_facts(article, headline, title)
    parts = [headline]
    if facts:
        parts.append(facts)
    category = str(article.get("category") or "").lower()
    closing = "Full story in the first comment."
    if category not in NO_COMMENT_INVITE and not article.get("police_matter"):
        closing += " Tell us what you think below."
    parts.append(closing)
    return "\n\n".join(parts)


def load_json(path: Path, fallback: Any) -> Any:
    if not path.exists():
        return fallback
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return fallback


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def recent_post_times(posted: dict[str, Any]) -> list[datetime]:
    """One timestamp per scheduled Facebook post, even when several articles
    share it. Immediate posts for stories that affect readers today are left
    out: they never push back the scheduled programme."""
    unique: dict[str, datetime] = {}
    for key, value in posted.items():
        if not isinstance(value, dict):
            continue
        if value.get("lane") == TODAY_LANE:
            continue
        parsed = parse_dt(value.get("posted_at"))
        if parsed == MISSING:
            continue
        identifier = str(value.get("facebook_post_id") or key)
        unique[identifier] = parsed
    return list(unique.values())


def posts_today(posted: dict[str, Any], now: datetime) -> int:
    day = now.astimezone(LONDON).date()
    return sum(1 for when in recent_post_times(posted) if when.astimezone(LONDON).date() == day)


def current_slot(now: datetime) -> str:
    """'2026-10-28:12' when the London hour is a posting slot, else ''."""
    local = now.astimezone(LONDON)
    return f"{local.date().isoformat()}:{local.hour:02d}" if local.hour in slot_hours() else ""


def slot_used(state: dict[str, Any], slot: str) -> bool:
    return bool(slot) and slot in (state.get("slots") or {})


TODAY_LANE = "today"
# Two headlines about one incident (measured: the two Kibriya Ahmed appeals of
# 29 Oct 2026 share 7 of their 9 content words) are one post, not two.
TODAY_SAME_INCIDENT = 0.6


def today_due(candidates: list[dict[str, Any]], posted: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
    """Unposted stories that affect readers today, oldest first."""
    max_age = int_env("FACEBOOK_TODAY_MAX_AGE_HOURS", 12, minimum=1)
    cutoff = now - timedelta(hours=max_age)
    recent_today = [
        content_words(str(v.get("title") or ""))
        for v in posted.values()
        if isinstance(v, dict) and v.get("lane") == TODAY_LANE and parse_dt(v.get("posted_at")) >= cutoff
    ]
    due: list[dict[str, Any]] = []
    rows = sorted(candidates, key=lambda r: (parse_dt(r.get("first_published_at") or r.get("published_at")),
                                             str(r.get("slug") or "")))
    for row in rows:
        # Breaking stories the editor sends go out at once (editor, 18 Nov
        # 2026: "every breaking story ... need to go out immediately").
        if not (today_kind(row) or row.get("breaking_news") is True):
            continue
        if parse_dt(row.get("first_published_at") or row.get("published_at")) < cutoff:
            continue
        words = content_words(str(row.get("title") or ""))
        if any(words and other and len(words & other) / min(len(words), len(other)) >= TODAY_SAME_INCIDENT
               for other in recent_today):
            continue
        recent_today.append(words)
        due.append(row)
    return due


def today_photo(article: dict[str, Any]) -> str:
    """A story that affects readers today never waits for a photo (editor,
    7 Nov 2026: never hold a story back over its photo). Its own photo, the
    police photo for a crime story, otherwise the paper's red Incident card."""
    return post_photo(article) or SITE + "/" + INCIDENT_CARD


def schedule_reason(state: dict[str, Any], posted: dict[str, Any], now: datetime,
                    urgent_waiting: bool) -> str:
    """Why this run must not post, or '' when it may."""
    min_interval = int_env("FACEBOOK_MIN_POST_INTERVAL_MINUTES", 60)
    max_day = int_env("FACEBOOK_MAX_POSTS_PER_DAY", 7)
    times = recent_post_times(posted)
    if min_interval > 0 and times:
        next_allowed = max(times) + timedelta(minutes=min_interval)
        if now < next_allowed:
            remaining = max(1, int((next_allowed - now).total_seconds() // 60) + 1)
            return f"Facebook cooldown active; next post allowed in about {remaining} minutes"
    if max_day and posts_today(posted, now) >= max_day:
        return f"Daily Facebook limit reached ({max_day} posts)"
    local_hour = now.astimezone(LONDON).hour
    slot = current_slot(now)
    if slot and not slot_used(state, slot):
        return ""
    if urgent_waiting and 7 <= local_hour <= 22:
        return ""
    if not slot:
        return "Outside the Facebook posting slots (" + ", ".join(f"{h:02d}:00" for h in slot_hours()) + " UK time)"
    return "This slot has already been used"


def as_published_reason(posted: dict[str, Any], now: datetime) -> str:
    """Why an as-published run must not post, or '' when it may."""
    first, last = posting_hours()
    local_hour = now.astimezone(LONDON).hour
    if not first <= local_hour <= last:
        return f"Outside Facebook posting hours ({first:02d}:00-{last:02d}:59 UK time)"
    min_interval = int_env("FACEBOOK_MIN_POST_INTERVAL_MINUTES", 20)
    times = recent_post_times(posted)
    if min_interval > 0 and times:
        next_allowed = max(times) + timedelta(minutes=min_interval)
        if now < next_allowed:
            remaining = max(1, int((next_allowed - now).total_seconds() // 60) + 1)
            return f"Facebook cooldown active; next post allowed in about {remaining} minutes"
    max_day = int_env("FACEBOOK_MAX_POSTS_PER_DAY", 30)
    if max_day and posts_today(posted, now) >= max_day:
        return f"Daily Facebook limit reached ({max_day} posts)"
    return ""


def as_published_order(candidates: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """Breaking/live stories from the last three hours first, then newest first,
    so a fresh story is never stuck behind a backlog of older ones."""
    def key(row: dict[str, Any]) -> tuple[int, datetime, str]:
        published = parse_dt(row.get("first_published_at") or row.get("published_at"))
        breaking = is_urgent(row) and published > now - timedelta(hours=3)
        return (1 if breaking else 0, published, str(row.get("slug") or ""))
    return sorted(candidates, key=key, reverse=True)


def _graph_error(exc: urllib.error.HTTPError, action: str) -> RuntimeError:
    raw = exc.read().decode("utf-8", errors="replace")
    try:
        detail = json.loads(raw).get("error", {})
        message = detail.get("message") or f"HTTP {exc.code}"
        diagnostics = [f"HTTP {exc.code}", f"code={detail.get('code', 'unknown')}"]
        if detail.get("error_subcode") is not None:
            diagnostics.append(f"subcode={detail['error_subcode']}")
        message += " (" + ", ".join(diagnostics) + ")"
    except (json.JSONDecodeError, AttributeError):
        message = f"HTTP {exc.code}"
    return RuntimeError(f"Facebook Graph API rejected {action}: {message}")


def _graph_request(path: str, fields: dict[str, str], token: str, version: str, action: str) -> dict[str, Any]:
    endpoint = f"https://graph.facebook.com/{version}/{path}"
    body = urllib.parse.urlencode({**fields, "access_token": token}).encode("utf-8")
    request = urllib.request.Request(endpoint, data=body, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise _graph_error(exc, action) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Facebook Graph API request failed ({action}): {exc.reason}") from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Facebook Graph API returned invalid JSON ({action})") from exc
    return payload if isinstance(payload, dict) else {}


def resolve_page_id(token: str, version: str) -> str:
    """Resolve the real Graph API Page ID from the token, not a Facebook URL ID."""
    query = urllib.parse.urlencode({"fields": "id,name", "access_token": token})
    endpoint = f"https://graph.facebook.com/{version}/me?{query}"
    try:
        with urllib.request.urlopen(endpoint, timeout=25) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise _graph_error(exc, "the Page token check") from exc
    except (urllib.error.URLError, ValueError) as exc:
        raise RuntimeError("Cannot verify Facebook Page identity") from exc
    page_name = str(payload.get("name") or "").strip()
    page_id = str(payload.get("id") or "").strip()
    if page_name.casefold() != "rochdale daily" or not page_id.isdigit():
        raise RuntimeError(
            "Token does not identify the Rochdale Daily Page. In Meta Graph API Explorer "
            "select the Rochdale Daily Page token, not a personal User token."
        )
    return page_id


def graph_photo_post(page_id: str, token: str, photo_url: str, caption: str, version: str) -> str:
    """A published photo post on the Page. Returns the feed post id."""
    payload = _graph_request(
        f"{urllib.parse.quote(page_id)}/photos",
        {"url": photo_url, "caption": caption, "published": "true"},
        token, version, "the photo post",
    )
    post_id = str(payload.get("post_id") or "").strip()
    if not post_id and payload.get("id"):
        post_id = f"{page_id}_{payload['id']}"
    if not post_id:
        raise RuntimeError("Facebook Graph API returned no post id for the photo post")
    return post_id


def graph_comment(post_id: str, token: str, message: str, version: str) -> str:
    payload = _graph_request(
        f"{urllib.parse.quote(post_id)}/comments", {"message": message},
        token, version, "the link comment",
    )
    comment_id = str(payload.get("id") or "").strip()
    if not comment_id:
        raise RuntimeError("Facebook Graph API returned no comment id")
    return comment_id


def graph_edit_caption(post_id: str, token: str, message: str, version: str) -> None:
    _graph_request(urllib.parse.quote(post_id), {"message": message}, token, version, "the caption edit")


def main() -> int:
    token = env("FACEBOOK_PAGE_ACCESS_TOKEN")
    graph_version = env("FACEBOOK_GRAPH_VERSION", "v26.0")
    state_path = Path(env("FACEBOOK_STATE_PATH", str(ROOT / "facebook/facebook_posted.json")))
    result_path = Path(env("FACEBOOK_RESULT_PATH", str(ROOT / "facebook/facebook_last_result.json")))
    dry_run = truthy("FACEBOOK_DRY_RUN")
    max_age_hours = int_env("FACEBOOK_MAX_ARTICLE_AGE_HOURS", 36)
    now = datetime.now(timezone.utc)

    def report(status: str, reason: str = "", **details: Any) -> int:
        result = {"status": status, "checked_at": now.isoformat().replace("+00:00", "Z"), **details}
        if reason:
            result["reason"] = reason
        write_json(result_path, result)
        print(f"Facebook article: {status}" + (f" ({reason})" if reason else ""))
        return 0

    if not ARTICLES_PATH.exists():
        print("articles.json not found", file=sys.stderr)
        return 2
    if not dry_run and not token:
        print("FACEBOOK_PAGE_ACCESS_TOKEN is required", file=sys.stderr)
        return 2
    articles = load_json(ARTICLES_PATH, None)
    if not isinstance(articles, list):
        print("articles.json must contain a JSON array", file=sys.stderr)
        return 2

    # A corrupt history must never look like an empty queue. Otherwise every
    # recently posted story becomes eligible for a second public post.
    state = load_json(state_path, None) if state_path.exists() else {"posted": {}}
    if (not isinstance(state, dict) or not isinstance(state.get("posted"), dict)
            or not isinstance(state.get("slots", {}), dict)):
        print("Cannot read Facebook posting history. Posting stopped.", file=sys.stderr)
        return 2
    posted = state["posted"]
    slots = state.setdefault("slots", {})

    posted_urls = {str(v.get("url") or "").replace(".html", "") for v in posted.values() if isinstance(v, dict)}
    def not_yet_posted(row: Any) -> bool:
        return article_key(row) not in posted and canonical_url(row) not in posted_urls

    unposted = [row for row in articles if roundup_eligible(row, max_age_hours, now) and not_yet_posted(row)]
    # A story that affects readers today does not need an image of its own.
    today_pool = [row for row in articles
                  if roundup_eligible(row, max_age_hours, now, need_image=False) and not_yet_posted(row)]

    page_id_cache: list[str] = []
    failure = ""

    def publish(article: dict[str, Any], photo: str, slot: str, lane: str,
                key: str = "") -> dict[str, Any]:
        """Post one story; on success record it in the state and return the record."""
        nonlocal failure
        caption = compose_caption(article)
        destination = canonical_url(article)
        link_comment = f"Read the full story: {destination}"
        link_route = "first-comment"
        if dry_run:
            post_id, comment_id = "dry-run", "dry-run"
        else:
            if not page_id_cache:
                page_id_cache.append(resolve_page_id(token, graph_version))
            post_id = graph_photo_post(page_id_cache[0], token, photo, caption, graph_version)
            try:
                comment_id = graph_comment(post_id, token, link_comment, graph_version)
            except (RuntimeError, OSError) as comment_error:
                # Once the photo is live we must persist its ID even if both
                # ways to add the link fail. The job reports the missing link
                # after the state has been committed, preventing a duplicate.
                comment_id = ""
                try:
                    graph_edit_caption(post_id, token, caption + "\n\n" + link_comment, graph_version)
                except (RuntimeError, OSError) as edit_error:
                    link_route = "missing"
                    failure = f"Facebook post {post_id} needs its link added manually: {destination}"
                    print(f"{failure} ({comment_error}, {edit_error})", file=sys.stderr)
                else:
                    link_route = "caption-after-comment-failed"
                    print(f"Link comment failed; link added to the caption instead: {comment_error}", file=sys.stderr)
        posted_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        record = {
            "facebook_post_id": post_id,
            "link_comment_id": comment_id,
            "link_route": link_route,
            "posted_at": posted_at,
            "title": str(article.get("title") or ""),
            "social_headline": caption.split("\n\n", 1)[0],
            "slug": str(article.get("slug") or ""),
            "url": destination,
            "image_url": photo,
            "image_status": str(article.get("image_status") or ""),
            "slot": slot,
            "lane": lane,
            "caption": caption,
        }
        if lane == TODAY_LANE:
            record["today_kind"] = today_kind(article) or "breaking"
        if not dry_run:
            stored = {k: v for k, v in record.items() if k != "caption"}
            posted[key or article_key(article)] = stored
            if lane == "slot":
                slots[slot] = {"facebook_post_id": post_id, "posted_at": posted_at, "article_key": article_key(article)}
            state["updated_at"] = posted_at
            state["schema_version"] = 2
            write_json(state_path, state)
        return record

    done: list[tuple[dict[str, Any], dict[str, Any]]] = []

    # 0. Editor-requested reposts: a story already on Facebook that the editor
    # wants posted again now, with her own wording (facebook_caption) under a
    # new facebook_repost_id. Posts once per id, at any hour, whatever its age.
    for article in articles:
        if failure:
            break
        if not isinstance(article, dict):
            continue
        repost_id = str(article.get("facebook_repost_id") or "").strip()
        if not repost_id or not str(article.get("facebook_caption") or "").strip():
            continue
        if not eligible(article, 0, now) or article.get("sponsored") or article.get("paid_submission"):
            continue
        repost_key = f"{article_key(article)}#repost:{repost_id}"
        if repost_key in posted:
            continue
        photo = post_photo(article) or today_photo(article)
        slot = now.astimezone(LONDON).strftime("%Y-%m-%d:%H:%M") + "-repost"
        try:
            done.append((article, publish(article, photo, slot, "editor-repost", key=repost_key)))
        except RuntimeError as exc:
            failure = f"{article.get('title')}: {exc}"
            print(str(exc), file=sys.stderr)
            break

    # 1. Stories that affect readers today: every one, now, at any hour.
    today_keys: set[str] = set()
    for article in today_due(today_pool, posted, now):
        if failure:
            break
        slot = now.astimezone(LONDON).strftime("%Y-%m-%d:%H") + "-today"
        try:
            done.append((article, publish(article, today_photo(article), slot, TODAY_LANE)))
            today_keys.add(article_key(article))
        except RuntimeError as exc:
            failure = f"{article.get('title')}: {exc}"
            print(str(exc), file=sys.stderr)
            break
    unposted = [row for row in unposted if article_key(row) not in today_keys]

    # 2. The scheduled programme.
    usage = image_usage(articles)
    candidates = [row for row in unposted if has_story_photo(row, usage)]
    waiting = [str(row.get("slug") or "") for row in unposted if not has_story_photo(row, usage)]
    reason = ""
    if failure:
        reason = "Stopped after a failed post"
    elif not candidates:
        reason = "No fresh unposted stories with a photo of the story"
    elif schedule_mode() == "as-published":
        candidates = as_published_order(candidates, now)
        reason = as_published_reason(posted, now)
        if not reason:
            article = candidates[0]
            slot = now.astimezone(LONDON).strftime("%Y-%m-%d:%H:%M") + "-live"
            try:
                done.append((article, publish(article, post_photo(article), slot, "as-published")))
                candidates.remove(article)
            except RuntimeError as exc:
                failure = f"{article.get('title')}: {exc}"
                print(str(exc), file=sys.stderr)
    else:
        candidates.sort(key=lambda row: (score(row, now), str(row.get("slug") or "")), reverse=True)
        urgent_waiting = any(
            is_urgent(row)
            and parse_dt(row.get("first_published_at") or row.get("published_at")) > now - timedelta(hours=3)
            for row in candidates
        )
        reason = schedule_reason(state, posted, now, urgent_waiting)
        if not reason:
            article = candidates[0]
            if urgent_waiting and not current_slot(now):
                article = next(row for row in candidates if is_urgent(row))
            slot = current_slot(now) or now.astimezone(LONDON).strftime("%Y-%m-%d:%H") + "-urgent"
            try:
                done.append((article, publish(article, post_photo(article), slot, "slot")))
                candidates.remove(article)
            except RuntimeError as exc:
                failure = f"{article.get('title')}: {exc}"
                print(str(exc), file=sys.stderr)

    if not done:
        if failure:
            write_json(result_path, {
                "status": "error", "reason": failure,
                "checked_at": now.isoformat().replace("+00:00", "Z"),
            })
            return 1
        return report("idle", reason, remaining_unposted=len(candidates), waiting_for_story_photo=waiting)

    # Something went out. Report "posted" even if a later post failed, so the
    # workflow saves the state and nothing is posted twice; the failure is
    # named in the reason and the next run retries that story.
    records = [record for _, record in done]
    last = records[-1]
    routes = {r["link_route"] for r in records}
    bad_route = ("missing" if "missing" in routes else
                 "caption-after-comment-failed" if "caption-after-comment-failed" in routes else "first-comment")
    report(
        "dry-run" if dry_run else "posted",
        failure,
        slot=last["slot"], facebook_post_id=last["facebook_post_id"], link_route=bad_route,
        posted_at=last["posted_at"], article_count=len(records),
        article_keys=[article_key(a) for a, _ in done], titles=[r["title"] for r in records],
        url=last["url"], image_url=last["image_url"], image_status=last["image_status"],
        today_posts=[{"title": r["title"], "kind": r.get("today_kind"), "image_url": r["image_url"]}
                     for r in records if r["lane"] == TODAY_LANE],
        remaining_unposted=len(candidates),
        waiting_for_story_photo=waiting,
        message_preview="\n\n---\n\n".join(r["caption"] for r in records) if dry_run else "",
    )
    # Exit 0 once a photo is live, even when its link failed, so
    # the workflow must still save state or the next run would post it again.
    # The workflow's last step fails the run on link_route afterwards.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
