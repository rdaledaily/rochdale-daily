"""9 Dec 2026: a frontpage_position pin pushed the recent story out of the top three.

Live shape that failed every fast-lane run from 8 Dec ~18:00: two stale editor
pins (power cuts, school lockdown), a stale pin with frontpage_position 2
(Amazon Prime documentary) and a story published three hours earlier at slot 4.
The top-three guarantee put the recent story at slot 3, then the positioned pin
was placed at slot 2 and pushed it to slot 4, so the health check failed and
nothing was committed.
"""
from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from enforce_frontpage_freshness import arrange_top_stories

NOW = datetime(2026, 12, 9, 6, 14, tzinfo=timezone.utc)


def story(slug: str, hours_old: float, *, pin_hours: float | None = None, position: int | None = None) -> dict:
    article = {
        "id": slug,
        "slug": slug,
        "category": "news",
        "first_published_at": (NOW - timedelta(hours=hours_old)).isoformat().replace("+00:00", "Z"),
    }
    if pin_hours is not None:
        article["featured"] = True
        article["frontpage_until"] = (NOW + timedelta(hours=pin_hours)).isoformat().replace("+00:00", "Z")
    if position is not None:
        article["frontpage_position"] = position
    return article


def slugs(articles: list[dict]) -> list[str]:
    return [a["slug"] for a in articles]


class PositionedPinKeepsFreshTopThree(unittest.TestCase):
    def test_live_shape_from_9_december(self) -> None:
        ordered = [
            story("power-cut", 32, pin_hours=15),
            story("school-lockdown", 44, pin_hours=34),
            story("amazon-documentary", 176, pin_hours=18, position=2),
            story("falcon-webcam", 2.5),
            story("santa", 14),
        ]
        result = arrange_top_stories(ordered, [], NOW)
        self.assertIn("falcon-webcam", slugs(result)[:3])
        self.assertEqual(slugs(result)[1], "amazon-documentary")  # editor slot kept
        self.assertEqual(slugs(result)[0], "power-cut")

    def test_fresh_story_avoids_slot_claimed_by_position_three(self) -> None:
        ordered = [
            story("pin-a", 40, pin_hours=5),
            story("pin-b", 40, pin_hours=5),
            story("pin-pos-3", 40, pin_hours=5, position=3),
            story("fresh", 1),
        ]
        result = arrange_top_stories(ordered, [], NOW)
        self.assertIn("fresh", slugs(result)[:3])
        self.assertEqual(slugs(result)[2], "pin-pos-3")

    def test_three_explicit_editor_positions_are_left_alone(self) -> None:
        ordered = [
            story("p1", 40, pin_hours=5, position=1),
            story("p2", 40, pin_hours=5, position=2),
            story("p3", 40, pin_hours=5, position=3),
            story("fresh", 1),
        ]
        result = arrange_top_stories(ordered, [], NOW)
        self.assertEqual(slugs(result)[:3], ["p1", "p2", "p3"])

    def test_expired_position_pin_does_not_hold_a_slot(self) -> None:
        ordered = [
            story("old-a", 40),
            story("expired-pin", 40, pin_hours=-1, position=2),
            story("old-b", 40),
            story("fresh", 1),
        ]
        result = arrange_top_stories(ordered, [], NOW)
        self.assertIn("fresh", slugs(result)[:3])


if __name__ == "__main__":
    unittest.main()
