#!/usr/bin/env python3
"""Images with no recorded source stay out (image_provenance.py, 15 Dec 2026)."""
from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path

from PIL import Image

import image_provenance as ip


def run() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cards = root / "assets/img/cards"
        og = root / "assets/img/og"
        cards.mkdir(parents=True)
        og.mkdir(parents=True)
        Image.new("RGB", (640, 480), "navy").save(cards / "stock.jpg")
        Image.new("RGB", (640, 480), "green").save(cards / "fine.jpg")
        data = (cards / "stock.jpg").read_bytes()
        (cards / "renamed.jpg").write_bytes(data)
        (og / "stock-0123456789-1200x675.jpg").write_bytes(b"x")
        (root / "image_provenance_blocklist.json").write_text(json.dumps({"images": [
            {"file": "stock.jpg", "sha256": hashlib.sha256(data).hexdigest()}]}))
        (root / "articles.json").write_text(json.dumps([{"slug": "a", "image_url": "assets/img/cards/stock.jpg"}]))

        ip.BLOCKLIST = root / "image_provenance_blocklist.json"
        ip.REPO_ROOT = root
        ip._blocklist.cache_clear()

        assert ip.is_blocked("assets/img/cards/stock.jpg")
        assert ip.is_blocked("https://rochdaledaily.co.uk/assets/img/cards/STOCK.jpg?v=2")
        assert ip.is_blocked(cards / "renamed.jpg"), "same picture under another name"
        assert not ip.is_blocked(cards / "fine.jpg")

        found = ip.problems(root)
        assert any("back in the library" in f for f in found)
        assert any("another name" in f for f in found)
        assert any("articles.json: a uses listed image" in f for f in found)

        (cards / "aliases.json").write_text(json.dumps({
            "team": {"keywords": ["x"], "images": ["stock", "fine"]},
            "gone": {"keywords": ["y"], "images": ["stock"]}}))
        removed = ip.purge(root)
        aliases = json.loads((cards / "aliases.json").read_text())
        assert aliases == {"team": {"keywords": ["x"], "images": ["fine"]}}, aliases
        assert not (cards / "stock.jpg").exists() and not (cards / "renamed.jpg").exists()
        assert not (og / "stock-0123456789-1200x675.jpg").exists()
        assert (cards / "fine.jpg").exists()
        assert len(removed) == 5, removed
    print("image provenance tests passed")


if __name__ == "__main__":
    run()
