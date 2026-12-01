"""Point older stories on a running story at the newest one (editor, 1 Dec 2026).

When a follow-up is published (E Dobbin's 27-month sentence after the earlier
investigation stories), readers and Google still land on the older pages. A
manual article lists the older stories it moves on with

    "updates_stories": ["older-slug", "another-older-slug"]

and every run each listed older page gets one marked line at the top of its
copy linking to the newest follow-up by headline. If several follow-ups list
the same older story, the most recently published wins. Older pages are
rewritten in place, archived or live. Idempotent: the line is stripped and
re-added each run, so removing the field removes the line.

Runs inside generate_pages.main after the pages are written.
"""
from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any

from apply_monthly_latest import COPY_OPEN, raw_manual_records

ROOT = Path(__file__).resolve().parents[1]
LINE_RE = re.compile(r'<p class="rd-story-update"[^>]*>.*?</p>', re.S)


def update_line(slug: str, title: str) -> str:
    return ('<p class="rd-story-update" data-updated-by="' + html.escape(slug) + '">'
            '<strong>Update:</strong> this story has moved on. '
            '<a href="/articles/' + html.escape(slug) + '">' + html.escape(title) + '</a>.</p>')


def plan(records: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
    """older slug -> (newest follow-up slug, its headline)."""
    rows = [r for r in records
            if r.get("updates_stories") and r.get("slug")
            and str(r.get("status") or "published") == "published"
            and r.get("enabled", True) is not False]
    rows.sort(key=lambda r: (str(r.get("first_published_at") or r.get("published_at") or ""), str(r["slug"])))
    out: dict[str, tuple[str, str]] = {}
    for row in rows:  # later rows overwrite earlier ones, so the newest wins
        for old in row["updates_stories"]:
            old = str(old).strip()
            if old and old != row["slug"]:
                out[old] = (str(row["slug"]), str(row.get("title") or row["slug"]))
    return out


def fix_page(page: str, target: tuple[str, str] | None) -> str:
    page = LINE_RE.sub("", page)
    if target and COPY_OPEN in page:
        page = page.replace(COPY_OPEN, COPY_OPEN + update_line(*target), 1)
    return page


def main(root: Path = ROOT, records: list[dict[str, Any]] | None = None) -> dict[str, int]:
    if records is None:
        records = raw_manual_records(root)
    targets = plan(records)
    stats = {"links": len(targets), "pages": 0, "missing_pages": 0}
    for old, target in targets.items():
        path = root / "articles" / f"{old}.html"
        if not path.is_file():
            stats["missing_pages"] += 1
            print(f"Story update: no page for {old}")
            continue
        page = path.read_text(encoding="utf-8")
        fixed = fix_page(page, target)
        if fixed != page:
            path.write_text(fixed, encoding="utf-8")
            stats["pages"] += 1
    print(f"Story update links: {stats}")
    return stats


if __name__ == "__main__":
    main()
