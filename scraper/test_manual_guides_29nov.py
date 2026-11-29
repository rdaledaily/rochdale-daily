#!/usr/bin/env python3
"""Editor guides (29 Nov 2026): "## " subheadings and SEO keyword tags.

Run: PYTHONPATH=scraper python scraper/test_manual_guides_29nov.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import manual_articles as ma  # noqa: E402
from generate_pages import seo_keywords, seo_tag_list  # noqa: E402

html = ma._content_html({"body": "Intro <b>text</b>.\n\n## Week of 7 December\n\nAn event."})
assert html == "<p>Intro &lt;b&gt;text&lt;/b&gt;.</p><h2>Week of 7 December</h2><p>An event.</p>", html
assert "<h2>" not in ma._content_html({"body": "Not ## a heading"})

article = {"area": "rochdale", "category": "community", "tags": ["Christmas events Rochdale", "kids Christmas parties Rochdale"]}
assert seo_keywords(article).startswith("Christmas events Rochdale, kids Christmas parties Rochdale"), seo_keywords(article)
assert "kids Christmas parties Rochdale" in seo_tag_list(article)
print("Guide subheadings render safely and editor SEO keywords lead the keyword list.")
