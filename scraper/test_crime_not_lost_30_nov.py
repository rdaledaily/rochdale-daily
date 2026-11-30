"""Regression for 30 Nov 2026: a court story filed as traffic, lost from the feed,
and a Morning Briefing filled by Christmas stories.

Run: PYTHONPATH=scraper python scraper/test_crime_not_lost_30_nov.py
"""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import daily_briefing as db
import frontpage_pipeline as fp
import scraper as core


class CourtAndCrimeNeverFiledAsTraffic(unittest.TestCase):
    def test_court_headlines_found_by_the_roads_search_are_crime(self):
        for title in (
            "Killer who hid wife's body under bed is jailed for life - Rochdale Times",
            "Man admits murder of Keeley 'Kiki' Aspinall - Rochdale Times",
            "Heywood man sentenced at Manchester Crown Court",
            "Middleton man charged with burglary",
        ):
            for search_category in ("traffic", "transport", "news", "community"):
                self.assertEqual(core.discovery_category(title, search_category), "crime", (title, search_category))

    def test_road_and_everyday_stories_keep_their_search_category(self):
        self.assertEqual(core.discovery_category("Road closed after crash on Edenfield Road", "traffic"), "traffic")
        self.assertEqual(core.discovery_category("Man suffers cardiac arrest at gym", "news"), "news")


class AbsorbedReportsCountAsCovered(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.object(core, "REWRITE_LEDGER_FILE", Path(self.tmp.name) / "rewrite_ledger.json")
        patch.start()
        self.addCleanup(patch.stop)
        core.reset_rewrite_ledger()
        self.addCleanup(core.reset_rewrite_ledger)

    LATE_REPORT = "https://www.rochdaletimes.co.uk/killer-who-hid-wifes-body-under-bed-is-jailed-for-life/"

    def editor_story(self):
        return {"id": "rd-editorial-howard", "slug": "kyle-howard-sentenced",
                "source_url": "https://gmp-newsroom.prgloo.com/news/man-jailed-for-life",
                "source_urls": ["https://gmp-newsroom.prgloo.com/news/man-jailed-for-life"]}

    def test_editor_version_records_the_report_it_replaced(self):
        merged_auto_record = {"id": "rd-editorial-howard", "slug": "kyle-howard-sentenced",
                              "source_url": "https://gmp-newsroom.prgloo.com/news/man-jailed-for-life",
                              "source_urls": ["https://gmp-newsroom.prgloo.com/news/man-jailed-for-life", self.LATE_REPORT]}
        other = {"id": "x", "slug": "other-story", "source_url": "https://example.com/other"}
        with mock.patch.object(fp, "load_manual_article_records", return_value=[self.editor_story()]):
            out = fp.inject_manual_articles([merged_auto_record, other], datetime.now(timezone.utc))
        self.assertEqual([r["slug"] for r in out], ["kyle-howard-sentenced", "other-story"])
        self.assertEqual(out[0]["absorbed_source_urls"], [self.LATE_REPORT])
        self.assertNotIn(self.LATE_REPORT, out[0]["source_urls"])  # the Sources box is unchanged

    def test_ledger_stops_retrying_a_covered_report(self):
        item = core.Candidate(
            source_name="Rochdale Times", source_url=self.LATE_REPORT,
            source_title="Killer who hid wife's body under bed is jailed for life",
            source_summary="Kyle Howard was jailed for life.",
            source_published_at=core.iso_utc(core.utc_now()), area="rochdale", category="crime",
        )
        core.record_rewrite_attempt(item, "published")
        feed = [dict(self.editor_story(), absorbed_source_urls=[self.LATE_REPORT])]
        state = core.reconcile_rewrite_ledger_with_feed(feed)
        self.assertEqual(state["missing_from_feed"], 0)
        self.assertFalse(core.candidate_is_rewrite_eligible(item, {}))

    def test_report_already_written_off_is_marked_covered(self):
        ledger = core.load_rewrite_ledger()
        ledger[self.LATE_REPORT.rstrip("/")] = {
            "attempts": 1, "urls": [self.LATE_REPORT.rstrip("/")], "outcome": "rejected",
            "reason": "missing from feed after repeated publication attempts; review required",
            "title": "Killer who hid wife's body under bed is jailed for life", "evidence_recovery_policy": 1,
        }
        core.save_rewrite_ledger()
        feed = [dict(self.editor_story(), absorbed_source_urls=[self.LATE_REPORT])]
        state = core.reconcile_rewrite_ledger_with_feed(feed)
        self.assertEqual(state["covered_by_existing_story"], 1)
        entry = core.load_rewrite_ledger()[self.LATE_REPORT.rstrip("/")]
        self.assertEqual((entry["outcome"], entry["reason"]), ("published", "covered by an existing story"))


class BriefingPriorities(unittest.TestCase):
    def christmas(self, n):
        return [{"slug": f"christmas-{i}", "title": f"Christmas party number {i} at venue {i}",
                 "category": "events", "first_published_at": f"2026-11-29T2{i % 10}:00:00Z"} for i in range(n)]

    def test_crime_leads_however_big_the_shared_topic(self):
        crime = {"slug": "killer-jailed", "title": "Killer jailed for life", "category": "crime",
                 "first_published_at": "2026-11-29T10:00:00Z"}
        ranked = db.rank_stories(self.christmas(14) + [crime])
        self.assertEqual(ranked[0]["slug"], "killer-jailed")

    def test_crime_traffic_incident_and_community_share_the_maximum(self):
        stories = [
            {"slug": "c", "title": "Man arrested in Heywood", "category": "crime"},
            {"slug": "t", "title": "Collision closes Manchester Road", "category": "traffic"},
            {"slug": "m", "title": "Food bank appeal in Kirkholt", "category": "community"},
        ]
        for story in stories:
            self.assertEqual(db.rank_stories([story] + self.christmas(14))[0]["slug"], story["slug"])

    def test_filler_features_get_no_priority(self):
        feature = {"slug": "folklore", "title": "The legend of the Healey Dell bride", "category": "community",
                   "content_kind": "feature", "first_published_at": "2026-11-29T23:59:00Z"}
        ranked = db.rank_stories(self.christmas(14) + [feature])
        self.assertNotEqual(ranked[0]["slug"], "folklore")

    def test_one_topic_never_fills_the_briefing(self):
        words = ["Bypass", "Library", "Reservoir", "Allotment", "Brewery", "Orchestra", "Tramline", "Bakery", "Museum", "Canal"]
        others = [{"slug": f"other-{i}", "title": f"{word} update", "category": "news"} for i, word in enumerate(words)]
        picked = db.pick_for_briefing(db.rank_stories(self.christmas(14) + others))
        self.assertEqual(len(picked), db.MAX_ITEMS)
        self.assertLessEqual(sum(s["slug"].startswith("christmas") for s in picked), db.MAX_PER_TOPIC)

    def test_a_quiet_day_still_fills_the_briefing(self):
        picked = db.pick_for_briefing(db.rank_stories(self.christmas(14)))
        self.assertEqual(len(picked), db.MAX_ITEMS)


if __name__ == "__main__":
    unittest.main()
