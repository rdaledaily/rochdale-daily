"""Rochdale Daily — the 9am Morning Briefing.

Appointment publishing. The point is not the prose, it is that the borough can
set its watch by it: the same thing, in the same place, at the same time, every
single day. That is how a local paper becomes a habit rather than something you
land on from a search result.

Two deliberate design decisions:

1. NO MODEL CALL. The briefing is assembled from stories Rochdale Daily has
   already published, so there is nothing to rewrite and nothing to fact-check
   -- the paper is quoting itself. It also means the briefing can never be late
   or missing because a free-tier rate limit was in the way, which for an
   appointment product matters more than any turn of phrase.

2. IT TELLS THE TRUTH ON A QUIET DAY. If nothing has been published overnight
   it says so plainly and points at what is still live, rather than padding to
   look busy.

Output is a pending_manual_*.json, which the existing publish-pending-manual
workflow merges exactly like any other editor-written article.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:                                        # Python 3.9+
    from zoneinfo import ZoneInfo
    LONDON = ZoneInfo("Europe/London")
except Exception:                           # pragma: no cover
    LONDON = timezone.utc

ROOT = Path(__file__).resolve().parent.parent
ARTICLES = ROOT / "articles.json"
MANUAL = ROOT / "manual_articles.json"
FRONTPAGE = ROOT / "articles" / "frontpage.json"
WEATHER = ROOT / "weather.json"

SLOTS = {
    # slot: (local hour it is due from, title, window start hour)
    # Since 9am yesterday, i.e. since the previous briefing. The window used to
    # start at 6pm because a 6pm Evening Wrap-Up covered the day. That slot no
    # longer exists, so a 6pm start meant every story published between 9am and
    # 6pm appeared in NO briefing at all. Measured 9 Nov 2026: all seven
    # Remembrance Sunday stories (published 10:38-15:02 on 8 Nov) fell in that
    # gap, while two overnight roadworks notices made Monday's list.
    "morning": (9, "Morning Briefing", 9),
}

# Traffic notices never take a place in the briefing (editor's rule, 9 Nov
# 2026): the shared test lives in feature_policy.is_traffic_notice, which also
# holds them below the top nine on the homepage.
from feature_policy import is_public_warning, is_reserve_feature, is_traffic_notice  # noqa: E402
from excerpt_clip import repair  # noqa: E402
from locality_rules import normalise_text, overseas_namesake  # noqa: E402

# Significance, not the clock, decides the order. A topic covered by several
# stories in the window (Remembrance Sunday: seven) is the day's big story and
# leads; a single small item cannot jump it by being published later.
CATEGORY_WEIGHT = {
    "crime": 70,
    "news": 65,
    "politics": 62,
    "health": 60,
    "education": 58,
    "community": 55,
    "environment": 52,
    "business": 50,
    "sport": 50,
    "transport": 45,
    "events": 45,
}
TOPIC_BONUS_PER_STORY = 15
TOPIC_BONUS_CAP = 60
FULL_LENGTH_BONUS = 10

# Editor's rule, 30 Nov 2026: crime, traffic incidents, incidents and community
# stories always carry the maximum score a story can reach. Measured that
# morning: fourteen stories shared the word "Christmas", each took the full
# topic bonus and scored 105-122, while a lone crime story could reach only 80
# and would have come 18th of 38, outside the 12 the briefing lists.
PRIORITY_CATEGORIES = {"crime", "traffic", "community"}
MAX_SCORE = max(CATEGORY_WEIGHT.values()) + TOPIC_BONUS_CAP + FULL_LENGTH_BONUS

# No single topic may fill the briefing. Same morning: thirteen of the twelve
# places would have gone to Christmas stories.
MAX_PER_TOPIC = 4
# Headlines sharing this many distinctive words are the same event.
SAME_EVENT_WORDS = 2
# Words too common in local headlines to say two stories share a topic.
GENERIC_WORDS = {
    "rochdale", "rochdales", "heywood", "middleton", "littleborough", "milnrow",
    "newhey", "wardle", "castleton", "norden", "bamford", "whitworth", "borough",
    "council", "street", "road", "people", "after", "about", "their", "there",
    "which", "where", "plans", "school", "local", "years", "first", "being",
    "could", "would", "should", "november", "december", "october", "january",
    "february", "march", "april", "june", "july", "august", "september",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "today", "since", "across", "against", "under", "other", "these", "those",
    # "Emergency services", "Birch Services": too many unrelated uses.
    "service", "services", "emergency",
}
MAX_ITEMS = 12

# The briefing is due from 9am and is still worth publishing until noon. After
# that a "morning" briefing would be wrong on its face, so it is skipped and the
# miss is reported rather than published late.
#
# Measured 9 October 2026: GitHub started all 34 of this workflow's scheduled
# runs between 12:04 and 19:27 UTC, never at the 08:00/09:00 UTC asked for. The
# old gate required the local hour to be exactly 9, so every run exited with
# "nothing to do" and no Morning Briefing was ever published. The fast news lane
# now starts this workflow itself once the briefing is due (see scrape-fast.yml),
# because that lane really does run all morning.
LATEST_LOCAL_HOUR = 12

CARD_CANDIDATES = [
    "assets/img/cards/briefing-card.jpg",
    "assets/img/cards/rochdale.jpg",
    "assets/img/cards/news.jpg",
]


def load(path, default):
    try:
        with path.open(encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return default


def as_list(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return data.get("articles") or data.get("items") or []
    return []


def parse_iso(value):
    text = str(value or "").strip()
    if not text:
        return None
    text = text.replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def esc(value):
    return (
        str(value or "")
        .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def slugify(value):
    text = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")
    return re.sub(r"-{2,}", "-", text)[:80]


def _topic_words(story) -> set:
    words = re.findall(r"[a-z]+", str(story.get("title") or "").lower().replace("'", ""))
    return {w for w in words if len(w) >= 5 and w not in GENERIC_WORDS}


def rank_stories(stories):
    """Order the window's stories by significance.

    score = category weight + 15 for every other story in the window sharing a
    distinctive headline word (capped at 60) + 10 for a full-length article.
    Ties go to the newer story.
    """
    word_sets = [_topic_words(s) for s in stories]
    counts = {}
    for words in word_sets:
        for word in words:
            counts[word] = counts.get(word, 0) + 1

    def score(index):
        story = stories[index]
        category = str(story.get("category") or "").strip().lower()
        # Filler features (folklore, explainers) are never lead material
        # (editor's rule, 24 Oct 2026), so they keep their ordinary score.
        is_feature = (str(story.get("content_kind") or "").lower() == "feature"
                      or is_reserve_feature(story))
        if not is_feature and (category in PRIORITY_CATEGORIES or is_incident(story)):
            return MAX_SCORE
        value = CATEGORY_WEIGHT.get(category, 50)
        shared = max((counts[w] for w in word_sets[index]), default=1) - 1
        value += min(TOPIC_BONUS_CAP, TOPIC_BONUS_PER_STORY * shared)
        body = str(story.get("body") or story.get("content") or "")
        if len(body.split()) >= 200:
            value += FULL_LENGTH_BONUS
        return value

    # Equal scores: crime first (it leads the paper, editor's rule 9 Nov 2026),
    # then the newer story.
    order = sorted(
        range(len(stories)),
        key=lambda i: (
            score(i),
            str(stories[i].get("category") or "").strip().lower() == "crime",
            parse_iso(stories[i].get("first_published_at") or stories[i].get("published_at"))
            or datetime.min.replace(tzinfo=timezone.utc),
        ),
        reverse=True,
    )
    return [stories[i] for i in order]


def is_incident(story) -> bool:
    """A live incident or public warning: collisions closing roads, power
    cuts, fires, school lockdowns, the red Incident card."""
    if is_public_warning(story):
        return True
    try:
        import incident_rule
        return bool(incident_rule.wants_incident_card(story))
    except Exception:  # noqa: BLE001 - the ranking must never fail on this
        return False


def topic_of(story, counts) -> str:
    """The story's most widely shared distinctive headline word, if shared."""
    words = _topic_words(story)
    if not words:
        return ""
    word = max(sorted(words), key=lambda w: counts.get(w, 0))
    return word if counts.get(word, 0) > 1 else ""


def event_words(story) -> set:
    """Headline words for the same-event test. What's On listings are exempt:
    different events share words ("Christmas concert", "Christmas markets"),
    measured 12 Dec 2026 at 19 false pairs among 42 listings, against none
    among three weeks of briefing news stories."""
    if str(story.get("category") or "").strip().lower() == "events":
        return set()
    return _topic_words(story)


def same_event(a_words: set, b_words: set) -> bool:
    """Two headlines sharing two or more distinctive words report one event.

    12 Dec 2026: the X post, GMP release and MEN report of one verdict took
    three of twelve places ("convicted", "grooming" in every headline)."""
    return len(_stems(a_words) & _stems(b_words)) >= SAME_EVENT_WORDS


def _stems(words: set) -> set:
    """'carried', 'carrying' -> 'carry'; 'schools' -> 'school'. A retitled
    page ("Man says he carried toy lightsaber...") and another outlet's copy
    ("...carrying toy lightsaber home") must still count as one event."""
    out = set()
    for word in words:
        for suffix, swap in (("ying", "y"), ("ied", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
            if word.endswith(suffix) and len(word) - len(suffix) >= 4:
                word = word[: len(word) - len(suffix)] + swap
                break
        out.add(word)
    return out


def pick_for_briefing(ranked, limit=None):
    """The top stories in ranked order: one story per event, and at most
    MAX_PER_TOPIC per shared topic."""
    limit = MAX_ITEMS if limit is None else limit
    counts = {}
    for story in ranked:
        for word in _topic_words(story):
            counts[word] = counts.get(word, 0) + 1
    taken, held, per_topic, taken_words = [], [], {}, []
    for story in ranked:
        words = event_words(story)
        # Another outlet's copy of a story already picked never takes a
        # place, not even on a quiet day.
        if any(same_event(words, other) for other in taken_words):
            continue
        topic = topic_of(story, counts)
        if topic and per_topic.get(topic, 0) >= MAX_PER_TOPIC:
            held.append(story)
            continue
        if topic:
            per_topic[topic] = per_topic.get(topic, 0) + 1
        taken.append(story)
        taken_words.append(words)
        if len(taken) >= limit:
            return taken
    # A quiet day with little else: the held stories fill the remaining places
    # rather than leave the briefing short.
    for story in held:
        if len(taken) >= limit:
            break
        words = event_words(story)
        if any(same_event(words, other) for other in taken_words):
            continue
        taken.append(story)
        taken_words.append(words)
    rank = {id(story): index for index, story in enumerate(ranked)}
    return sorted(taken, key=lambda story: rank[id(story)])


def window_start(slot: str, now_local: datetime) -> datetime:
    """The start of the period this briefing covers."""
    start_hour = SLOTS[slot][2]
    return (now_local - timedelta(days=1)).replace(
        hour=start_hour, minute=0, second=0, microsecond=0
    )


def area_label(value):
    text = str(value or "").replace("-", " ").strip()
    return text.title() if text else ""


def pick_card():
    for candidate in CARD_CANDIDATES:
        if (ROOT / candidate).exists():
            return candidate
    found = sorted((ROOT / "assets" / "img" / "cards").glob("*.jpg"))
    return f"assets/img/cards/{found[0].name}" if found else ""


def weather_line(now_local):
    data = load(WEATHER, {})
    today = now_local.strftime("%Y-%m-%d")
    for day in data.get("days") or []:
        if str(day.get("date")) == today:
            temp = str(day.get("temperature_c") or "").strip()
            cond = str(day.get("condition") or "").strip()
            if not (temp or cond):
                return ""
            bits = " ".join(part for part in (cond, f"{temp}°C" if temp else "") if part)
            return f"<p><strong>Weather:</strong> {esc(bits)} in Rochdale today.</p>"
    return ""


def outside_borough(story):
    """Catch overseas namesakes already present in an older or imported feed."""
    text = " ".join(str(story.get(key) or "") for key in (
        "title", "excerpt", "summary", "event_location", "source_title", "source_summary",
        "source_body_excerpt", "content_html", "body",
    ))
    return bool(overseas_namesake(normalise_text(text)))


def events_section(now_local, slot):
    """What is on today."""
    data = load(FRONTPAGE, {})
    target = now_local.date()
    hits = []
    for event in data.get("events") or []:
        start = parse_iso(event.get("event_start_at"))
        if not start:
            continue
        if start.astimezone(LONDON).date() != target:
            continue
        if not outside_borough(event):
            hits.append(event)
    if not hits:
        return ""
    items = "".join(
        '<li><a href="/articles/{slug}.html">{title}</a>{place}</li>'.format(
            slug=esc(event.get("slug")),
            title=esc(event.get("title")),
            place=(" &mdash; " + esc(event.get("event_location"))) if event.get("event_location") else "",
        )
        for event in hits[:5]
    )
    return f"<h2>On today</h2><ul>{items}</ul>"


def whole_sentences(text: str, limit: int = 200) -> str:
    """As many complete sentences as fit in `limit` characters, ending with a
    full stop. Cutting at a word left summaries hanging mid-sentence ("...after
    National Offer Day on 1..."). A first sentence longer than the limit is
    cut at a word and marked with an ellipsis."""
    # An excerpt cut at a fixed length by older code ends in a fragment
    # ("...over helmets. Hors"); drop it before adding a full stop to it.
    text = repair(text or "")
    text = re.sub(r"\s+", " ", text).strip().rstrip("…").rstrip(".").strip()
    if not text:
        return ""
    text += "."
    if len(text) <= limit:
        return text
    sentences = re.findall(r".+?[.!?](?=\s+[A-Z0-9“\"']|$)", text)
    kept = ""
    for sentence in sentences:
        if len(kept) + len(sentence) + 1 > limit:
            break
        kept = f"{kept} {sentence}".strip()
    if kept:
        return kept
    return text[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def story_items(stories):
    rows = []
    for story in stories:
        area = area_label(story.get("area"))
        summary = whole_sentences(str(story.get("excerpt") or story.get("summary") or ""))
        rows.append(
            '<li><a href="/articles/{slug}.html"><strong>{title}</strong></a>'
            '{area}{summary}</li>'.format(
                slug=esc(story.get("slug")),
                title=esc(story.get("title")),
                area=f' <span class="brief-area">{esc(area)}</span>' if area else "",
                summary=f"<br>{esc(summary)}" if summary else "",
            )
        )
    return "".join(rows)


def briefing_excerpt(lead: str, headlines: list[str], limit: int = 155) -> str:
    """The lead plus as many of the day's headlines as fit in a search snippet.

    "11 new stories in the Rochdale borough since yesterday morning." is 63
    characters: Ahrefs (30 Nov 2026) flagged every briefing "Meta description
    too short". Whole headlines only, never cut mid-way.
    """
    text = lead.strip()
    named: list[str] = []
    for headline in headlines:
        if not headline:
            continue
        candidate = f"{text} Including: {'; '.join(named + [headline])}."
        if len(candidate) > limit:
            continue  # a long headline is skipped, a shorter one may fit
        named.append(headline)
    return f"{text} Including: {'; '.join(named)}." if named else text


def plain_text(body_html: str) -> str:
    """The briefing as readable text: one paragraph per block, each list item a
    sentence ("Headline (Area). Summary."), separated by blank lines.

    Used wherever the HTML is not (search snippets, feeds, the plain-text
    fallback). Stripping the tags alone ran every headline into the next.
    """
    import html as _html

    text = body_html
    text = re.sub(r'\s*<span class="brief-area">(.*?)</span>', r" (\1)", text)
    text = re.sub(r"</strong></a>\s*\(", "</strong></a> (", text)
    text = re.sub(r"<br>", ". ", text)
    text = re.sub(r"</?(?:p|h2|ul|li)(?:\s[^>]*)?>", "\n\n", text)
    text = _html.unescape(re.sub(r"<[^>]+>", "", text))
    blocks = []
    for block in re.split(r"\n\s*\n", text):
        block = re.sub(r"\s+", " ", block).strip()
        block = re.sub(r"\.\s*\.", ".", block)
        if not block:
            continue
        if block[-1] not in ".!?:…":
            block += "." if block not in ("The stories", "Still worth reading", "On today") else ":"
        blocks.append(block)
    return "\n\n".join(blocks)


def build(slot: str, now_local: datetime):
    _, title_word, _ = SLOTS[slot]
    start = window_start(slot, now_local)

    published = [
        story for story in as_list(load(ARTICLES, []))
        if str(story.get("status") or "published") == "published"
        and not str(story.get("id") or "").startswith("briefing-")
        # A paid-for advertisement feature is not one of the day's stories.
        and story.get("sponsored") is not True
        # Traffic and roadworks notices never take a place in the briefing.
        and not is_traffic_notice(story)
        and not outside_borough(story)
    ]
    fresh = []
    for story in published:
        moment = parse_iso(story.get("first_published_at") or story.get("published_at"))
        if moment and start <= moment.astimezone(LONDON) <= now_local:
            fresh.append(story)
    fresh = rank_stories(fresh)

    date_text = now_local.strftime("%A %-d %B %Y") if hasattr(now_local, "strftime") else ""
    title = f"{title_word}: {date_text}"
    since = "since yesterday morning"

    if fresh:
        count = len(fresh)
        lead = (
            f"{count} new {'story' if count == 1 else 'stories'} in the Rochdale borough {since}."
        )
        picked = pick_for_briefing(fresh)
        body = f"<p>{esc(lead)}</p><h2>The stories</h2><ul>{story_items(picked)}</ul>"
        headlines = [str(story.get("title") or "").strip() for story in picked]
    else:
        lead = f"A quiet night in the borough &mdash; nothing new published {since}."
        live = published[:5]
        headlines = [str(story.get("title") or "").strip() for story in live]
        body = f"<p>{lead}</p>"
        if live:
            body += "<h2>Still worth reading</h2><ul>" + story_items(live) + "</ul>"

    body += weather_line(now_local)
    body += events_section(now_local, slot)
    body += (
        '<p class="brief-foot">The '
        + esc(title_word)
        + ' is published every day at 9am. Got a story? '
        + '<a href="/contact.html">Tell the newsdesk</a>.</p>'
    )

    slug = slugify(f"{title_word}-{now_local.strftime('%-d-%B-%Y')}")
    stamp = now_local.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    excerpt = briefing_excerpt(lead.replace("&mdash;", "—"), headlines)

    return {
        "id": f"briefing-{slug}",
        "slug": slug,
        "title": title,
        "excerpt": excerpt,
        "summary": excerpt,
        "content_html": body,
        "body": plain_text(body),
        "category": "news",
        "area": "rochdale",
        "types": ["news"],
        "image_url": pick_card(),
        "img": pick_card(),
        "image_credit": "Rochdale Daily",
        "image_status": "editorial-photo",
        "published_at": stamp,
        "first_published_at": stamp,
        "last_updated_at": stamp,
        "scraped_at": stamp,
        "source_name": "Rochdale Daily",
        "source_names": ["Rochdale Daily"],
        "byline": "Rochdale Daily",
        "status": "published",
        "manual_article": True,
        "editorial_lock": True,
        "rewrite_quality_checked": True,
        "briefing_slot": slot,
        "publication_route": "daily-briefing",
        "right_to_reply": (
            "Anyone named in a linked story can reply by emailing "
            "news@rochdaledaily.co.uk and we will publish or append their response."
        ),
    }


def already_published(slug: str) -> bool:
    for path in (ARTICLES, MANUAL):
        for story in as_list(load(path, [])):
            if story.get("slug") == slug:
                return True
    return bool(list(ROOT.glob(f"pending_manual_briefing_{slug}.json")))


def is_due(slot: str, now_local: datetime) -> bool:
    """True from the slot's hour until LATEST_LOCAL_HOUR, London time."""
    return SLOTS[slot][0] <= now_local.hour < LATEST_LOCAL_HOUR


def todays_slug(slot: str, now_local: datetime) -> str:
    return slugify(f"{SLOTS[slot][1]}-{now_local.strftime('%-d-%B-%Y')}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--slot", choices=sorted(SLOTS) + ["auto"], required=True,
        help="morning or auto; both produce the Morning Briefing.",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="Build even if it is not the scheduled local hour (for testing or a manual run).",
    )
    parser.add_argument(
        "--check-due", action="store_true",
        help="Write nothing. Exit 0 if today's briefing is due and not yet published, 3 otherwise.",
    )
    args = parser.parse_args()

    now_local = datetime.now(timezone.utc).astimezone(LONDON)
    if args.check_due:
        slot = "morning" if args.slot == "auto" else args.slot
        if not is_due(slot, now_local):
            print(f"Briefing not due (London {now_local:%H:%M}; due {SLOTS[slot][0]:02d}:00 to {LATEST_LOCAL_HOUR:02d}:00).")
            raise SystemExit(3)
        if already_published(todays_slug(slot, now_local)):
            print("Today's briefing is already published or queued.")
            raise SystemExit(3)
        print(f"Today's briefing is due and not yet published (London {now_local:%H:%M}).")
        return
    if args.slot == "auto":
        args.slot = "morning"
        args.force = True
        print(f"auto: building the morning briefing for {now_local:%A %d %B}")
    # GitHub cron only speaks UTC and starts late, so the gate is a window in
    # LOCAL time, not one exact hour: 9am to noon through BST and GMT alike.
    if not args.force and not is_due(args.slot, now_local):
        print(
            f"Not the {args.slot} slot in Europe/London "
            f"(local {now_local:%H:%M}, due {SLOTS[args.slot][0]:02d}:00 to {LATEST_LOCAL_HOUR:02d}:00); nothing to do."
        )
        return

    article = build(args.slot, now_local)
    if already_published(article["slug"]):
        print(f"{article['title']} already exists; not duplicating.")
        return

    out = ROOT / f"pending_manual_briefing_{article['slug']}.json"
    with out.open("w", encoding="utf-8") as handle:
        json.dump([article], handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(f"Wrote {out.name}: {article['title']}")


if __name__ == "__main__":
    main()
