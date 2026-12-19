"""The permanent /morning-briefing page (editor, 19 Dec 2026)."""
from __future__ import annotations

import generate_pages as g


def _briefing(slug: str, published: str) -> dict:
    return {
        "slug": slug,
        "title": "Morning Briefing: Saturday 19 December 2026",
        "briefing_slot": "morning",
        "publication_route": "daily-briefing",
        "first_published_at": published,
        "published_at": published,
        "content_html": '<p><a href="some-story">Story</a> <a href="../news/">News</a></p>',
    }


def test_is_morning_briefing():
    assert g.is_morning_briefing({"briefing_slot": "morning"})
    assert g.is_morning_briefing({"slug": "morning-briefing-1-january-2027"})
    assert not g.is_morning_briefing({"slug": "evening-wrap-up-1-january-2027", "briefing_slot": "evening"})
    assert not g.is_morning_briefing({"slug": "council-story"})


def test_latest_briefing_is_newest():
    rows = [_briefing("morning-briefing-18-december-2026", "2026-12-18T09:00:00Z"),
            _briefing("morning-briefing-19-december-2026", "2026-12-19T09:00:00Z"),
            {"slug": "other", "first_published_at": "2026-12-19T11:00:00Z"}]
    assert g.latest_morning_briefing(rows)["slug"] == "morning-briefing-19-december-2026"


def test_rebase_to_root():
    page = '<a href="some-story">x</a><a href="../news/">y</a><a href="/abs">z</a><a href="#top">t</a><a href="mailto:a@b.c">m</a><a href="https://x.y">h</a>'
    out = g._rebase_to_root(page)
    assert 'href="/articles/some-story"' in out
    assert 'href="/news/"' in out
    assert 'href="/abs"' in out and 'href="#top"' in out
    assert 'href="mailto:a@b.c"' in out and 'href="https://x.y"' in out


def test_frontpage_link_points_at_permanent_page(tmp_path):
    index = tmp_path / "index.html"
    index.write_text('<a href="/articles/morning-briefing-19-december-2026">b</a>'
                     '<a href="/articles/morning-briefing-17-december-2026">old</a>', encoding="utf-8")
    assert g.point_frontpage_at_morning_briefing("morning-briefing-19-december-2026", index) == 1
    text = index.read_text(encoding="utf-8")
    assert 'href="/morning-briefing"' in text
    assert "morning-briefing-17-december-2026" in text
