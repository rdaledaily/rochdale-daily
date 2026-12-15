#!/usr/bin/env python3
"""Draw Rochdale Daily's own label cards (police, health, briefing).

These replace stock photos of unknown origin that were used as standing
images (police.jpg, taken_to_hospital.jpg, rochdale-town-hall.jpg). They are
drawn here, so Rochdale Daily owns them outright. Same layout as
incident-card.jpg.
"""
from __future__ import annotations
import sys
from pathlib import Path
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scraper"))
from ensure_article_images import card_font  # noqa: E402

CARDS = {
    "police-card.jpg": ("POLICE", (20, 42, 92), (12, 27, 62)),
    "health-card.jpg": ("HEALTH", (0, 94, 122), (0, 64, 84)),
    "briefing-card.jpg": ("BRIEFING", (38, 38, 38), (18, 18, 18)),
}


def draw(label: str, bg, band, out: Path) -> None:
    W, H = 1200, 675
    im = Image.new("RGB", (W, H), bg)
    d = ImageDraw.Draw(im)
    d.rectangle([0, 578, W, H], fill=band)
    d.rectangle([124, 194, 1076, 202], fill="white")
    size = 150
    while size > 40:
        f = card_font("sans", size)
        spacing = size * 0.3
        widths = [d.textlength(c, font=f) for c in label]
        total = sum(widths) + spacing * (len(label) - 1)
        if total <= 952:
            break
        size -= 4
    x = (W - total) / 2
    for c, w in zip(label, widths):
        d.text((x, 232), c, font=f, fill="white")
        x += w + spacing
    small = card_font("sans", 26)
    brand = "ROCHDALE DAILY"
    sp = 5
    bw = sum(d.textlength(c, font=small) for c in brand) + sp * (len(brand) - 1)
    x = (W - bw) / 2
    for c in brand:
        d.text((x, 610), c, font=small, fill="white")
        x += d.textlength(c, font=small) + sp
    im.save(out, quality=90)


def main() -> int:
    root = Path(__file__).resolve().parents[1] / "assets/img/cards"
    for name, (label, bg, band) in CARDS.items():
        draw(label, bg, band, root / name)
        print("wrote", root / name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
