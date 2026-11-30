"""seo_link_hygiene: the Ahrefs 30 Nov 2026 site-wide fixes, on a small fake site."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import seo_link_hygiene as H  # noqa: E402
from daily_briefing import briefing_excerpt  # noqa: E402
from generate_pages import legacy_redirect_rule  # noqa: E402

SITE = "https://rochdaledaily.co.uk"


def article(slug, links=(), desc="Short.", copy="<p>Short.</p>", canonical=None, extra_head=""):
    canonical = canonical or f"{SITE}/articles/{slug}"
    anchors = "".join(f'<a href="{href}">x</a>' for href in links)
    return (
        f'<html><head><title>{slug}</title><meta name="description" content="{desc}">'
        f'<meta property="og:title" content="{slug}"><meta name="twitter:card" content="summary">'
        f'<link rel="canonical" href="{canonical}"><meta property="og:url" content="{canonical}">{extra_head}</head>'
        f'<body><div class="article-copy">{copy}</div>{anchors}</body></html>'
    )


def build(files: dict[str, str], redirects: str) -> Path:
    root = Path(tempfile.mkdtemp())
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / "_redirects").write_text(redirects, encoding="utf-8")
    return root


REDIRECTS = """/articles/old-cruckle /articles/why-rochdale-says-cruckle 301
/articles/old-cruckle.html /articles/why-rochdale-says-cruckle 301
/articles/hop-one /articles/hop-two 301
/articles/hop-two /articles/final-story 301
/articles/to-nowhere /articles/missing-page 301
/articles/:splat /x 301
"""


def test_links_to_redirects_point_at_the_final_page():
    root = build({
        "articles/why-rochdale-says-cruckle.html": article("why-rochdale-says-cruckle"),
        "articles/final-story.html": article("final-story"),
        "articles/reader.html": article("reader", links=(
            "old-cruckle",                                # relative read-next card
            "/articles/hop-one",                          # two-hop chain
            f"{SITE}/articles/old-cruckle.html#top",      # absolute, .html, fragment
            "/articles/to-nowhere",                       # ends on a 404: left alone
            "/articles/final-story",                      # already fine
            "mailto:news@rochdaledaily.co.uk",
        )),
    }, REDIRECTS)
    stats = H.sweep(root)
    page = (root / "articles/reader.html").read_text(encoding="utf-8")
    assert 'href="why-rochdale-says-cruckle"' in page
    assert 'href="/articles/final-story"' in page and 'href="/articles/hop-one"' not in page
    assert f'href="{SITE}/articles/why-rochdale-says-cruckle#top"' in page
    assert 'href="/articles/to-nowhere"' in page
    assert stats["links_unredirected"] == 3
    # Idempotent: a second pass changes nothing.
    assert H.sweep(root)["pages_changed"] == 0


def test_canonical_to_redirect_or_html_address_is_made_final_and_tidy():
    root = build({
        "articles/final-story.html": article("final-story"),
        "articles/dupe.html": article("dupe", canonical=f"{SITE}/articles/hop-one"),
        "articles/self.html": article("self", canonical=f"{SITE}/articles/self.html"),
    }, REDIRECTS)
    H.sweep(root)
    dupe = (root / "articles/dupe.html").read_text(encoding="utf-8")
    assert f'<link rel="canonical" href="{SITE}/articles/final-story"' in dupe
    assert f'og:url" content="{SITE}/articles/final-story"' in dupe
    own = (root / "articles/self.html").read_text(encoding="utf-8")
    assert f'<link rel="canonical" href="{SITE}/articles/self"' in own


def test_pages_without_social_tags_get_them_but_noindex_pages_do_not():
    plain = ('<html><head><title>Central Rochdale news | Rochdale Daily</title>'
             '<meta name="description" content="News from Central Rochdale.">'
             f'<link rel="canonical" href="{SITE}/wards/central-rochdale"></head><body></body></html>')
    hidden = '<html><head><meta name="robots" content="noindex"><title>Editor</title></head><body></body></html>'
    root = build({"wards/central-rochdale.html": plain, "moderate.html": hidden}, "")
    H.sweep(root)
    ward = (root / "wards/central-rochdale.html").read_text(encoding="utf-8")
    for tag in ('property="og:title" content="Central Rochdale news | Rochdale Daily"',
                f'property="og:url" content="{SITE}/wards/central-rochdale"',
                'name="twitter:card" content="summary"', 'property="og:image"'):
        assert tag in ward, tag
    assert "og:title" not in (root / "moderate.html").read_text(encoding="utf-8")


def test_short_article_description_grows_from_the_lede_only():
    copy = ("<p>Rochdale AFC face York City on Saturday.</p>"
            "<p>Kick-off at the Crown Oil Arena is 3pm and tickets are still on sale from the club shop.</p>"
            "<h2>Weather</h2><p>Cloudy 9C. The Morning Briefing is published every day at 9am.</p>")
    root = build({"articles/match.html": article("match", desc="Rochdale AFC face York City on Saturday.", copy=copy)}, "")
    H.sweep(root)
    page = (root / "articles/match.html").read_text(encoding="utf-8")
    want = ("Rochdale AFC face York City on Saturday. Kick-off at the Crown Oil Arena is 3pm "
            "and tickets are still on sale from the club shop.")
    assert f'name="description" content="{want}"' in page
    assert "published every day" not in page.split("</head>")[0]


def test_listing_description_names_whole_headlines_skipping_long_ones():
    long_headline = "A" * 95
    copy = ("<p>11 new stories in the Rochdale borough since yesterday morning.</p><h2>The stories</h2><ul>"
            f'<li><a href="/a"><strong>{long_headline}</strong></a></li>'
            '<li><a href="/b"><strong>Heywood toy appeal seeks donations</strong></a></li></ul>')
    root = build({"articles/morning-briefing-1-december-2026.html": article(
        "morning-briefing-1-december-2026",
        desc="11 new stories in the Rochdale borough since yesterday morning.", copy=copy)}, "")
    H.sweep(root)
    page = (root / "articles/morning-briefing-1-december-2026.html").read_text(encoding="utf-8")
    assert ('content="11 new stories in the Rochdale borough since yesterday morning. '
            'Including: Heywood toy appeal seeks donations."') in page


def test_hub_description_completed_and_long_ones_capped():
    hub = ('<html><head><title>Sport</title><meta name="description" content="Rochdale AFC, Hornets and grassroots sport">'
           '<meta property="og:title" content="x"><meta name="twitter:card" content="summary"></head><body></body></html>')
    long_desc = "word " * 50
    trust = (f'<html><head><title>T</title><meta name="description" content="{long_desc}">'
             '<meta property="og:title" content="x"><meta name="twitter:card" content="summary"></head><body></body></html>')
    root = build({"news/sport.html": hub, "editorial-standards.html": trust}, "")
    H.sweep(root)
    sport = (root / "news/sport.html").read_text(encoding="utf-8")
    assert f"Rochdale AFC, Hornets and grassroots sport. {H.HUB_SUFFIX}" in sport
    import re
    desc = re.search(r'name="description" content="([^"]*)"', (root / "editorial-standards.html").read_text()).group(1)
    assert len(desc) <= 155 and desc.endswith("...")


def test_briefing_excerpt_at_source():
    lead = "3 new stories in the Rochdale borough since yesterday morning."
    out = briefing_excerpt(lead, ["X" * 100, "Toy appeal opens", "Road closed"])
    assert out == f"{lead} Including: Toy appeal opens; Road closed."
    assert len(out) <= 155
    assert briefing_excerpt(lead, []) == lead


def test_legacy_stub_becomes_a_real_redirect_rule():
    root = Path(tempfile.mkdtemp())
    rules = root / "_redirects"
    rules.write_text("/rochdale / 301\n", encoding="utf-8")
    assert legacy_redirect_rule("why-does-rochdale-say-cruckle", "why-rochdale-says-cruckle", rules)
    text = rules.read_text(encoding="utf-8")
    assert "/articles/why-does-rochdale-say-cruckle /articles/why-rochdale-says-cruckle 301" in text
    assert "/articles/why-does-rochdale-say-cruckle.html /articles/why-rochdale-says-cruckle 301" in text
    assert not legacy_redirect_rule("why-does-rochdale-say-cruckle", "why-rochdale-says-cruckle", rules)
