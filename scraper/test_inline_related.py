"""In-text Read more links: strict, never crime, never stacked.

Run: python -m pytest -q scraper/test_inline_related.py
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import inline_related as R  # noqa: E402

BODY = "".join(f"<p>Paragraph {n}.</p>" for n in range(1, 8))


def make_root(articles, archive=()):
    root = Path(tempfile.mkdtemp())
    (root / "articles").mkdir()
    (root / "_redirects").write_text("/articles/retired-hollingworth /news/ 301\n", encoding="utf-8")
    (root / "archive-index.json").write_text(json.dumps(list(archive)), encoding="utf-8")
    for entry in archive:
        slug = entry["slug"]
        (root / "articles" / f"{slug}.html").write_text(
            f'<html><head><link rel="canonical" href="https://rochdaledaily.co.uk/articles/{slug}.html"></head></html>',
            encoding="utf-8")
    return root


def story(slug, title, **extra):
    record = {"slug": slug, "title": title, "category": "environment", "content_html": BODY}
    record.update(extra)
    return record


# Rarity scores are tuned for a paper-sized corpus (~2,100 headlines), so the
# tests use one too. Common words recur; "Hollingworth" stays rare.
_COMMON = "family road warning council plans homes school community event football business".split()
FILLER = [story(f"filler-{n}", f"{_COMMON[n % 11].title()} {_COMMON[(n * 7) % 11]} update number {n}") for n in range(2100)]


def test_related_requires_distinctive_shared_words():
    a = story("lake-volunteers", "Volunteers needed at Hollingworth Lake visitor centre")
    b = story("lake-guide", "Visitor guide to Hollingworth Lake released")
    c = story("road-family", "Family road warning issued in October")
    idx = R.Index([a, b, c] + FILLER, make_root([]))
    assert [s for s, _ in idx.related(a)] == ["lake-guide"]
    assert idx.related(c) == []                       # only common words shared


def test_crime_and_sensitive_excluded_both_ways():
    a = story("lake-a", "Hollingworth Lake visitor centre reopens")
    crime = story("lake-crime", "Man charged after Hollingworth Lake visitor centre theft", category="crime")
    death = story("lake-death", "Inquest into Hollingworth Lake visitor centre death")
    idx = R.Index([a, crime, death] + FILLER, make_root([]))
    assert idx.related(a) == []
    assert idx.related(crime) == []


def test_archive_targets_filtered_and_retired_skipped():
    a = story("lake-a", "Hollingworth Lake visitor centre reopens")
    archive = [
        {"slug": "lake-archive", "title": "Hollingworth Lake visitor centre to close for works", "category": "environment"},
        {"slug": "lake-social", "title": "Not a bad way to start a Wednesday! Our walk round Hollingworth Lake visitor centre", "category": "environment"},
        {"slug": "retired-hollingworth", "title": "Hollingworth Lake visitor centre news", "category": "environment"},
    ]
    idx = R.Index([a] + FILLER, make_root([a], archive))
    assert [s for s, _ in idx.related(a)] == ["lake-archive"]


def test_insert_positions_and_never_after_last_paragraph():
    a = story("lake-a", "Hollingworth Lake visitor centre reopens")
    others = [story("lake-1", "Hollingworth Lake Wave of Light walk returns"),
              story("lake-2", "Volunteers needed at Hollingworth Lake nature reserve"),
              story("lake-3", "Hollingworth Lake sailing club wins regional prize")]
    articles = [a] + others + FILLER
    R._CACHE.clear()
    R._CACHE[id(articles)] = R.Index(articles, make_root([]))
    out = R.insert(BODY, a, articles)
    assert out.count('class="rd-related-inline"') == 3
    assert out.index("Paragraph 2.</p>") < out.index("rd-related-inline") < out.index("Paragraph 3.")
    short = "<p>One.</p><p>Two.</p>"
    assert R.insert(short, a, articles).count("rd-related-inline") == 0


def test_render_read_back_does_not_stack():
    import generate_pages
    from archive_quality import article_body
    a = story("lake-a", "Hollingworth Lake visitor centre reopens")
    b = story("lake-b", "Hollingworth Lake visitor centre summer guide")
    articles = [dict(a), dict(b)] + FILLER
    R._CACHE.clear()
    R._CACHE[id(articles)] = R.Index(articles, make_root([]))
    record = dict(a)
    for _ in range(3):
        page = generate_pages.render_article_page(dict(record), articles)
        assert page.count('class="rd-related-inline"') == 1
        record["content_html"] = article_body(page)
        assert "rd-related-inline" not in record["content_html"]


def test_links_use_clean_urls():
    # 24 Oct 2026: ".html" links were rewritten by the theme step after
    # archive_quality had re-added them, so normalise_public_theme --check
    # failed and every publishing lane stopped.
    a = story("lake-a", "Hollingworth Lake visitor centre reopens")
    b = story("lake-b", "Hollingworth Lake visitor centre summer guide")
    articles = [a, b] + FILLER
    R._CACHE.clear()
    R._CACHE[id(articles)] = R.Index(articles, make_root([]))
    out = R.insert(BODY, a, articles)
    assert 'href="/articles/lake-b"' in out and ".html" not in out


def test_orphans_get_same_area_links_labelled_honestly():
    """6 Nov 2026: 142 of the last 200 pages had no in-text link to another
    story. A story with no subject match gets two "More from <area>" links to
    the newest same-area stories; crime stories are never targets."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    stamp = lambda days: (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    a = story("milnrow-garden", "Garden wall plan refused", area="milnrow-and-newhey", first_published_at=stamp(0))
    near = [story("milnrow-1", "Library opens longer hours", area="milnrow-and-newhey", first_published_at=stamp(1)),
            story("milnrow-2", "Bowling green restored", area="milnrow-and-newhey", first_published_at=stamp(2)),
            story("milnrow-old", "Old item", area="milnrow-and-newhey", first_published_at=stamp(90)),
            story("milnrow-crime", "Man arrested after burglary", area="milnrow-and-newhey",
                  category="crime", first_published_at=stamp(0)),
            story("heywood-1", "Heywood market returns", area="heywood", first_published_at=stamp(0))]
    articles = [a] + near + FILLER
    R._CACHE.clear()
    R._CACHE[id(articles)] = R.Index(articles, make_root([]))
    out = R.insert(BODY, a, articles)
    assert out.count('class="rd-related-inline">More environment news: ') == 2, out
    assert "milnrow-1" in out and "milnrow-2" in out
    assert "milnrow-crime" not in out and "milnrow-old" not in out and "heywood-1" not in out
    assert "Read more:" not in out
    # Roadworks notices are never targets; the nearest stories in time win,
    # so one new story does not become every page's link.
    works = story("milnrow-works", "Roadworks on Newhey Road", area="milnrow-and-newhey", first_published_at=stamp(0))
    older = dict(a, slug="milnrow-older", first_published_at=stamp(10))
    pick = [story("milnrow-9", "Allotment open day", area="milnrow-and-newhey", first_published_at=stamp(9)),
            story("milnrow-11", "Choir concert", area="milnrow-and-newhey", first_published_at=stamp(11))]
    articles = [older, works] + near + pick + FILLER
    R._CACHE.clear()
    R._CACHE[id(articles)] = R.Index(articles, make_root([]))
    out = R.insert(BODY, older, articles)
    assert "milnrow-works" not in out
    assert "milnrow-9" in out and "milnrow-11" in out


def test_fallback_links_share_the_story_category():
    """1 Dec 2026: a Rochdale AFC documentary story (sport) linked to "Is
    Rochdale Town Hall haunted?" and a planning breach. Fallback targets must
    share the category; same area first, then any area; none if none match."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    stamp = lambda days: (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    a = story("dale-doc", "Dale documentary heads to streaming", area="rochdale", category="sport", first_published_at=stamp(0))
    others = [
        story("haunted", "Is the town hall haunted?", area="rochdale", category="community", first_published_at=stamp(0)),
        story("garage", "Garage granted lawful use", area="rochdale", category="environment", first_published_at=stamp(0)),
        story("darts", "Ladies darts team lift trophies", area="heywood", category="sport", first_published_at=stamp(2)),
        story("flint", "Defender named player of the month", area="rochdale", category="sport", first_published_at=stamp(3)),
    ]
    articles = [a] + others + FILLER
    R._CACHE.clear()
    R._CACHE[id(articles)] = R.Index(articles, make_root([]))
    out = R.insert(BODY, a, articles)
    assert "haunted" not in out and "garage" not in out, out
    assert out.count('class="rd-related-inline">More sport: ') == 2, out
    assert out.index("flint") < out.index("darts"), "same area ranks first"
    lonely = story("lonely", "Allotment society elects chair", area="rochdale", category="politics", first_published_at=stamp(0))
    articles = [lonely] + others + FILLER
    R._CACHE.clear()
    R._CACHE[id(articles)] = R.Index(articles, make_root([]))
    assert R.insert(BODY, lonely, articles) == BODY


def test_excluded_sources_get_no_area_fallback():
    """6 Nov 2026: the area fallback read a deliberately excluded source as an
    orphan, so "Drunk driver jailed..." linked to pathology and measles
    stories. Crime, police, sensitive, sponsored and event stories get none."""
    from datetime import datetime, timezone
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    near = [story(f"rochdale-{n}", f"Library story {n}", area="rochdale", first_published_at=stamp) for n in range(3)]
    sources = [
        story("drunk-driver", "Drunk driver jailed after pursuit", area="rochdale", category="crime", first_published_at=stamp),
        story("police-advice", "Advice session for residents", area="rochdale", police_matter=True, first_published_at=stamp),
        story("inquest", "Inquest opens into death of man", area="rochdale", first_published_at=stamp),
        story("sponsored", "Shop offer", area="rochdale", sponsored=True, first_published_at=stamp),
        story("fair", "Winter fair", area="rochdale", category="events", first_published_at=stamp),
    ]
    articles = sources + near + FILLER
    R._CACHE.clear()
    R._CACHE[id(articles)] = R.Index(articles, make_root([]))
    for source in sources:
        assert R.insert(BODY, source, articles) == BODY, source["slug"]
