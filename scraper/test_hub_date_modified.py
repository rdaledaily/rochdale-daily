#!/usr/bin/env python3
"""Section and topic hubs carry dateModified taken from their newest story.

Run:  PYTHONPATH=scraper python scraper/test_hub_date_modified.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import generate_category_pages as g  # noqa: E402
import internal_links as il  # noqa: E402

stories = [
    {"slug": "old", "title": "Old", "published_at": "2026-11-01T09:00:00Z"},
    {"slug": "new", "title": "New", "published_at": "2026-11-20T09:00:00Z", "last_updated_at": "2026-11-28T12:30:00Z"},
]
assert g.hub_date_modified(stories) == "2026-11-28T12:30:00Z"
assert g.hub_date_modified([]) == ""
graph = json.loads(g.collection_json_ld("crime", stories, "https://rochdaledaily.co.uk/news/crime"))
assert graph["dateModified"] == "2026-11-28T12:30:00Z"
assert "dateModified" not in json.loads(g.collection_json_ld("crime", [], "x"))

hub = {"slug": "rochdale-afc", "name": "Rochdale AFC", "kind": "topic"}
tag = il.topic_json_ld(hub, [{"slug": "a", "title": "A </script>", "published_at": "2026-12-01T10:00:00Z"}])
assert tag.startswith('<script type="application/ld+json">') and tag.count("</script>") == 1
body = json.loads(tag[len('<script type="application/ld+json">'):-len("</script>")])
assert body["@type"] == "CollectionPage" and body["dateModified"] == "2026-12-01T10:00:00Z"
assert "dateModified" not in json.loads(il.topic_json_ld(hub, [])[35:-9])
print("OK")
