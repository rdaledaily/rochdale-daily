"""A story held for the editor never fails the manual publication invariant.

Regression for 19 Dec 2026: a news@ submission held by email_hold.py was
dropped from articles.json as designed, but verify_manual_publication.py still
expected it there, so every publish run failed from 13:25.
Run: python -m pytest -q scraper/test_manual_invariant_skips_held.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _site(approved: bool):
    root = Path(tempfile.mkdtemp())
    (root / "manual_articles.d").mkdir()
    (root / "reports").mkdir()
    entry = {"slug": "held-business-story", "title": "Held business story", "body": "Text.",
             "category": "business", "status": "published", "source_name": "Example Ltd",
             "first_published_at": "2026-12-19T13:10:00Z", "published_at": "2026-12-19T13:10:00Z"}
    if approved:
        entry["editor_approved"] = "2026-12-19"
    (root / "manual_articles.d" / "held-business-story.json").write_text(json.dumps(entry), encoding="utf-8")
    (root / "reports" / "email_submission_state.json").write_text(json.dumps(
        {"submissions": [{"canonical_article_slug": "held-business-story"}]}), encoding="utf-8")
    (root / "story_blocklist.json").write_text(json.dumps({"slugs": []}), encoding="utf-8")
    return root


def _source_slugs(root):
    import verify_manual_publication as v
    cwd = os.getcwd()
    try:
        os.chdir(root)
        return {v.canonical_source_slug(r) for r in v.source_entries()}
    finally:
        os.chdir(cwd)


def test_held_story_not_expected_in_feed():
    assert "held-business-story" not in _source_slugs(_site(approved=False))


def test_approved_story_still_expected_in_feed():
    assert "held-business-story" in _source_slugs(_site(approved=True))


if __name__ == "__main__":
    test_held_story_not_expected_in_feed()
    test_approved_story_still_expected_in_feed()
    print("ok")
