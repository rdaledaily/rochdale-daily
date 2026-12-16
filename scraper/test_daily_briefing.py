#!/usr/bin/env python3
"""The Morning Briefing publishes when the scheduler is late, and lists news only.

Measured 9 October 2026: GitHub started all 34 scheduled briefing runs between
12:04 and 19:27 UTC. The gate wanted the London hour to be exactly 9, so none
of them published anything. The fast news lane now starts the briefing once it
is due, and the gate is a 9am-to-noon window.

Run:  PYTHONPATH=scraper python scraper/test_daily_briefing.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import daily_briefing as briefing  # noqa: E402
import send_newsletter  # noqa: E402

REPO = Path(__file__).resolve().parents[1]


def london(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 10, 9, hour, minute, tzinfo=briefing.LONDON)


def story(slug: str, when: datetime, **extra) -> dict:
    stamp = when.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    row = {"id": slug, "slug": slug, "title": slug.replace("-", " ").title(), "status": "published",
           "category": "news", "area": "rochdale", "excerpt": "Summary.", "first_published_at": stamp}
    row.update(extra)
    return row


class DueWindow(unittest.TestCase):
    def test_due_from_nine_until_noon_london_time(self) -> None:
        self.assertFalse(briefing.is_due("morning", london(8, 59)))
        self.assertTrue(briefing.is_due("morning", london(9, 0)))
        self.assertTrue(briefing.is_due("morning", london(11, 59)), "a late scheduler must still publish")
        self.assertFalse(briefing.is_due("morning", london(12, 0)), "an afternoon 'morning briefing' is not published")
        self.assertFalse(briefing.is_due("morning", london(16, 9)), "when GitHub actually ran it on 9 October")


class Contents(unittest.TestCase):
    def build(self, rows: list[dict]) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            feed = Path(tmp) / "articles.json"
            feed.write_text(json.dumps(rows), encoding="utf-8")
            with mock.patch.object(briefing, "ARTICLES", feed):
                return briefing.build("morning", london(9, 5))

    def test_sponsored_articles_are_not_listed_as_stories(self) -> None:
        last_night = london(9, 5) - timedelta(hours=11)
        article = self.build([
            story("council-approves-plan", last_night),
            story("sponsored-example-plumber", last_night, sponsored=True, title="Sponsored: Example Plumber"),
        ])
        self.assertIn("council-approves-plan", article["content_html"])
        self.assertNotIn("sponsored-example-plumber", article["content_html"])
        self.assertTrue(article["excerpt"].startswith("1 new story"), article["excerpt"])

    def test_quiet_night_does_not_fall_back_to_adverts(self) -> None:
        old = london(9, 5) - timedelta(days=3)
        article = self.build([story("sponsored-example-plumber", old, sponsored=True), story("older-news", old)])
        self.assertIn("quiet night", article["content_html"])
        self.assertIn("older-news", article["content_html"])
        self.assertNotIn("sponsored-example-plumber", article["content_html"])


class FastLaneIsTheClock(unittest.TestCase):
    def test_fast_lane_starts_the_briefing_and_deep_lane_restarts_the_fast_lane(self) -> None:
        workflow = (REPO / ".github" / "workflows" / "scrape-fast.yml").read_text(encoding="utf-8")
        fast, deep = workflow.split("\n  deep-browser:", 1)
        self.assertIn("daily_briefing.py --slot morning --check-due", fast)
        self.assertIn("bash scraper/gh_dispatch.sh daily-briefing.yml --ref main", fast)
        self.assertIn("bash scraper/gh_dispatch.sh scrape-fast.yml --ref main -f chain=1", deep,
                      "17 of 21 idle gaps began when a deep run ended and nothing restarted the chain")

    def test_check_due_reports_without_writing_a_file(self) -> None:
        before = set(REPO.glob("pending_manual_briefing_*.json"))
        with mock.patch.object(sys, "argv", ["daily_briefing.py", "--slot", "morning", "--check-due"]):
            try:
                briefing.main()
            except SystemExit as stop:
                self.assertEqual(stop.code, 3)
        self.assertEqual(set(REPO.glob("pending_manual_briefing_*.json")), before)


# --- Since the previous briefing (16 Dec 2026) ---------------------------------
# Replaying 2-16 Dec: first_published_at is the source's time, so 59 stories
# (10 crime) that reached the site late were in no briefing at all.

NOW = datetime(2026, 12, 16, 9, 20, tzinfo=briefing.LONDON)
PREVIOUS = datetime(2026, 12, 15, 9, 18, tzinfo=briefing.LONDON)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def sl_story(slug: str, first_published: datetime, **extra) -> dict:
    row = {"id": slug, "slug": slug, "title": slug.replace("-", " ").title(), "status": "published",
           "category": "news", "area": "rochdale", "excerpt": "Summary.",
           "first_published_at": iso(first_published), "content_html": "<p>Short text.</p>"}
    row.update(extra)
    return row


def words(n: int) -> str:
    return "<p>" + " ".join(["word"] * n) + "</p>"


def build(now_rows: list[dict], previous_rows: list[dict] | None) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        feed = Path(tmp) / "articles.json"
        feed.write_text(json.dumps(now_rows), encoding="utf-8")
        with mock.patch.object(briefing, "ARTICLES", feed):
            previous = (PREVIOUS.astimezone(timezone.utc), previous_rows) if previous_rows is not None else None
            return briefing.build("morning", NOW, previous=previous)


class SinceLastBriefing(unittest.TestCase):
    def test_late_arriving_story_with_old_source_time_is_listed(self) -> None:
        # Source time is before the previous briefing; it reached the site after it.
        late = sl_story("six-rochdale-men-convicted", datetime(2026, 12, 15, 7, 4, tzinfo=briefing.LONDON),
                     category="crime")
        article = build([late], previous_rows=[])
        self.assertIn("six-rochdale-men-convicted", article["content_html"])
        self.assertTrue(article["excerpt"].startswith("1 new story"), article["excerpt"])
        self.assertIn("since yesterday's briefing", article["excerpt"])

    def test_story_already_live_at_previous_briefing_is_not_repeated(self) -> None:
        old = sl_story("bins-collection-change", datetime(2026, 12, 15, 8, 0, tzinfo=briefing.LONDON))
        article = build([old], previous_rows=[dict(old)])
        self.assertNotIn('href="/articles/bins-collection-change.html"><strong>', article["content_html"].split("Still worth reading")[0])
        self.assertIn("quiet night", article["content_html"])

    def test_shared_source_url_does_not_make_a_new_story_old(self) -> None:
        listing = "https://www.gmp.police.uk/news/greater-manchester/news/"
        old = sl_story("police-helicopter-chase", PREVIOUS - timedelta(days=1), source_url=listing, category="crime")
        new = sl_story("police-car-damaged-in-crash", NOW - timedelta(hours=3), source_url=listing, category="crime")
        article = build([new, old], previous_rows=[dict(old)])
        self.assertIn("police-car-damaged-in-crash", article["content_html"])

    def test_crime_story_with_a_real_development_comes_back_marked_updated(self) -> None:
        then = sl_story("five-men-found-guilty", PREVIOUS - timedelta(days=1), category="crime",
                     content_html=words(300), last_updated_at=iso(PREVIOUS - timedelta(days=1)))
        now = dict(then, content_html=words(531), last_updated_at=iso(NOW - timedelta(hours=5)))
        article = build([now], previous_rows=[then])
        self.assertIn('data-brief="update"><strong>Updated: Five Men Found Guilty', article["content_html"])
        self.assertTrue(article["excerpt"].startswith("1 updated crime and court story"), article["excerpt"])

    def test_a_correction_is_not_an_update(self) -> None:
        then = sl_story("heywood-man-charged", PREVIOUS - timedelta(days=1), category="crime",
                     content_html=words(120), last_updated_at=iso(PREVIOUS - timedelta(days=1)))
        now = dict(then, content_html=words(122), last_updated_at=iso(NOW - timedelta(hours=2)),
                   corrections=[{"date": "2026-12-16", "note": "Age corrected."}])
        article = build([now], previous_rows=[then])
        self.assertNotIn('data-brief="update"', article["content_html"])

    def test_non_crime_story_growing_is_not_relisted(self) -> None:
        then = sl_story("touchstones-reopening", PREVIOUS - timedelta(days=1), category="community",
                     content_html=words(100), last_updated_at=iso(PREVIOUS - timedelta(days=1)))
        now = dict(then, content_html=words(400), last_updated_at=iso(NOW - timedelta(hours=2)))
        article = build([now], previous_rows=[then])
        self.assertNotIn('data-brief="update"', article["content_html"])

    def test_previous_briefing_is_found_in_the_feed(self) -> None:
        rows = [sl_story("morning-briefing-15-december-2026", PREVIOUS, id="briefing-morning-briefing-15-december-2026",
                      briefing_slot="morning"),
                sl_story("morning-briefing-16-december-2026", NOW, briefing_slot="morning")]
        found = briefing.previous_briefing_time(rows, NOW)
        self.assertEqual(found, PREVIOUS)

    def test_newsletter_marks_updates(self) -> None:
        body = ('<p>Lead.</p><ul><li><a href="/articles/five-men-found-guilty.html" data-brief="update">'
                '<strong>Updated: Five men found guilty</strong></a></li>'
                '<li><a href="/articles/new-story.html"><strong>New story</strong></a></li></ul>')
        parts = send_newsletter.briefing_parts({"content_html": body}, [
            {"slug": "five-men-found-guilty", "title": "Five men found guilty"},
            {"slug": "new-story", "title": "New story"},
        ])
        self.assertEqual([s["title"] for s in parts["stories"]], ["Updated: Five men found guilty", "New story"])


class SameEvent(unittest.TestCase):
    def test_conviction_reports_of_one_verdict_are_one_event(self) -> None:
        a = briefing.event_words({"title": "Five men convicted of grooming offences in Rochdale"})
        b = briefing.event_words({"title": "Rochdale grooming gang faces lengthy prison sentences after convictions"})
        self.assertTrue(briefing.same_event(a, b))

    def test_stemmed_generic_words_do_not_join_events(self) -> None:
        a = briefing.event_words({"title": "Heywood schools lockdown lifted"})
        b = briefing.event_words({"title": "Middleton schools win football trophy"})
        self.assertFalse(briefing.same_event(a, b))


if __name__ == "__main__":
    unittest.main()
