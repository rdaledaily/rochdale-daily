import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
import generate_pages as pages
import repair_sitemap_lastmod as repair
import generate_image_sitemap as images
import generate_news_sitemap as news
from generate_rss import item_xml


class SitemapCanonicalRoutes(unittest.TestCase):
    def setUp(self):
        self.row = {'slug':'newsroom-update','title':'Verified Rochdale newsroom update',
                    'published_at':'2026-10-19T12:00:00Z','status':'published',
                    'source_kind':'editorial','manual_article':True,
                    'image_url':'assets/img/cards/newsroom.jpg'}

    def test_news_generator_emits_direct_canonical(self):
        tree = news.build_sitemap([self.row],datetime(2026,10,19,13,tzinfo=timezone.utc))
        urls=[n.text for n in tree.getroot().findall('{'+news.SITEMAP_NS+'}url/{'+news.SITEMAP_NS+'}loc')]
        self.assertEqual(urls,['https://rochdaledaily.co.uk/articles/newsroom-update'])

    def test_image_generator_keeps_image_but_uses_direct_article_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            image=root/self.row['image_url']; image.parent.mkdir(parents=True); image.write_bytes(b'local image')
            (root / "articles").mkdir()
            (root / "articles/newsroom-update.html").write_text("<head></head>")
            (root / "articles/redirect.html").write_text("<head></head>")
            (root / "_redirects").write_text("/articles/redirect /news/ 301\n")
            (root / "articles/hidden.html").write_text('<meta name="robots" content="noindex">')
            source = root / "articles.json"
            rows = [dict(self.row, slug=slug) for slug in ("gone", "hidden", "redirect")]
            source.write_text(json.dumps(rows + [self.row]))
            output=root/'image-sitemap.xml'
            with patch.object(images,'ROOT',root),patch.object(images,'ARTICLES',source),patch.object(images,'OUTPUT',output):
                self.assertEqual(images.main(),0)
            tree=ET.parse(output)
            self.assertEqual(len(tree.getroot()), 1)
            self.assertEqual(tree.findtext('{http://www.sitemaps.org/schemas/sitemap/0.9}url/{http://www.sitemaps.org/schemas/sitemap/0.9}loc'),'https://rochdaledaily.co.uk/articles/newsroom-update')
            self.assertIn('https://rochdaledaily.co.uk/assets/img/cards/newsroom.jpg',output.read_text())

    def test_held_and_noindex_records_never_enter_auxiliary_sitemaps(self):
        now = datetime(2026, 10, 19, 13, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp, patch.object(images, "ROOT", Path(tmp)):
            image = Path(tmp) / self.row["image_url"]
            image.parent.mkdir(parents=True)
            image.write_bytes(b"card")
            self.assertIsNotNone(images.eligible(self.row))
            for flag in ("draft", "requires_approval", "hidden", "noindex"):
                row = dict(self.row, **{flag: True})
                self.assertIsNone(images.eligible(row), flag)
                self.assertEqual(news.eligible_articles([row], now), [], flag)

    def test_unreachable_editorial_copy_cannot_hide_live_news_story(self):
        now = datetime(2026, 10, 19, 13, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp, patch.object(news, "ROOT", Path(tmp)):
            root = Path(tmp)
            folder = root / "articles"
            folder.mkdir()
            (folder / "alias.html").write_text('<link rel="canonical" href="https://rochdaledaily.co.uk/articles/newsroom-update">')
            (folder / "redirect.html").write_text("<head></head>")
            (root / "_redirects").write_text("/articles/redirect.html /news/ 301\n")
            (folder / "newsroom-update.html").write_text('<link rel="canonical" href="https://rochdaledaily.co.uk/articles/newsroom-update.html">')
            live = dict(self.row, manual_article=False, source_kind="news")
            rows = [dict(self.row, slug=slug) for slug in ("alias", "missing", "redirect")]
            selected = news.published_pages(rows + [live], now)
            self.assertEqual(selected, [live])
            self.assertEqual(news.eligible_articles(selected, now)[0][1], live)

    def test_trust_pages_require_matching_canonical_and_permission_to_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = pages.SITE_BASE_URL
            (root / "editorial-standards.html").write_text(f'<link rel="canonical" href="{base}/editorial-standards">')
            (root / "about.html").write_text(f'<link rel="canonical" href="{base}/">')
            (root / "contact.html").write_text(f'<meta name="robots" content="noindex"><link rel="canonical" href="{base}/contact">')
            self.assertEqual(pages.locally_indexable_hub_urls(root), [base + "/editorial-standards"])

    def test_hub_dates_are_based_on_content_and_never_the_build_clock(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "sitemap.xml"
            head = '<head><script type="application/ld+json">{"@type":"CollectionPage","dateModified":"2026-10-19T12:00:00Z"}</script></head>'
            with (patch.object(pages, "SITEMAP_PATH", output),
                  patch.object(pages, "category_page_slugs_for_sitemap", return_value=["sport"]),
                  patch.object(pages, "locally_indexable_hub_urls", return_value=[]),
                  patch.object(Path, "read_text", return_value=head)):
                pages.write_sitemap([])
            ns = "{" + repair.NS + "}"
            entries = {n.findtext(ns+"loc"): n.findtext(ns+"lastmod") for n in ET.parse(output).getroot()}
            self.assertIsNone(entries[pages.SITE_BASE_URL + "/"])
            self.assertIsNone(entries[pages.SITE_BASE_URL + "/news/"])
            self.assertEqual(entries[pages.SITE_BASE_URL + "/news/sport"], self.row["published_at"])

    def test_lastmod_audit_accepts_both_clean_and_legacy_article_urls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "articles.json"
            output = root / "sitemap.xml"
            rows = [
                dict(self.row, slug="changed", manual_article=False, source_kind="news", content_updated_at="2026-10-20T13:00:00Z"),
                dict(self.row, slug="polled", manual_article=False, source_kind="news", last_updated_at="2026-10-21T13:00:00Z"),
                dict(self.row, slug="live", live_story=True),
            ]
            source.write_text(json.dumps(rows))
            (root / "articles").mkdir()
            (root / "articles/live.html").write_text('{"dateModified":"2026-10-21T15:00:00Z"}')
            ns = "{" + repair.NS + "}"
            tree = ET.Element(ns + "urlset")
            for slug in ("changed", "polled.html", "live", "archive"):
                node = ET.SubElement(tree, ns + "url")
                ET.SubElement(node, ns + "loc").text = "https://rochdaledaily.co.uk/articles/" + slug
                ET.SubElement(node, ns + "lastmod").text = "2026-10-22"
            ET.ElementTree(tree).write(output)
            with patch.object(repair, "SITEMAP", output), patch.object(repair, "ARTICLES_JSON", source):
                repair.main()
            self.assertEqual([node.findtext(ns + "lastmod") for node in ET.parse(output).getroot()],
                             ["2026-10-20T13:00:00Z", self.row["published_at"], "2026-10-21T15:00:00Z", "2026-10-22"])

    def test_rss_link_and_guid_match_canonical(self):
        item=ET.fromstring(item_xml(self.row))
        self.assertEqual(item.findtext('link'),'https://rochdaledaily.co.uk/articles/newsroom-update')
        self.assertEqual(item.findtext('guid'),item.findtext('link'))


if __name__=='__main__': unittest.main()
