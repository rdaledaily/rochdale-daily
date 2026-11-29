"""Point every older monthly-figures story at the newest one (editor, 29 Nov 2026).

"When a new update is posted, update the older article with 'see the latest
figures here'." A manual article joins a monthly run by carrying
"monthly_report": "<key>" (e.g. "nhs-ae-four-hour"). Every run, for each key,
the newest published story is found and every OLDER story's page gets one
marked line at the top of its copy linking to it. The newest page carries no
such line. Older pages are rewritten in place, archived or live, so a page
that has left the live feed still points readers on.

Linking between the months themselves (so none is an orphan) is the series
box: monthly stories also carry "series" (story_series.json).

Runs inside generate_pages.main after the pages are written. Idempotent.
"""
from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
LINE_RE = re.compile(r'<p class="rd-latest-figures"[^>]*>.*?</p>', re.S)
COPY_OPEN = '<div class="article-copy">'


def latest_line(key: str, slug: str) -> str:
    return ('<p class="rd-latest-figures" data-monthly-report="' + html.escape(key) + '">'
            '<strong>Newer figures have been published.</strong> '
            '<a href="/articles/' + html.escape(slug) + '.html">See the latest figures here</a>.</p>')


def plan(records: list[dict[str, Any]]) -> dict[str, str | None]:
    """slug -> newest slug in its run (None for the newest itself)."""
    runs: dict[str, list[dict[str, Any]]] = {}
    for row in records:
        key = str(row.get("monthly_report") or "").strip()
        if not key or str(row.get("status") or "published") != "published" or not row.get("slug"):
            continue
        runs.setdefault(key, []).append(row)
    out: dict[str, str | None] = {}
    for key, rows in runs.items():
        rows.sort(key=lambda r: (str(r.get("first_published_at") or r.get("published_at") or ""), str(r["slug"])))
        newest = rows[-1]["slug"]
        for row in rows:
            out[row["slug"]] = None if row["slug"] == newest else newest
        out["__key__" + key] = key
    return out


def raw_manual_records(root: Path) -> list[dict[str, Any]]:
    """Read the editor's files directly: the manual-article loader keeps only
    the fields the feed uses, so monthly_report does not survive it."""
    import json
    rows: list[dict[str, Any]] = []
    for path in sorted((root / "manual_articles.d").glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rows.extend(data if isinstance(data, list) else [data])
    try:
        data = json.loads((root / "manual_articles.json").read_text(encoding="utf-8"))
        rows.extend(data if isinstance(data, list) else data.get("articles", []))
    except (OSError, ValueError, AttributeError):
        pass
    return [r for r in rows if isinstance(r, dict)]


def fix_page(page: str, key: str, newest: str | None) -> str:
    page = LINE_RE.sub("", page)
    if newest and COPY_OPEN in page:
        page = page.replace(COPY_OPEN, COPY_OPEN + latest_line(key, newest), 1)
    return page


def main(root: Path = ROOT, records: list[dict[str, Any]] | None = None) -> dict[str, int]:
    if records is None:
        records = raw_manual_records(root)
    keys = {str(r.get("slug")): str(r.get("monthly_report") or "") for r in records if r.get("monthly_report")}
    targets = plan(records)
    stats = {"runs": sum(1 for k in targets if k.startswith("__key__")), "pages": 0, "missing_pages": 0}
    for slug, newest in targets.items():
        if slug.startswith("__key__"):
            continue
        path = root / "articles" / f"{slug}.html"
        if not path.is_file():
            stats["missing_pages"] += 1
            continue
        page = path.read_text(encoding="utf-8")
        fixed = fix_page(page, keys[slug], newest)
        if fixed != page:
            path.write_text(fixed, encoding="utf-8")
            stats["pages"] += 1
    print(f"Monthly latest-figures links: {stats}")
    return stats


if __name__ == "__main__":
    main()
