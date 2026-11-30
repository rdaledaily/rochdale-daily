"""Regression, 30 Nov 2026: Rochdale Daily's own articles, indexed by Google News,
came back as leads and five were published a second time under new addresses.

Run: PYTHONPATH=scraper python scraper/test_no_self_ingest.py
"""
import unittest
from types import SimpleNamespace

import scraper as core
import run_fast_local_pipeline as fast


def lead(**fields):
    base = {"source_name": "", "source_url": "", "publisher_home_url": "", "source_title": "x",
            "area": "rochdale", "category": "news", "related_sources": []}
    base.update(fields)
    return SimpleNamespace(**base)


class OwnArticlesAreNeverLeads(unittest.TestCase):
    def test_direct_and_google_news_copies_are_ours(self):
        self.assertTrue(core.is_own_publication(lead(
            source_name="Rochdaledaily",
            source_url="https://rochdaledaily.co.uk/articles/new-housing-safety-deadlines-introduced-under-awaab-s-law")))
        self.assertTrue(core.is_own_publication(lead(
            source_name="rochdaledaily.co.uk", source_url="https://news.google.com/rss/articles/CBMi",
            publisher_home_url="https://rochdaledaily.co.uk")))

    def test_other_outlets_are_not(self):
        for name, url in (("Rochdale Times", "https://www.rochdaletimes.co.uk/awaabs-legacy/"),
                          ("Manchester Evening News", "https://www.manchestereveningnews.co.uk/news/x")):
            self.assertFalse(core.is_own_publication(lead(source_name=name, source_url=url)))

    def test_reservoir_refuses_our_own_article(self):
        reason = fast.reservoir_junk_reason(lead(
            source_name="Rochdaledaily", source_url="https://rochdaledaily.co.uk/articles/the-white-lion-s-got-talent-auditions-rochdale"))
        self.assertEqual(reason, "Rochdale Daily's own article")

    def test_editorial_records_naming_rochdale_daily_stay_allowed(self):
        # Finished articles still pass source_is_denied: 94 live editorial
        # records name "Rochdale Daily" as their source.
        self.assertFalse(core.source_is_denied("Rochdale Daily", ""))


if __name__ == "__main__":
    unittest.main()
