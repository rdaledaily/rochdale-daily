#!/usr/bin/env python3
"""Reader sections such as "Older Rochdale" (editor, 29 Nov 2026).

A manual event or article tagged "sections": ["older-rochdale"] keeps the tag
through normalisation and gets a hub at /news/older-rochdale.html.
Run: PYTHONPATH=scraper python scraper/test_reader_sections.py
"""
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import generate_category_pages as g  # noqa: E402
import manual_events as me  # noqa: E402
from reader_sections import clean_sections  # noqa: E402

assert clean_sections(["Older Rochdale", "older-rochdale", "made-up"]) == ["older-rochdale"]
assert clean_sections("older-rochdale") == ["older-rochdale"]
assert clean_sections(None) == []

now = datetime(2026, 11, 29, 22, 0, tzinfo=timezone.utc)
record = me._normalise({"title": "Walk, talk and lunch", "event_start_at": "2026-12-04T10:00:00Z",
                        "sections": ["older-rochdale", "nonsense"]}, now)
assert record["sections"] == ["older-rochdale"], record.get("sections")
untagged = me._normalise({"title": "Carols", "event_start_at": "2026-12-04T10:00:00Z"}, now)
assert "sections" not in untagged

with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    rows = [dict(record, status="published"), dict(untagged, status="published")]
    (tmp / "articles.json").write_text(json.dumps(rows), encoding="utf-8")
    g.ARTICLES_PATH, g.OUTPUT_DIR = tmp / "articles.json", tmp / "news"
    g.main()
    hub = (tmp / "news" / "older-rochdale.html").read_text(encoding="utf-8")
    assert "<h1>Older Rochdale</h1>" in hub and "Walk, talk and lunch" in hub and "Carols" not in hub
    assert "/news/older-rochdale.html" in (tmp / "news" / "index.html").read_text(encoding="utf-8")
print("Reader sections: Older Rochdale hub built from tagged records only.")
