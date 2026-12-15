#!/usr/bin/env python3
"""Images that must never be published again: no recorded source or licence.

On 15 Dec 2026 Copyright Agent (for Alamy) claimed £400 for a Rochdale
Cenotaph photo. It had been uploaded to the cards library by hand, with no
source, and the library treats a photo with no credit as Rochdale Daily's
own. Measured that day: 152 library files had no recorded source and were on
506 of 964 published stories. They were removed and listed, by name and by
content hash, in image_provenance_blocklist.json.

is_blocked() is checked wherever a cards image is judged usable, so the same
picture is refused even if it is uploaded again under another name. Run this
file to check the repository: it fails if a listed file is back in
assets/img/cards/ or a published story points at one.
"""
from __future__ import annotations

import hashlib
import json
import sys
from functools import lru_cache
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BLOCKLIST = REPO_ROOT / "image_provenance_blocklist.json"
CARDS_DIR = REPO_ROOT / "assets/img/cards"
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


@lru_cache(maxsize=1)
def _blocklist() -> tuple[frozenset[str], frozenset[str]]:
    try:
        data = json.loads(BLOCKLIST.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return frozenset(), frozenset()
    rows = [r for r in data.get("images", []) if isinstance(r, dict)]
    names = frozenset(str(r.get("file", "")).lower() for r in rows if r.get("file"))
    hashes = frozenset(str(r.get("sha256", "")).lower() for r in rows if r.get("sha256"))
    return names, hashes


@lru_cache(maxsize=4096)
def _sha256(path: str, size: int, mtime: float) -> str:  # noqa: ARG001 - cache key
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def is_blocked(value) -> bool:
    """True for a path or URL naming a listed image, or a file with its content."""
    text = str(value or "").split("?", 1)[0].replace("\\", "/")
    if not text:
        return False
    names, hashes = _blocklist()
    if text.rsplit("/", 1)[-1].lower() in names:
        return True
    path = Path(text)
    if not path.is_absolute():
        path = REPO_ROOT / text.lstrip("/")
    try:
        if not path.is_file():
            return False
        stat = path.stat()
        return _sha256(str(path), stat.st_size, stat.st_mtime) in hashes
    except OSError:
        return False


def problems(root: Path = REPO_ROOT) -> list[str]:
    found: list[str] = []
    cards = root / "assets/img/cards"
    names, hashes = _blocklist()
    if cards.is_dir():
        for path in sorted(cards.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
                continue
            if path.name.lower() in names:
                found.append(f"listed image is back in the library: {path.relative_to(root)}")
            elif hashlib.sha256(path.read_bytes()).hexdigest() in hashes:
                found.append(f"listed image re-uploaded under another name: {path.relative_to(root)}")
    for feed in ("articles.json", "manual_articles.json"):
        try:
            data = json.loads((root / feed).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        rows = data if isinstance(data, list) else data.get("articles", [])
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            for key in ("image_url", "img"):
                value = str(row.get(key) or "")
                if value and value.split("?", 1)[0].rsplit("/", 1)[-1].lower() in names:
                    found.append(f"{feed}: {row.get('slug') or row.get('id')} uses listed image {value}")
    return found


def purge(root: Path = REPO_ROOT) -> list[str]:
    """Delete listed images (and their social-card crops) from the library.

    A push-race rebuild overlays assets/img/cards from a snapshot taken before
    a deletion reached main, which is how rochdale_cenotaph.jpg came back at
    12:14 on 15 Dec 2026, an hour after it was removed. Run before staging."""
    removed: list[str] = []
    cards = root / "assets/img/cards"
    names, hashes = _blocklist()
    if not cards.is_dir():
        return removed
    for path in sorted(cards.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        if path.name.lower() in names or hashlib.sha256(path.read_bytes()).hexdigest() in hashes:
            for crop in (root / "assets/img/og").glob(f"{path.stem}-??????????-*"):
                crop.unlink()
                removed.append(str(crop.relative_to(root)))
            path.unlink()
            removed.append(str(path.relative_to(root)))
    removed.extend(prune_aliases(root))
    return removed


def prune_aliases(root: Path = REPO_ROOT) -> list[str]:
    """Drop alias image names that match no library file.

    The push-race rebuild overlays aliases.json from its older snapshot as well,
    which put back names of removed images at 13:46 on 15 Dec 2026 and failed
    every Top-story follow-ups run until fixed."""
    path = root / "assets/img/cards/aliases.json"
    cards = root / "assets/img/cards"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, dict):
        return []
    stems = {p.stem for p in cards.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES}
    dropped: list[str] = []
    for key, group in list(data.items()):
        if not isinstance(group, dict) or not isinstance(group.get("images"), list):
            continue
        keep = [name for name in group["images"] if str(name) in stems]
        dropped += [f"aliases.json {key}: {name}" for name in group["images"] if str(name) not in stems]
        if keep:
            group["images"] = keep
        else:
            del data[key]
    if dropped:
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return dropped


def main() -> int:
    if "--purge" in sys.argv[1:]:
        for line in purge():
            print(f"removed {line} (no recorded source)")
        return 0
    found = problems()
    for line in found:
        print(line, file=sys.stderr)
    if found:
        print(f"{len(found)} use(s) of images with no recorded source (image_provenance_blocklist.json)",
              file=sys.stderr)
        return 1
    print("Image provenance check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
