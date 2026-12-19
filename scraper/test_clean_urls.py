#!/usr/bin/env python3
"""Internal links, canonicals and sitemaps use the address that answers 200.

Measured 19 October 2026 by the live search audit: 36 sitemap URLs and their
canonicals were .html addresses that Cloudflare answers with a 308 redirect,
20,535 internal links pointed at such addresses, and 2 sitemap entries were
pages that had been removed.

Run:  PYTHONPATH=scraper python scraper/test_clean_urls.py
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clean_urls as cu  # noqa: E402

PAGE = """<html><head><link rel="canonical" href="https://rochdaledaily.co.uk/news/crime.html">
<meta property="og:url" content="https://rochdaledaily.co.uk/news/crime.html">
<script type="application/ld+json">{"item": "https://rochdaledaily.co.uk/news/education.html", "home": "https://rochdaledaily.co.uk/index.html"}</script>
<link rel="stylesheet" href="/assets/css/site.css"></head><body>
<a class="related-story" href="council-approves-plan.html">x</a>
<a href="/articles/a-story.html#comments">y</a>
<a href="../news/index.html">sections</a>
<a href="/category.html?area=heywood">heywood</a>
<a href="https://www.rochdale.gov.uk/news/article/1/thing.html">council</a>
<a href="mailto:news@rochdaledaily.co.uk">email</a>
<a href="//cdn.example.com/x.html">cdn</a>
</body></html>"""


class CleanText(unittest.TestCase):
    def setUp(self):
        self.out = cu.clean_text(PAGE)

    def test_canonical_og_and_structured_data_use_the_clean_address(self):
        self.assertIn('rel="canonical" href="https://rochdaledaily.co.uk/news/crime"', self.out)
        self.assertIn('content="https://rochdaledaily.co.uk/news/crime"', self.out)
        self.assertIn('"item": "https://rochdaledaily.co.uk/news/education"', self.out)
        self.assertIn('"home": "https://rochdaledaily.co.uk/"', self.out)

    def test_internal_links_lose_html_and_keep_fragments_and_queries(self):
        self.assertIn('href="council-approves-plan"', self.out)
        self.assertIn('href="/articles/a-story#comments"', self.out)
        self.assertIn('href="../news/"', self.out)
        self.assertIn('href="/category?area=heywood"', self.out)

    def test_external_links_assets_and_schemes_are_untouched(self):
        self.assertIn('href="https://www.rochdale.gov.uk/news/article/1/thing.html"', self.out)
        self.assertIn('href="mailto:news@rochdaledaily.co.uk"', self.out)
        self.assertIn('href="//cdn.example.com/x.html"', self.out)
        self.assertIn('href="/assets/css/site.css"', self.out)

    def test_cleaning_twice_changes_nothing(self):
        self.assertEqual(cu.clean_text(self.out), self.out)


class Sitemaps(unittest.TestCase):
    def test_entries_for_removed_pages_are_dropped_and_the_rest_cleaned(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "articles").mkdir()
            (root / "news").mkdir()
            (root / "articles" / "kept.html").write_text("x", encoding="utf-8")
            (root / "news" / "crime.html").write_text("x", encoding="utf-8")
            (root / "index.html").write_text("x", encoding="utf-8")
            xml = ("<urlset>\n<url><loc>https://rochdaledaily.co.uk/</loc></url>\n"
                   "<url><loc>https://rochdaledaily.co.uk/articles/kept</loc></url>\n"
                   "<url><loc>https://rochdaledaily.co.uk/articles/taken-down</loc></url>\n"
                   "<url><loc>https://rochdaledaily.co.uk/news/crime.html</loc></url>\n</urlset>")
            out, dropped = cu.clean_sitemap_text(xml, root)
        self.assertEqual(dropped, 1)
        self.assertNotIn("taken-down", out)
        self.assertIn("<loc>https://rochdaledaily.co.uk/news/crime</loc>", out)
        self.assertIn("<loc>https://rochdaledaily.co.uk/articles/kept</loc>", out)
        self.assertIn("<loc>https://rochdaledaily.co.uk/</loc>", out)

    def test_entries_that_redirects_send_elsewhere_are_dropped(self):
        # Ahrefs, 26 Nov 2026: two story URLs answered 301 from _redirects
        # while their old page files were still on disk and in the sitemaps.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "articles").mkdir()
            (root / "articles" / "old-slug.html").write_text("x", encoding="utf-8")
            (root / "articles" / "new-slug.html").write_text("x", encoding="utf-8")
            (root / "_redirects").write_text("# note\n/articles/old-slug /articles/new-slug 301\n"
                                             "/articles/old-slug.html /articles/new-slug 301\n", encoding="utf-8")
            xml = ("<urlset>\n<url><loc>https://rochdaledaily.co.uk/articles/old-slug</loc></url>\n"
                   "<url><loc>https://rochdaledaily.co.uk/articles/new-slug</loc></url>\n</urlset>")
            out, dropped = cu.clean_sitemap_text(xml, root)
        self.assertEqual(dropped, 1)
        self.assertNotIn("old-slug", out)
        self.assertIn("new-slug", out)


class AddressOnlyPages(unittest.TestCase):
    def test_pages_outside_the_theme_list_get_clean_canonicals(self):
        # Ahrefs, 26 Nov 2026: 13 pages added after the theme list was
        # written (advertise, whats-on, weather/*, guides/* ...) declared
        # their 308-redirecting .html address as canonical.
        import normalise_public_theme as npt
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "weather").mkdir()
            page = ('<html><head><link rel="canonical" href="https://rochdaledaily.co.uk/weather/milnrow.html">'
                    '</head><body><a href="/whats-on.html">x</a></body></html>')
            (root / "weather" / "milnrow.html").write_text(page, encoding="utf-8")
            (root / "tool.html").write_text("<html><head></head><body>no canonical</body></html>", encoding="utf-8")
            pages = [p.relative_to(root).as_posix() for p in npt.address_only_pages(root)]
            self.assertEqual(pages, ["weather/milnrow.html"])
            out = cu.clean_text(page)
        self.assertIn('href="https://rochdaledaily.co.uk/weather/milnrow"', out)
        self.assertIn('href="/whats-on"', out)



class PaidLinkTests(unittest.TestCase):
    def test_tracker_links_are_marked_sponsored(self):
        from clean_urls import mark_paid_links
        tag = '<a href="https://rd-ads.example.workers.dev/go/dir-x" target="_blank" rel="nofollow noopener noreferrer">'
        self.assertIn('rel="sponsored nofollow noopener noreferrer"', mark_paid_links(tag))
        bare = '<a href="https://rd-ads.example.workers.dev/go/dir-x">'
        self.assertIn('rel="sponsored nofollow noopener noreferrer"', mark_paid_links(bare))
        own = '<a href="https://go.rochdaledaily.co.uk/go/dir-x" target="_blank">'
        self.assertIn('rel="sponsored nofollow noopener noreferrer"', mark_paid_links(own))

    def test_editorial_links_are_left_alone(self):
        from clean_urls import mark_paid_links
        tag = '<a href="https://www.rochdale.gov.uk/go/x" rel="noopener">'
        self.assertEqual(mark_paid_links(tag), tag)


class DeniedLinkTests(unittest.TestCase):
    def test_denied_source_item_removed_and_inline_link_unwrapped(self):
        from clean_urls import strip_denied_links
        html = ('<ul><li><a href="https://www.uco.es/scai/x?xml=data:video" rel="nofollow">Open source 1</a></li>'
                '<li><a href="https://www.bbc.co.uk/sport">Open source 2</a></li></ul>'
                '<p>See <a href="https://sub.uco.es/p">the stream</a> now.</p>')
        out = strip_denied_links(html)
        self.assertNotIn("uco.es", out)
        self.assertIn("bbc.co.uk", out)
        self.assertIn("<p>See the stream now.</p>", out)


class ScriptLinkTests(unittest.TestCase):
    def test_public_scripts_link_to_clean_addresses(self):
        import re
        root = Path(__file__).resolve().parents[1] / "assets"
        offenders = []
        for script in list(root.glob("*.js")) + list(root.glob("js/*.js")):
            for match in re.finditer(r"""['"`]/[a-z0-9_/-]*\.html(?=[#?'"`])""", script.read_text(encoding="utf-8")):
                offenders.append(f"{script.name}: {match.group(0)}")
        self.assertEqual(offenders, [], "internal .html links answer 308; link to the clean address")


class CanonicalRedirectTests(unittest.TestCase):
    """Ahrefs, 30 Nov 2026: "Canonical points to redirect" on pages whose
    canonical named a duplicate that merge_duplicates.py had turned into a 301."""

    RULES = ("/articles/copy /articles/survivor 301\n"
             "/articles/copy.html /articles/survivor 301\n"
             "/articles/a /articles/b 301\n/articles/b /articles/c 301\n"
             "/articles/loop1 /articles/loop2 301\n/articles/loop2 /articles/loop1 301\n"
             "/go https://example.com/elsewhere 302\n")

    def page(self, canonical):
        return (f'<html><head><link rel="canonical" href="https://rochdaledaily.co.uk{canonical}">'
                f'<meta property="og:url" content="https://rochdaledaily.co.uk{canonical}">'
                f'</head><body><a href="https://rochdaledaily.co.uk/articles/copy">body link</a></body></html>')

    def resolved(self, canonical):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "_redirects").write_text(self.RULES, encoding="utf-8")
            return cu.resolve_canonical(self.page(canonical), cu.redirect_targets(root))

    def test_canonical_naming_a_merged_copy_points_at_the_survivor(self):
        out = self.resolved("/articles/copy")
        self.assertIn('rel="canonical" href="https://rochdaledaily.co.uk/articles/survivor"', out)
        self.assertIn('og:url" content="https://rochdaledaily.co.uk/articles/survivor"', out)
        # Only the head is touched; body links are dead_links.py's job.
        self.assertIn('<a href="https://rochdaledaily.co.uk/articles/copy">', out)

    def test_html_form_and_chains_resolve_to_the_final_page(self):
        self.assertIn("/articles/survivor\"", self.resolved("/articles/copy.html"))
        self.assertIn('href="https://rochdaledaily.co.uk/articles/c"', self.resolved("/articles/a"))

    def test_loops_external_and_unredirected_canonicals_stay_safe(self):
        self.assertIn("/articles/loop", self.resolved("/articles/loop1"))
        self.assertIn('href="https://rochdaledaily.co.uk/go"', self.resolved("/go"))
        self.assertEqual(self.resolved("/articles/live"), self.page("/articles/live"))

    def test_normalise_fixes_a_survivor_page_end_to_end(self):
        import normalise_public_theme as npt
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "_redirects").write_text(self.RULES, encoding="utf-8")
            (root / "guides").mkdir()
            page = root / "guides" / "survivor.html"
            page.write_text('<html><head><link rel="canonical" href="https://rochdaledaily.co.uk/articles/copy.html">'
                            '</head><body></body></html>', encoding="utf-8")
            self.assertIn(page, npt.address_only_pages(root))
            targets = cu.redirect_targets(root)
            out = cu.resolve_canonical(cu.clean_text(page.read_text(encoding="utf-8")), targets)
        self.assertIn('href="https://rochdaledaily.co.uk/articles/survivor"', out)


class TakedownFinalPassTests(unittest.TestCase):
    def test_remove_story_runs_the_final_url_pass(self):
        # 29 Nov 2026 19:45: a takedown commit deployed .html canonicals and 67
        # .html sitemap entries because remove_story.py skipped this pass.
        src = (Path(__file__).resolve().parent / "remove_story.py").read_text(encoding="utf-8")
        self.assertIn("from normalise_public_theme import normalise\n", src)
        self.assertLess(src.index("sweep(Path(\".\")"), src.index("from normalise_public_theme import normalise\n"))

if __name__ == "__main__":
    unittest.main()
