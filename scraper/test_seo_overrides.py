#!/usr/bin/env python3
"""seo_overrides.json sets a story's search title and snippet, within limits.

Run:  PYTHONPATH=scraper python scraper/test_seo_overrides.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
ROOT = Path(__file__).resolve().parent.parent

data = json.loads((ROOT / "seo_overrides.json").read_text(encoding="utf-8"))
for slug, row in data["overrides"].items():
    assert set(row) <= {"seo_title", "meta_description"}, slug
    assert len(row.get("seo_title", "")) <= 60, f"{slug}: seo_title over 60"
    assert len(row.get("meta_description", "")) <= 155, f"{slug}: meta_description over 155"

import generate_pages as gp  # noqa: E402

gp._SEO_OVERRIDES = {"a-story": {"seo_title": "Short search title", "meta_description": "A snippet."}}
out = gp.apply_seo_override({"slug": "a-story", "title": "Headline", "excerpt": "Old"})
assert out["seo_title"] == "Short search title" and out["title"] == "Headline"
assert gp.meta_description(out) == "A snippet."
assert gp.apply_seo_override({"slug": "other"}) == {"slug": "other"}
print("OK")
