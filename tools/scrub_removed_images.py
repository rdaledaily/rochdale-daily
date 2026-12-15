#!/usr/bin/env python3
"""Point served pages away from images listed in image_provenance_blocklist.json.

Archived article pages are no longer rebuilt, so their hero, social-card and
related-story pictures keep naming a removed file. This rewrites those
references in built output only (HTML, JSON feeds, XML), never in reports:
police pictures become the police card, health pictures the health card, and
anything else Rochdale Daily's own place card. Pipeline copies of Commons
photos (replaced_by_identical_commons_photo) become the identical Commons file. Social-card crops
(assets/img/og/<name>-<hash>-<size>.jpg) are swapped for the same size of the
replacement. Safe to run again; it changes nothing once nothing points at a
listed image.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POLICE = {"police.jpg", "greater_manchester_police.jpg", "police_appeal.jpg", "seized_by_police.jpg", "murder.jpg",
          "investigation.jpg", "assault.jpg", "grooming_gang.jpg", "bail.jpg", "burglary.jpg", "theft.jpg",
          "weapons.jpg", "suspect_in_custody.jpg", "gmp.jpg", "police-helicopter-rochdale.jpg"}
HEALTH = {"taken_to_hospital.jpg", "medical_treatment.jpg", "rochdale_urgent_treatment_centre.jpg",
          "hospitalisation.jpg", "pennine_acute_trust.jpg", "poisoned.jpg"}
PLACE = "86868628f2b0-place-generated-card.jpg"
SKIP_DIRS = {".git", "scraper", "tests", "tools", "reports", "docs", "node_modules", "workers", "functions"}
SKIP_FILES = {"image_provenance_blocklist.json", "archive_quality_reviews.json"}


COMMONS: dict[str, str] = {}


def replacement(name: str) -> str:
    low = name.lower()
    if low in COMMONS:
        return COMMONS[low]
    if low in POLICE:
        return "police-card.jpg"
    if low in HEALTH:
        return "health-card.jpg"
    return PLACE


def og_name(card: str, size: str) -> str | None:
    stem = card.rsplit(".", 1)[0]
    found = sorted((ROOT / "assets/img/og").glob(f"{stem}-??????????-{size}.jpg"))
    if not found:
        # Make the replacement's crops the way page rendering does.
        sys.path.insert(0, str(ROOT / "scraper"))
        import og_images
        og_images.variants("assets/img/cards/" + card, ROOT, create=True)
        found = sorted((ROOT / "assets/img/og").glob(f"{stem}-??????????-{size}.jpg"))
    return found[0].name if found else None


def main() -> int:
    data = json.loads((ROOT / "image_provenance_blocklist.json").read_text(encoding="utf-8"))
    commons = {k.lower(): v for k, v in (data.get("replaced_by_identical_commons_photo") or {}).items()}
    names = sorted({row["file"] for row in data["images"]} | set(data.get("replaced_by_identical_commons_photo") or {}),
                   key=len, reverse=True)
    COMMONS.update(commons)
    alt = "|".join(re.escape(n) for n in names)
    card_re = re.compile(r"assets/img/cards/(" + alt + r")(?=[\"'\s?#)<>\\&]|$)", re.I)
    stems = "|".join(re.escape(n.rsplit(".", 1)[0]) for n in names)
    og_re = re.compile(r"assets/img/og/(" + stems + r")-[0-9a-f]{10}-(\d+x\d+)\.jpg", re.I)
    by_stem = {n.rsplit(".", 1)[0].lower(): n for n in names}
    changed = 0
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in {".html", ".json", ".xml"}:
            continue
        rel = path.relative_to(ROOT)
        if rel.parts[0] in SKIP_DIRS or path.name in SKIP_FILES or path.name.endswith("_report.json"):
            continue
        text = path.read_text(encoding="utf-8", errors="surrogateescape")
        new = card_re.sub(lambda m: "assets/img/cards/" + replacement(m.group(1)), text)

        def og_sub(m: re.Match) -> str:
            card = replacement(by_stem.get(m.group(1).lower(), m.group(1)))
            name = og_name(card, m.group(2))
            return f"assets/img/og/{name}" if name else "assets/img/cards/" + card

        new = og_re.sub(og_sub, new)
        if new != text:
            path.write_text(new, encoding="utf-8", errors="surrogateescape")
            changed += 1
    print(f"{changed} served file(s) repointed away from removed images")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
