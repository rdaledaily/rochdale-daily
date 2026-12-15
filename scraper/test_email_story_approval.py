"""Editor's rule, 15 Dec 2026: stories from emails to news@ (other than GMP,
Rochdale Council, NHS and emergency services) wait for her approval."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import email_hold as cdf  # noqa: E402

NEW = "2026-12-15T17:00:00Z"
OLD = "2026-12-15T12:10:40Z"


def story(**extra):
    base = {"id": "x", "slug": "a-story", "title": "T", "published_at": NEW,
            "first_published_at": NEW}
    base.update(extra)
    return base


class EmailStoryApproval(unittest.TestCase):
    def test_business_email_story_is_held(self):
        self.assertTrue(cdf.is_held(
            story(source_name="Cygnet Social Care", source_url="https://www.cygnetgroup.com/"), {"a-story"}))

    def test_manual_email_id_and_press_office_count_as_email(self):
        self.assertTrue(cdf.is_held(
            story(id="manual-email-x", source_name="Great Places Housing Group"), set()))
        self.assertTrue(cdf.is_held(
            story(press_office="The Right Agency press office", source_name="Zambrero"), set()))

    def test_approval_releases_it(self):
        self.assertFalse(cdf.is_held(
            story(source_name="Specsavers Rochdale", editor_approved="2026-12-16"), {"a-story"}))
        self.assertTrue(cdf.is_held(
            story(source_name="Specsavers Rochdale", editor_approved="yes"), {"a-story"}))

    def test_public_bodies_she_kept_automatic(self):
        for name, url in [("Greater Manchester Police", "https://gmp-newsroom.prgloo.com/news/x"),
                          ("Rochdale Borough Council", "https://www.rochdale.gov.uk/news"),
                          ("Pennine Care NHS Foundation Trust", "https://www.penninecare.nhs.uk/"),
                          ("Greater Manchester Fire and Rescue Service", "https://www.manchesterfire.gov.uk/"),
                          ("North West Ambulance Service", "https://www.nwas.nhs.uk/")]:
            self.assertFalse(cdf.is_held(
                story(source_name=name, source_url=url), {"a-story"}), name)

    def test_stories_live_before_the_rule_and_drafts_untouched(self):
        self.assertFalse(cdf.is_held(
            story(source_name="Cygnet Social Care", published_at=OLD, first_published_at=OLD), {"a-story"}))
        # an old story re-dated by an update keeps its first publication time
        self.assertFalse(cdf.is_held(
            story(source_name="United Utilities", published_at=NEW, first_published_at=OLD), {"a-story"}))

    def test_ordinary_story_not_from_email(self):
        self.assertFalse(cdf.is_held(story(source_name="Rochdale Daily"), set()))

    def test_slugs_read_from_submission_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "reports").mkdir()
            (Path(tmp) / "reports" / "email_submission_state.json").write_text(json.dumps(
                {"submissions": [{"canonical_article_slug": "s1"}, {"canonical_article_slug": None}],
                 "entries": [{"canonical_article_slug": "s2"}]}))
            self.assertEqual(cdf.email_sourced_slugs(Path(tmp)), {"s1", "s2"})


class HeldStoriesDoNotPublish(unittest.TestCase):
    """End to end: the express lane and the publisher both skip a held story."""

    def setUp(self):
        import email_hold
        self._from = email_hold.HOLD_FROM
        email_hold.HOLD_FROM = "2026-01-01T00:00:00Z"

    def tearDown(self):
        import email_hold
        email_hold.HOLD_FROM = self._from

    def _repo(self, tmp, entries):
        root = Path(tmp)
        (root / "manual_articles.d").mkdir()
        (root / "articles").mkdir()
        (root / "reports").mkdir()
        (root / "reports" / "email_submission_state.json").write_text(json.dumps(
            {"submissions": [{"canonical_article_slug": e["slug"]} for e in entries if e.get("_email")]}))
        for e in entries:
            e = {k: v for k, v in e.items() if k != "_email"}
            (root / "manual_articles.d" / f"{e['slug']}.json").write_text(json.dumps(e))
        return root

    def entries(self):
        from datetime import datetime, timedelta, timezone
        now = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        base = {"title": "A Rochdale story", "body": "Para one.\n\nPara two.", "category": "news",
                "area": "rochdale", "published_at": now, "first_published_at": now, "last_updated_at": now}
        return [
            {**base, "_email": True, "id": "b1", "slug": "business-held", "source_name": "Zen Internet"},
            {**base, "_email": True, "id": "b2", "slug": "business-approved", "source_name": "Zen Internet",
             "editor_approved": "2026-12-16"},
            {**base, "_email": True, "id": "g1", "slug": "gmp-auto", "source_name": "Greater Manchester Police"},
            {**base, "id": "d1", "slug": "a-draft", "source_name": "Rochdale Daily", "draft": True},
            {**base, "id": "o1", "slug": "own-story", "source_name": "Rochdale Daily"},
        ]

    def test_express_lane(self):
        import build_express
        with tempfile.TemporaryDirectory() as tmp:
            root = self._repo(tmp, self.entries())
            old = build_express.ROOT
            build_express.ROOT = root
            try:
                slugs = {i["slug"] for i in build_express.build()["items"]}
            finally:
                build_express.ROOT = old
        self.assertEqual(slugs, {"business-approved", "gmp-auto", "own-story"})

    def test_publisher(self):
        import os
        import manual_articles
        with tempfile.TemporaryDirectory() as tmp:
            root = self._repo(tmp, self.entries())
            cwd = os.getcwd()
            os.chdir(root)
            try:
                slugs = {r["slug"] for r in manual_articles.load_manual_article_records()}
            finally:
                os.chdir(cwd)
        self.assertNotIn("business-held", slugs)
        self.assertNotIn("a-draft", slugs)
        self.assertTrue({"business-approved", "gmp-auto", "own-story"} <= slugs, slugs)


if __name__ == "__main__":
    unittest.main()
