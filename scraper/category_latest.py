"""Small newest-first feed per category: articles/category-latest/<category>.json.

Read by the "More sport" strip high in each story (assets/js/read-next.js).
1 Dec 2026 (Sarah): the strip showed unrelated kinds of story (a homelessness
story, a breast-screening notice and a planning breach under a Rochdale AFC
story). It now offers only stories in the story's own category. The full
category archive (articles/categories/<category>.json) is ~0.5 MB, too heavy to
fetch on every page view on a phone, so this writes the newest 12 with only
the fields the strip uses.

Written wherever category archives are written (frontpage_pipeline.py and
archive_quality.py), so a story moved to another category leaves the old feed
in the same run.
"""
from __future__ import annotations

import json
import os
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

COUNT = 12
FIELDS = ("slug", "title", "area", "category", "police_matter", "sensitive_story", "image_url", "img",
          "first_published_at", "published_at")


def _stamp(item: dict[str, Any]) -> str:
    return str(item.get("first_published_at") or item.get("published_at") or "")


def build(articles: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    from frontpage_source_quality import exclusion_reason
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in articles:
        if not isinstance(item, dict) or not item.get("slug"):
            continue
        if str(item.get("status") or "published").lower() != "published":
            continue
        if any(item.get(key) for key in ("draft", "hidden", "requires_approval", "noindex", "sponsored", "briefing_slot",
                                         "frontpage_source_quality_reason")):
            continue
        if exclusion_reason(item):
            continue
        if item.get("event_start_at") or str(item.get("category") or "").lower() == "events":
            continue
        category = str(item.get("category") or "").strip().lower()
        if category.isalpha():
            groups[category].append(item)
    out = {}
    for category, items in groups.items():
        items.sort(key=_stamp, reverse=True)
        out[category] = [
            {field: item.get(field) for field in FIELDS if item.get(field) not in (None, "")}
            for item in items[:COUNT]
        ]
    return out


def write(root: Path, articles: Iterable[dict[str, Any]], generated_at: str) -> None:
    directory = Path(root) / os.getenv("CATEGORY_LATEST_DIR", "articles/category-latest")
    directory.mkdir(parents=True, exist_ok=True)
    built = build(articles)
    for category, items in built.items():
        path = directory / f"{category}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"generated_at": generated_at, "category": category, "articles": items},
                                  ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    # A category with no stories left must not keep offering old ones.
    for path in directory.glob("*.json"):
        if path.stem not in built:
            path.unlink()
