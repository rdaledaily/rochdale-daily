"""Headline category rules (6 Nov 2026).

Measured on the newest 120 stories: about 1 in 8 was misfiled because the
text scored only one or two incidental words, so the rewrite's own guess
stood. The headline names what happened, so it decides first for these cases.
Run directly: PYTHONPATH=scraper python scraper/test_headline_category_rules.py
"""
from __future__ import annotations

import unittest

import frontpage_pipeline as fp


class HeadlineCategoryRules(unittest.TestCase):
    def check(self, title: str, expected: str) -> None:
        self.assertEqual(fp.headline_category_rule(title), expected, title)

    def test_live_misfiles_are_corrected(self) -> None:
        self.check("Resident escapes fire at Lonsdale Court sheltered housing in Middleton", "news")
        self.check("Three-year-old boy remains critical in hospital after incident at Middleton nursery", "news")
        self.check("Patrick Whelan, 62, dies in roadside work incident in Rochdale", "news")
        self.check("Banned driver leads police on high-speed chase through Rochdale", "crime")
        self.check("Rochdale Council awards contract for Queen's Park SEND improvement project", "business")
        self.check("Middleton council completes purchase of Warwick Mill to boost regeneration", "business")
        self.check("Rochdale and Bury see significant increases in driving test pass rates", "transport")

    def test_exclusions(self) -> None:
        # A coroner's finding is not a criminal case.
        self.check("Inquest Jury Clears Police Following Fatal High-Speed Chase in Rochdale", "")
        # Collisions stay traffic; moorland and waste-site fires stay environment.
        self.check("Man dies after crash on M62", "")
        self.check("Moorland blaze near Watergrove", "")
        self.check("Investigation Launched After Fire at Illegal Waste Site in Rochdale", "")
        # Not an emergency: a festival is What's On news.
        self.check("Ignite Fire Festival returns to Rochdale Town Hall Square", "events")
        self.check("Community efforts revive historic Lodge Mill after devastating fire", "")

    def test_rule_decides_over_text_scoring(self) -> None:
        article = {
            "title": "Resident escapes fire at Lonsdale Court sheltered housing in Middleton",
            "content_html": "<p>Local families were supported by Rochdale Homes.</p>",
            "category": "community",
        }
        fp.clear_category_cache()
        self.assertEqual(fp.article_category(article), "news")

    def test_editorial_lock_still_wins(self) -> None:
        article = {
            "title": "Resident escapes fire at Lonsdale Court",
            "category": "community",
            "editorial_lock": True,
        }
        self.assertEqual(fp.apply_category_rules(dict(article))["category"], "community")

    def test_integrity_audit_honours_editorial_lock(self) -> None:
        # Editor, 11 Dec 2026: the Heywood toy lightsaber story, saved as
        # Crime with editorial_lock, showed under Education because
        # story_integrity_audit re-scored the "school lockdown" headline
        # after every fast-news run.
        import story_integrity_audit as sa
        from editorial_contract import category_for
        title = "Heywood school lockdown: police confirm reported 'sword' was toy lightsaber"
        locked = {"title": title, "category": "crime", "editorial_lock": True, "status": "published"}
        sa.apply_category(locked, [])
        self.assertEqual(locked["category"], "crime")
        self.assertEqual(category_for(dict(locked)), "crime")
        # A locked generic "news" is a default, not a section choice.
        self.assertFalse(sa.editor_category_locked({"category": "news", "editorial_lock": True}))
        # Unlocked stories are still re-scored from the headline.
        unlocked = {"title": title, "category": "crime", "status": "published"}
        if sa.headline_category(unlocked):
            sa.apply_category(unlocked, [])
            self.assertNotEqual(unlocked["category"], "crime")


    def test_performance_is_not_an_event(self) -> None:
        # Editor, 15 Dec 2026: "This is not an event." The bare word
        # "performance" filed a police performance ranking (and a match
        # report) under What's On; with that fixed, the lone word "police"
        # must not make it crime, and "a Level 1 force" is not the A-level.
        import editorial_upgrade as eu
        import story_integrity_audit as sa
        title = "Greater Manchester Police retains top performance ranking for second time"
        body = ("Greater Manchester Police (GMP) has retained its top performance ranking as a "
                "Level 1 force for the second consecutive time.")
        self.assertIsNone(sa.headline_category({"title": title}))
        self.assertNotEqual(sa.headline_category(
            {"title": "Rochdale defeats Barnet 2-1 as Dean Brennan criticises Bees' performance"}), "events")
        self.assertEqual(sa.headline_category(
            {"title": "Feel Good Festival features performances from major artists"}), "events")
        self.assertEqual(sa.headline_category(
            {"title": "Live performance at Rochdale Town Hall this Friday"}), "events")
        self.assertEqual(eu.deterministic_category(f"{title} {body}", "news"), "news")
        self.assertNotEqual(eu.deterministic_category(f"{title} {body}", "events"), "crime")
        self.assertEqual(eu.deterministic_category(
            "Police appeal for witnesses after a man was assaulted on Yorkshire Street", "news"), "crime")
        # Only the ambiguous "police" is discounted, not unambiguous single terms.
        self.assertEqual(eu.deterministic_category("Residents lose thousands to fraud", "community"), "crime")
        self.assertEqual(eu.deterministic_category("Shooting reported near Rochdale town centre", "community"), "crime")
        edu = dict(eu.CATEGORY_ORDER)["education"]
        for text in ("A-level results day", "many A Level courses ask for", "A levels and BTECs"):
            self.assertTrue(edu.search(text), text)
        for text in ("as a Level 1 force", "offers a level of quality", "hold a Level 3 qualification"):
            self.assertFalse(edu.search(text), text)
        slug = "greater-manchester-police-retains-top-performance-ranking-as-level-1-force"
        self.assertEqual(sa.headline_category({"title": title, "slug": slug}), "news")

if __name__ == "__main__":
    unittest.main()
