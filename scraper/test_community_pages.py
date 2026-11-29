"""Community hub pages (generate_community_pages.py) and their links.

Editor's brief, 29 Nov 2026: add This week in court, the Scaffolding
Leaderboard and Spotted: new business, with Community as the hub, and make
sure none of them is an orphan. These tests pin the links that keep them
reachable: main navigation (homepage, live and archived article pages), the
hub, the footer, the sitemap, and the court page's list of every edition.
"""
from __future__ import annotations

import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import generate_community_pages as gcp  # noqa: E402
import generate_pages as gp  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FEATURES = ("/community/this-week-in-court", "/community/scaffolding-leaderboard", "/community/new-businesses")


def iso(days: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


class CourtEditionTests(unittest.TestCase):
    def test_editions_from_feed_and_archive_newest_first_without_duplicates(self):
        articles = [
            {"slug": "this-week-in-court-2026-12-07", "title": "Week 2", "published_at": iso(-1), "status": "published"},
            {"slug": "some-other-story", "title": "Other", "published_at": iso(-1)},
        ]
        archive = [
            {"slug": "this-week-in-court-2026-11-30", "title": "Week 1", "published_at": iso(-8)},
            {"slug": "this-week-in-court-2026-12-07", "title": "Week 2 (archive copy)", "published_at": iso(-1)},
        ]
        editions = gcp.court_editions(articles, archive)
        self.assertEqual([e["slug"] for e in editions], ["this-week-in-court-2026-12-07", "this-week-in-court-2026-11-30"])
        self.assertEqual(editions[0]["title"], "Week 2")

    def test_future_and_unpublished_editions_are_never_linked(self):
        articles = [
            {"slug": "this-week-in-court-2099-01-05", "title": "Future", "published_at": iso(3)},
            {"slug": "this-week-in-court-2026-11-23", "title": "Removed", "published_at": iso(-5), "status": "removed"},
        ]
        self.assertEqual(gcp.court_editions(articles, []), [])

    def test_court_page_links_every_edition_statically(self):
        editions = [
            {"slug": "this-week-in-court-2026-12-07", "title": "Week 2", "excerpt": "x", "published_at": iso(-1)},
            {"slug": "this-week-in-court-2026-11-30", "title": "Week 1", "excerpt": "y", "published_at": iso(-8)},
        ]
        html = gcp.render_court(editions)
        for e in editions:
            self.assertIn(f'href="/articles/{e["slug"]}"', html)
        self.assertIn("Manchester and Salford Magistrates", html)
        self.assertIn("presumed innocent", html.lower())
        empty = gcp.render_court([])
        self.assertIn("first edition", empty.lower())


class HubAndLinkTests(unittest.TestCase):
    def test_hub_links_all_three_and_each_feature_links_back(self):
        hub = gcp.render_index([])
        for href in FEATURES:
            self.assertIn(f'href="{href}"', hub)
        for render in (gcp.render_court([]), gcp.render_scaffolding(), gcp.render_businesses()):
            self.assertIn('href="/community/"', render)
            for href in FEATURES:
                self.assertIn(f'href="{href}"', render)

    def test_pages_have_canonical_unique_titles_and_one_h1(self):
        titles = set()
        for key, render in (("index", lambda: gcp.render_index([])), ("court", lambda: gcp.render_court([])),
                            ("scaffolding", gcp.render_scaffolding), ("businesses", gcp.render_businesses)):
            html = render()
            self.assertIn(f'<link rel="canonical" href="{gcp.PAGES[key][1]}">', html)
            self.assertEqual(html.count("<h1"), 1, key)
            title = re.search(r"<title>(.*?)</title>", html).group(1)
            self.assertNotIn(title, titles)
            titles.add(title)
            self.assertNotIn("noindex", html)

    def test_forms_never_ask_to_publish_contact_details_and_post_to_their_api(self):
        self.assertIn('fetch("/api/scaffolding"', gcp.render_scaffolding())
        self.assertIn('fetch("/api/spotted"', gcp.render_businesses())
        for html in (gcp.render_scaffolding(), gcp.render_businesses()):
            self.assertIn("never published", html)
            self.assertIn('name="website" tabindex="-1"', html)  # honeypot

    def test_written_pages_exist_and_are_in_the_sitemap_source(self):
        gcp.main()
        urls = gcp.community_page_urls()
        self.assertEqual(len(urls), 4)
        self.assertIn("https://rochdaledaily.co.uk/community/", urls)

    def test_homepage_nav_and_footer_link_the_hub(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        nav = html.split('id="main-nav"', 1)[1].split("</ul>", 1)[0]
        self.assertIn('href="/community/"', nav)
        footer = html.split("footer-grid", 1)[1]
        for href in ("/community/",) + FEATURES:
            self.assertIn(f'href="{href}"', footer)

    def test_generated_article_shell_links_the_hub(self):
        self.assertIn('href="/community/">Community</a>', gp.site_shell_markup("/"))
        self.assertIn('href="/community/">Community</a>', gp.archived_shell_markup()[1])

    def test_archived_nav_gets_the_link_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "old-story.html"
            page.write_text(
                '<html><body><div class="utility" data-rd-archived-shell></div>'
                '<nav class="primary-nav archived-nav"><ul class="nav-list">\n'
                '<li><a href="/#whats-on">What’s On</a></li>\n<li><a href="/#democracy">Democracy</a></li>'
                '</ul></nav></body></html>', encoding="utf-8")
            self.assertEqual(gp.modernise_archived_masthead(Path(tmp), skip=set()), 1)
            self.assertEqual(gp.modernise_archived_masthead(Path(tmp), skip=set()), 0)
            text = page.read_text(encoding="utf-8")
            self.assertEqual(text.count('href="/community/"'), 1)
            self.assertLess(text.index("#whats-on"), text.index("/community/"))


if __name__ == "__main__":
    unittest.main()
