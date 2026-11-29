#!/usr/bin/env python3
"""The editor's chosen lead (editor_lead.json) takes position 1 at the edge,
and the homepage keeps the edge's order (29 Nov 2026).
Run: PYTHONPATH=scraper python scraper/test_editor_lead.py
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
js = (ROOT / "functions" / "articles" / "frontpage.json.js").read_text(encoding="utf-8")
assert "loadEditorLead" in js and "/editor_lead.json" in js
html = (ROOT / "index.html").read_text(encoding="utf-8")
# Rank is compared before pins when both stories carry one.
assert html.index("if (aRank !== 9999 && bRank !== 9999) return aRank - bRank;") < html.index("if (Boolean(a.pinned) !== Boolean(b.pinned))")
lead = json.loads((ROOT / "editor_lead.json").read_text(encoding="utf-8"))
assert lead.get("slug") and lead.get("until")
print("Editor lead wired at the edge and respected on the homepage.")
