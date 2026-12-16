#!/usr/bin/env python3
"""The Morning Briefing lists what went live since the previous briefing.

Measured 16 Dec 2026, replaying 2-16 Dec: first_published_at is the source's
time, so stories that reached the site late fell between two briefings. 59
stories, 10 of them crime, were in no briefing at all ("Six Rochdale men
convicted", source time 07:04 on 15 Dec, live on the site at 04:23 on 16 Dec).

Run:  PYTHONPATH=scraper python scraper/test_briefing_since_last.py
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

NOW = datetime(2026, 12, 16, 9, 20, tzinfo=briefing.LONDON)
PREVIOUS = datetime(2026, 12, 15, 9, 18, tzinfo=briefing.LONDON)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def story(slug: str, first_published: datetime, **extra) -> dict:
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
        late = story("six-rochdale-men-convicted", datetime(2026, 12, 15, 7, 4, tzinfo=briefing.LONDON),
                     category="crime")
        article = build([late], previous_rows=[])
        self.assertIn("six-rochdale-men-convicted", article["content_html"])
        self.assertTrue(article["excerpt"].startswith("1 new story"), article["excerpt"])
        self.assertIn("since yesterday's briefing", article["excerpt"])

    def test_story_already_live_at_previous_briefing_is_not_repeated(self) -> None:
        old = story("bins-collection-change", datetime(2026, 12, 15, 8, 0, tzinfo=briefing.LONDON))
        article = build([old], previous_rows=[dict(old)])
        self.assertNotIn('href="/articles/bins-collection-change.html"><strong>', article["content_html"].split("Still worth reading")[0])
        self.assertIn("quiet night", article["content_html"])

    def test_shared_source_url_does_not_make_a_new_story_old(self) -> None:
        listing = "https://www.gmp.police.uk/news/greater-manchester/news/"
        old = story("police-helicopter-chase", PREVIOUS - timedelta(days=1), source_url=listing, category="crime")
        new = story("police-car-damaged-in-crash", NOW - timedelta(hours=3), source_url=listing, category="crime")
        article = build([new, old], previous_rows=[dict(old)])
        self.assertIn("police-car-damaged-in-crash", article["content_html"])

    def test_crime_story_with_a_real_development_comes_back_marked_updated(self) -> None:
        then = story("five-men-found-guilty", PREVIOUS - timedelta(days=1), category="crime",
                     content_html=words(300), last_updated_at=iso(PREVIOUS - timedelta(days=1)))
        now = dict(then, content_html=words(531), last_updated_at=iso(NOW - timedelta(hours=5)))
        article = build([now], previous_rows=[then])
        self.assertIn('data-brief="update"><strong>Updated: Five Men Found Guilty', article["content_html"])
        self.assertTrue(article["excerpt"].startswith("1 updated crime and court story"), article["excerpt"])

    def test_a_correction_is_not_an_update(self) -> None:
        then = story("heywood-man-charged", PREVIOUS - timedelta(days=1), category="crime",
                     content_html=words(120), last_updated_at=iso(PREVIOUS - timedelta(days=1)))
        now = dict(then, content_html=words(122), last_updated_at=iso(NOW - timedelta(hours=2)),
                   corrections=[{"date": "2026-12-16", "note": "Age corrected."}])
        article = build([now], previous_rows=[then])
        self.assertNotIn('data-brief="update"', article["content_html"])

    def test_non_crime_story_growing_is_not_relisted(self) -> None:
        then = story("touchstones-reopening", PREVIOUS - timedelta(days=1), category="community",
                     content_html=words(100), last_updated_at=iso(PREVIOUS - timedelta(days=1)))
        now = dict(then, content_html=words(400), last_updated_at=iso(NOW - timedelta(hours=2)))
        article = build([now], previous_rows=[then])
        self.assertNotIn('data-brief="update"', article["content_html"])

    def test_previous_briefing_is_found_in_the_feed(self) -> None:
        rows = [story("morning-briefing-15-december-2026", PREVIOUS, id="briefing-morning-briefing-15-december-2026",
                      briefing_slot="morning"),
                story("morning-briefing-16-december-2026", NOW, briefing_slot="morning")]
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
