#!/usr/bin/env python3
"""Write express.json at Cloudflare Pages deploy time.

Run as the Pages build command, so it sees exactly the commit being deployed.
A manual article whose JSON is newer than the built site (or which has no
built page yet) is listed here, and the Pages Functions serve it at once:
functions/_middleware.js rewrites the article page from the record, and
functions/articles/frontpage.json.js puts it on the front page. The full
publish run catches up behind it and the entry drops out of this file.

Why: on 11 Dec 2026 a breaking story waited 40 minutes for the full rebuild.
Cloudflare deploys a push in about 15 seconds; this makes that the wait.

Standard library only. Never fails the deploy: any error writes an empty file.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WINDOW_DAYS = 7
MAX_ITEMS = 40
FIELDS = (
    "id", "slug", "title", "excerpt", "body", "area", "category", "byline",
    "published_at", "first_published_at", "last_updated_at", "image_url", "img",
    "image_alt", "image_credit", "featured", "frontpage_until", "breaking_news",
    "police_matter", "source_name", "right_to_reply",
)


def parse(value) -> datetime | None:
    try:
        text = str(value or "").strip().replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


PLAIN_TEMPLATE_KEYS = ("live_updates", "gallery", "corrections", "is_ongoing", "local_impact")


def built_index() -> dict[str, datetime | None]:
    try:
        data = json.loads((ROOT / "articles.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = data if isinstance(data, list) else (data.get("articles") or [])
    out: dict[str, datetime | None] = {}
    for row in rows:
        if isinstance(row, dict) and row.get("slug"):
            out[str(row["slug"])] = parse(row.get("last_updated_at") or row.get("published_at"))
            if not any(row.get(key) for key in PLAIN_TEMPLATE_KEYS):
                PLAIN.append(str(row["slug"]))
    return out


PLAIN: list[str] = []


def records():
    for path in sorted((ROOT / "manual_articles.d").rglob("*.json")):
        if "paid-readers" in path.parts:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for row in data if isinstance(data, list) else [data]:
            if isinstance(row, dict):
                yield row


def build(now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    built = built_index()
    items = []
    template = ""
    import email_hold  # editor's rule, 15 Dec 2026: news@ emails wait for approval
    email_slugs = email_hold.email_sourced_slugs(ROOT)
    for row in records():
        if row.get("draft") or email_hold.is_held(row, email_slugs):
            continue
        slug = str(row.get("slug") or "").strip()
        if not slug or not row.get("title") or not str(row.get("body") or "").strip():
            continue
        if row.get("status", "published") != "published" or row.get("enabled") is False:
            continue
        published = parse(row.get("published_at"))
        updated = parse(row.get("last_updated_at")) or published
        if not published or published > now + timedelta(minutes=2) or not updated:
            continue
        if updated < now - timedelta(days=WINDOW_DAYS):
            continue
        page = ROOT / "articles" / f"{slug}.html"
        built_at = built.get(slug)
        if page.exists() and slug in built and built_at and updated <= built_at:
            continue
        items.append({key: row[key] for key in FIELDS if key in row})
    items.sort(key=lambda r: str(r.get("last_updated_at") or r.get("published_at") or ""), reverse=True)
    for slug in PLAIN:
        if (ROOT / "articles" / f"{slug}.html").exists():
            template = slug
            break
    return {"generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "template": template, "items": items[:MAX_ITEMS]}


def main() -> int:
    target = ROOT / "express.json"
    try:
        payload = build()
    except Exception as err:  # never block a deploy
        print(f"express: failed ({err}); writing an empty list", file=sys.stderr)
        payload = {"generated_at": "", "template": "", "items": []}
    target.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"express: {len(payload['items'])} item(s) ahead of the built site")
    return 0


if __name__ == "__main__":
    sys.exit(main())
