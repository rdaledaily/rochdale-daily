"""9 Dec 2026: an old editor-pinned lead failed the fast-lane health check.

Editor, 18 Nov 2026: every active editor pin leads, however old the story, and
the selector does exactly that. The health check still failed any run whose
lead was older than 24 hours, so the power-cuts pin (published 7 Dec 21:44,
pinned until 9 Dec 21:44) failed the run at 9 Dec 09:47 and nothing it found
was committed. An active pin now produces a warning; an unpinned old lead
still fails.
"""
from __future__ import annotations

import json
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import check_scraper_health as mod


def iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def run(lead: dict) -> tuple[dict, str | None]:
    now = datetime.now(timezone.utc)
    fresh = {
        "title": "Rochdale Town Hall falcon webcam back online",
        "slug": "falcon-webcam",
        "status": "published",
        "category": "community",
        "source_kind": "article",
        "first_published_at": iso(now - timedelta(hours=1)),
    }
    articles = [lead, fresh]
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        mod.STATUS_PATH = tmp_path / "status.json"
        mod.ARTICLES_PATH = tmp_path / "articles.json"
        mod.FRONTPAGE_PATH = tmp_path / "frontpage.json"
        mod.HEALTH_PATH = tmp_path / "health.json"
        mod.STATUS_PATH.write_text(json.dumps({"raw_candidates": 50, "new_articles": 3, "live_articles": 60}))
        mod.ARTICLES_PATH.write_text(json.dumps(articles))
        mod.FRONTPAGE_PATH.write_text(json.dumps({"articles": articles}))
        error = None
        try:
            mod.main()
        except SystemExit as exc:
            error = str(exc)
        health = json.loads(mod.HEALTH_PATH.read_text())
    return health, error


def lead_story(pinned: bool) -> dict:
    now = datetime.now(timezone.utc)
    story = {
        "title": "Power cuts hit homes across the borough",
        "slug": "power-cuts",
        "status": "published",
        "category": "news",
        "source_kind": "article",
        "first_published_at": iso(now - timedelta(hours=36)),
    }
    if pinned:
        story["featured"] = True
        story["frontpage_until"] = iso(now + timedelta(hours=12))
    return story


LEAD_FAILURE = "homepage lead has neither"


def test_active_pin_old_lead_is_a_warning_not_a_failure() -> None:
    health, error = run(lead_story(pinned=True))
    assert not any(LEAD_FAILURE in f for f in health["failures"]), health["failures"]
    assert any("editor pin older than" in w for w in health["warnings"]), health["warnings"]
    assert error is None or LEAD_FAILURE not in error


def test_unpinned_old_lead_still_fails() -> None:
    health, _ = run(lead_story(pinned=False))
    assert any(LEAD_FAILURE in f for f in health["failures"]), health["failures"]


if __name__ == "__main__":
    test_active_pin_old_lead_is_a_warning_not_a_failure()
    test_unpinned_old_lead_still_fails()
    print("pinned-lead health tests passed")
