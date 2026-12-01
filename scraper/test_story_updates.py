"""Older stories on a running story point at the newest follow-up."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import apply_story_updates as su  # noqa: E402

PAGE = '<html><div class="article-copy"><p>Old copy.</p></div></html>'


def test_newest_follow_up_wins():
    recs = [
        {"slug": "first-follow-up", "title": "First", "published_at": "2026-11-01T00:00:00Z", "updates_stories": ["old"]},
        {"slug": "second-follow-up", "title": "Second", "published_at": "2026-12-01T00:00:00Z", "updates_stories": ["old", "first-follow-up"]},
    ]
    p = su.plan(recs)
    assert p["old"] == ("second-follow-up", "Second")
    assert p["first-follow-up"] == ("second-follow-up", "Second")
    assert "second-follow-up" not in p


def test_unpublished_follow_up_is_ignored():
    assert su.plan([{"slug": "x", "status": "draft", "updates_stories": ["old"]}]) == {}
    assert su.plan([{"slug": "x", "enabled": False, "updates_stories": ["old"]}]) == {}


def test_line_is_idempotent_and_removable():
    once = su.fix_page(PAGE, ("new", "New headline"))
    assert once.count("rd-story-update") == 1
    assert '<div class="article-copy"><p class="rd-story-update"' in once
    assert su.fix_page(once, ("new", "New headline")) == once
    assert su.fix_page(once, None) == PAGE


def test_main_rewrites_page(tmp_path):
    (tmp_path / "articles").mkdir()
    (tmp_path / "articles" / "old.html").write_text(PAGE, encoding="utf-8")
    stats = su.main(tmp_path, [{"slug": "new", "title": "New", "updates_stories": ["old", "gone"]}])
    assert stats == {"links": 2, "pages": 1, "missing_pages": 1}
    assert 'href="/articles/new"' in (tmp_path / "articles" / "old.html").read_text(encoding="utf-8")
