"""Run: PYTHONPATH=scraper python scraper/test_check_redirects_kept.py"""
import tempfile
import unittest
from pathlib import Path

import check_redirects_kept as guard

BEFORE = "/articles/copy /articles/original 301\n/articles/copy.html /articles/original 301\n/articles/restored /articles/x 301\n"


class RedirectGuard(unittest.TestCase):
    def test_dropping_a_redirect_for_a_deleted_page_is_caught(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(guard.lost(BEFORE, "", Path(tmp)),
                             ["/articles/copy", "/articles/copy.html", "/articles/restored"])

    def test_restoring_the_page_allows_removal(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "articles").mkdir()
            (Path(tmp) / "articles" / "restored.html").write_text("x")
            after = "/articles/copy /articles/original 301\n/articles/copy.html /articles/original 301\n"
            self.assertEqual(guard.lost(BEFORE, after, Path(tmp)), [])

    def test_repointing_is_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            after = BEFORE.replace("/articles/original", "/articles/better")
            self.assertEqual(guard.lost(BEFORE, after, Path(tmp)), [])


if __name__ == "__main__":
    unittest.main()
