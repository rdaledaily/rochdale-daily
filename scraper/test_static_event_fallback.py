"""The crawlable event grid must contain only working, approved listings."""
from datetime import datetime, timezone
from unittest.mock import patch

import update_homepage_static_latest as homepage


def test_static_events():
    now = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)
    grid = '<div class="events-grid" id="events-grid"></div>'
    event = dict(title="Fair & <crafts>", slug="fair", category="events", source_kind="event",
                 status="published", event_start_at="2026-12-19T11:00:00Z")
    rows = [event, event, dict(event, slug="missing"), dict(event, slug="private", hidden=True),
            dict(event, slug="later", event_start_at="2027-01-02T12:00:00Z"),
            dict(event, slug="past", event_start_at="2026-12-15T12:00:00Z")]
    with patch.object(homepage, "article_page_exists", side_effect=lambda slug: slug != "missing"):
        rendered = homepage.event_fallback(grid, rows, now)
        assert rendered.count("<article ") == 1
        assert '/articles/fair"' in rendered and "Fair &amp; &lt;crafts&gt;" in rendered
        assert homepage.event_fallback(rendered, rows, now) == rendered
        assert "<article " not in homepage.event_fallback(rendered, [], now)
