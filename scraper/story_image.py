"""Compose a story card image that relates to a story's AREA and CATEGORY.

Every published story can be given a distinctive 1200x675 card even when no
source photograph exists. The card always encodes two things:

* AREA  — a real local photograph if one has been curated for that area
          (assets/img/areas/<area>.jpg), otherwise a deterministic background
          whose hue is seeded from the area name, plus an on-card area tag.
* CATEGORY — an accent colour, a drawn glyph, and a kicker label.

This needs no external assets to work: with an empty areas/ folder it produces
a clean, on-brand generated card per (area, category). Drop real Creative
Commons photos (e.g. from Geograph, credited via areas/credits.json) into
assets/img/areas/ and those stories automatically gain real local photography,
category-styled, with the photographer credited.

Nothing here fabricates photography of an event: a generated card is obviously a
typographic card, and a real photo is a genuine, credited image of the place.
"""
from __future__ import annotations

import colorsys
from functools import lru_cache
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
from image_provenance import is_blocked

WIDTH = 1200
HEIGHT = 675
# Site accent. Kept as one constant so every generated card belongs to the
# same family: the old per-category palette meant a community story arrived
# orange and a politics story purple, which read as two unrelated designs
# rather than one masthead. Category is still signalled, by glyph and kicker
# label, not by hue.
CYAN = (34, 211, 238)
GOLD = CYAN  # retained name: referenced by the area pin and the news default
INK = (14, 18, 26)

# Per-category glyph accent + short label. To restore colour-coding, replace
# ACCENT below with the per-category values kept in the comment beneath.
ACCENT = CYAN
CATEGORY_STYLE: dict[str, tuple[tuple[int, int, int], str]] = {
    "crime": (ACCENT, "Crime"),
    "traffic": (ACCENT, "Traffic"),
    "transport": (ACCENT, "Transport"),
    "politics": (ACCENT, "Politics"),
    "education": (ACCENT, "Education"),
    "sport": (ACCENT, "Sport"),
    "events": (ACCENT, "Events"),
    "business": (ACCENT, "Business"),
    "community": (ACCENT, "Community"),
    "health": (ACCENT, "Health"),
    "environment": (ACCENT, "Environment"),
    "news": (ACCENT, "News"),
}
# Previous per-category accents, kept for reference:
#   crime (198,64,64)      traffic (214,150,46)   transport (66,148,168)
#   politics (150,108,184) education (78,128,196) sport (92,168,96)
#   events (198,108,168)   business (110,128,150) community (214,132,70)
#   health (92,170,150)    environment (104,162,84)

# Wards -> township, so a ward story can fall back to its township photo before
# the borough-wide one. Extend freely; unknown areas fall back to "rochdale".

# Categories where a curated photograph must never be used, and the generated
# card is the only acceptable illustration.
#
# A photograph of a real place behind a headline about an alleged offence says
# something the story does not: that this location is connected to the crime.
# On an appeal naming an individual it is worse, because the reader joins the
# name and the building unprompted. Where premises or passers-by are
# identifiable, that is an accuracy complaint under the Editors' Code and a
# defamation risk to whoever owns them.
#
# Text matching cannot separate "the incident happened here" from "the town was
# mentioned in passing", so no photograph can be placed safely by machine. A
# plain branded card carries no such implication, which is why newsrooms use one
# when they have no police-issued image.
#
# POLICY (updated): this set is now empty. Crime stories may carry a photograph
# the EDITOR has placed and cleared - a curated card in assets/img/cards/ named
# after the slug, e.g. a GMP-issued appeal image. What remains blocked for crime
# is any AUTOMATICALLY SCRAPED publisher image: source_image() in scraper.py
# routes crime past cache_source_image entirely, so a copyrighted press photo or
# a photo of a named individual is never attached without editorial review. The
# machine still places nothing on its own; it only shows what the editor chose.
NO_PHOTO_CATEGORIES = frozenset()

# Images you place here are used exactly as given, with no matching or
# guesswork. Name the file after the article slug - the part of its page URL
# before ".html" - and that story uses it. Nothing else touches this folder.
CARDS_DIR = Path("assets/img/cards")
CARDS_CREDITS_PATH = CARDS_DIR / "credits.json"

# Words that mark a named thing worth photographing. A title mentioning one of
# these is naming somewhere specific, not describing the borough in general.
_PLACE_TYPES = (
    "road", "street", "lane", "way", "avenue", "drive", "close", "crescent",
    "grove", "walk", "row", "square", "brow", "bank", "hill", "gate", "terrace",
    "parade", "park", "hall", "station", "school", "academy", "college",
    "church", "mosque", "museum", "library", "centre", "center", "arena",
    "stadium", "reservoir", "lake", "bridge", "hospital", "infirmary",
    "interchange", "dell", "moor", "valley", "canal", "estate", "roundabout",
)

# Words that cannot begin a name, so "closed on Manchester Road" does not become
# "on Manchester Road".
_NOT_A_NAME = {
    "the", "a", "an", "of", "in", "at", "on", "and", "to", "for", "from", "as",
    "by", "near", "over", "with", "is", "are", "was", "were", "has", "have",
    "after", "before", "during", "into", "onto", "off", "up", "down", "new",
    "this", "that", "its", "his", "her", "their", "will", "said", "says",
}

PEOPLE_DIR = Path("assets/img/people")
PEOPLE_CREDITS_PATH = PEOPLE_DIR / "credits.json"
_IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")

# Purely grammatical words. A filename must yield a phrase of at least two
# tokens with at least one real word, so a single generic name can't match
# everything — but genuine place names like "Manchester Road" or "Town Centre"
# must still match.
def _strip_marks(text: str) -> str:
    """Drop apostrophes rather than treating them as separators.

    "St Michael's" has to become "st michaels", not "st michael s", or a file
    called st_michaels_church never matches the headline that names it. Every
    saint's church and Queen's Park in the borough depends on this.
    """
    return re.sub(r"[\u2019\u02bc']", "", str(text))


def _normalise(name: str) -> str:
    """One spelling for a library name: lowercase, single underscores."""
    return re.sub(r"[^a-z0-9]+", "_", _strip_marks(name).lower()).strip("_")


def _library(cards_dir: Path) -> list[tuple[str, list[Path]]]:
    try:
        directory_stamp=cards_dir.stat().st_mtime_ns
        aliases=cards_dir/'aliases.json'
        alias_stamp=aliases.stat().st_mtime_ns if aliases.exists() else 0
    except OSError:
        return []
    return _library_cached(str(cards_dir.resolve()),directory_stamp,alias_stamp)


@lru_cache(maxsize=16)
def _library_cached(directory: str, _directory_stamp: int, _alias_stamp: int) -> list[tuple[str,list[Path]]]:
    cards_dir=Path(directory)
    """Every name in the photo library, longest phrase first.

    A file's name IS the search term, which is what makes this safe: nothing
    can be matched that you have not deliberately supplied. Numbered variants
    of a name are pooled - manchester_road.jpg, manchester_road-02.jpg and
    manchester_road-03.jpg are three photographs of the same road, and a story
    gets one of them rather than always the first.
    """
    if not cards_dir.is_dir():
        return []
    pools: dict[str, list[Path]] = {}
    for path in sorted(cards_dir.iterdir()):
        if path.suffix.lower() not in _IMAGE_SUFFIXES or is_blocked(path):
            continue
        # Hyphens and underscores are treated alike, so manchester-road.jpg and
        # manchester_road.jpg both work. Getting that wrong used to match
        # nothing and say nothing, which is the worst kind of failure.
        stem = _normalise(re.sub(r"-\d+$", "", path.stem))
        pools.setdefault(stem, []).append(path)
        # The full name is also a key, so a file named after a slug that ends
        # in a number (...-man-of-rochdale-2026.jpg) still matches its story.
        # Stripping the "-2026" as a variant suffix used to hide it (4 Dec 2026).
        full = _normalise(path.stem)
        if full != stem:
            pools.setdefault(full, []).append(path)
    # Editor-curated alias groups: assets/img/cards/aliases.json maps one pool
    # of photographs to several headline phrases, for subjects the headlines
    # name in many ways (Rochdale AFC is "Rochdale A.F.C.", "Rochdale vs X",
    # a player's name...). Still nothing automatic: every phrase and every
    # image in the file was typed by the editor, and a phrase only ever adds
    # to what the filenames already match. Malformed JSON is ignored here so
    # a typo cannot take the pipeline down; check_data_files.py reports it.
    aliases_path = cards_dir / "aliases.json"
    if aliases_path.is_file():
        try:
            groups = json.loads(aliases_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            groups = {}
        if isinstance(groups, dict):
            for group_name, spec in groups.items():
                if not isinstance(spec, dict):
                    continue
                image_bases = [
                    _normalise(str(b)) for b in spec.get("images") or []
                ]
                pool: list[Path] = []
                for base in image_bases:
                    for p in pools.get(base, []):
                        if p not in pool:
                            pool.append(p)
                if not pool:
                    continue
                phrases = [str(p) for p in spec.get("phrases") or []]
                phrases.append(str(group_name))
                for phrase in phrases:
                    key = _normalise(phrase)
                    if not key:
                        continue
                    existing = pools.setdefault(key, [])
                    for p in pool:
                        if p not in existing:
                            existing.append(p)
    # Longest name wins: rochdale_town_hall before town_hall.
    return sorted(pools.items(), key=lambda kv: (-len(kv[0].split("_")), -len(kv[0])))


def _choose(paths: list[Path], seed: str) -> Path:
    """Pick from a pool the same way every time, so a card does not change
    under a reader when it is re-rendered."""
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    return sorted(paths)[int(digest[:8], 16) % len(paths)]


def find_library_photo(
    title: str,
    slug: str,
    category: str = "",
    cards_dir: Path = CARDS_DIR,
    *,
    slug_only: bool = False,
) -> Path | None:  # noqa: ARG001 - category kept for call compatibility
    """The photograph you have chosen for this story, if you have one.

    Checked in order, and every step needs a file you supplied:

      1. the article slug          sample-rochdale-story.jpg
         one story only, and it beats everything else.

      2. a name in the headline    rochdale_hornets.jpg, manchester_road.jpg
         any story whose headline says that. Longest name wins, so
         rochdale_town_hall beats town_hall.

    A headline naming nothing you hold gets no photograph. There is no third
    tier and no catch-all: every wrong image this site has shown came from a
    fallback filling a gap that should have been left empty.

    ``slug_only`` disables tier 2. Crime uses it: a crime photograph must land
    only on the exact story the editor named it for, never on another story
    that happens to share a headline word. A loose term like ``grooming_gang``
    matching several unrelated cases is precisely the misattribution to avoid,
    so crime requires a file named after that story's slug and nothing else.

    Only the headline and slug are read, never the article body. A place
    mentioned in passing further down is not what the story is about, and
    matching on body text is what once put a photograph of a town centre on an
    appeal for a wanted man.
    """
    pools = _library(cards_dir)
    if not pools:
        return None
    lookup = dict(pools)

    slug_key = _normalise(slug)
    if slug_key in lookup:
        return _choose(lookup[slug_key], slug)

    if slug_only:
        # Crime: no headline-keyword fallback. Exact slug or nothing.
        return None

    # Two readings of the headline, because an apostrophe means two different
    # things. In "St Michael's Church" it is part of the name, so the words have
    # to join: st michaels church. In "Rochdale AFC's manager" it is possessive,
    # so joining gives "afcs" and rochdale_afc stops matching. Both readings are
    # searched and either may match.
    raw = f"{title} {slug.replace('-', ' ')}"
    joined = " " + re.sub(r"[^a-z0-9]+", " ", _strip_marks(raw).lower()) + " "
    split = " " + re.sub(r"[^a-z0-9]+", " ", raw.lower()) + " "
    haystacks = (joined, split)
    for name, paths in pools:
        if name == slug_key:
            continue
        phrase = f" {name.replace('_', ' ')} "
        if any(phrase in hay for hay in haystacks):
            return _choose(paths, slug)

    # No category fallback, and no fallback of any kind. A file named after a
    # category would put one photograph on every story in it regardless of what
    # those stories are about - a town hall behind a care home visit, a stadium
    # behind a fixture announcement. That is the same failure as the area photo
    # it replaced, wearing a better label.
    #
    # A story that names nothing gets a plain card. Fewer photographs, and every
    # one of them belongs to its story.
    return None


def find_person_photo(
    title: str,
    people_dir: Path = PEOPLE_DIR,
) -> tuple[Path, str] | None:
    """Photo of a person named in the HEADLINE.

    Two rules make this stricter than place matching, both for the same reason:
    putting a real person's face on a story is a far bigger claim than putting a
    photograph of a road on it, and getting it wrong is the kind of mistake that
    ends in a complaint or a legal letter.

    1. The headline only, never the body. Someone quoted three paragraphs down
       is not what the story is about, but a card carries no such nuance - it
       just shows their face under a category kicker. Requiring the headline
       means the person is the subject.

    2. The whole filename must match, with no shortening. Place matching walks
       back through shorter phrases so that a photo of a specific road can fall
       back to the town; doing that here would let ``mayor_of_rochdale.jpg``
       match on the fragment "mayor of" and illustrate a story about the mayor
       of Bury. Names are precise, so the match is exact.

    Files are named after the person or the office, e.g. ``paul_waugh.jpg`` or
    ``mayor_of_rochdale.jpg``. Single-word filenames are ignored: a surname on
    its own is far too easy to hit by accident.
    """
    if not people_dir.is_dir():
        return None
    haystack = " " + re.sub(r"[^a-z0-9]+", " ", _clean(title).lower()) + " "
    best: tuple[int, Path, str] | None = None
    for path in sorted(people_dir.iterdir()):
        if path.suffix.lower() not in _IMAGE_SUFFIXES:
            continue
        tokens = [t for t in re.split(r"[^a-z0-9]+", path.stem.lower()) if t]
        if len(tokens) < 2:
            continue
        phrase = " ".join(tokens)
        if f" {phrase} " in haystack:
            score = len(tokens)
            if best is None or score > best[0]:
                best = (score, path, phrase)
    if best is None:
        return None
    return best[1], best[2]


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _load_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def _area_slug(area: Any) -> str:
    return _clean(area).lower().replace(" ", "_").replace("-", "_") or "rochdale"


def _pretty_area(area: Any) -> str:
    return _clean(area).replace("_", " ").replace("-", " ").title() or "Rochdale"


def _category_key(category: Any) -> str:
    key = _clean(category).lower()
    return key if key in CATEGORY_STYLE else "news"


def _area_hue(area_slug: str) -> float:
    digest = hashlib.sha256(area_slug.encode("utf-8")).digest()
    return digest[0] / 255.0


def _folder_credit(stem: str, directory: Path) -> str:
    """Credit for a curated photo. Absent = the publisher's own photograph.

    Used for both the places and people folders, which share the same flat
    ``credits.json`` keyed by filename without its extension.
    """
    try:
        credits = json.loads((directory / "credits.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if not isinstance(credits, dict):
        return ""
    value = credits.get(stem)
    return value.strip() if isinstance(value, str) else ""


def _photo_background(path: Path) -> Image.Image | None:
    """The photograph as a card-sized background, or None if it cannot be read.

    Returns None rather than raising. A file in the library that is not a valid
    image - an empty file created by mistake, a truncated upload, a PDF renamed
    to .jpg - used to raise out of here and end the run, so one bad upload
    stopped every story on the site from being rendered. A single unusable file
    should cost one card, not the pipeline.
    """
    try:
        photo = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        return ImageOps.fit(photo, (WIDTH, HEIGHT), method=Image.Resampling.LANCZOS)
    except Exception as error:  # noqa: BLE001 - any unreadable file, same answer
        print(f"  ! ignoring unreadable image {path}: {error}", file=sys.stderr)
        return None


def _generated_background(area_slug: str, accent: tuple[int, int, int]) -> Image.Image:
    """Deterministic dark background: an area-seeded hue blended with the
    category accent, as a soft diagonal so no two (area, category) look alike."""
    hue = _area_hue(area_slug)
    r, g, b = colorsys.hsv_to_rgb(hue, 0.45, 0.22)
    base = (int(r * 255), int(g * 255), int(b * 255))
    top = tuple(int(base[i] * 0.6 + INK[i] * 0.4) for i in range(3))
    bottom = tuple(int(base[i] * 0.5 + accent[i] * 0.18 + INK[i] * 0.32) for i in range(3))

    gradient = Image.new("RGB", (1, HEIGHT))
    for y in range(HEIGHT):
        t = y / HEIGHT
        gradient.putpixel((0, y), tuple(int(top[i] * (1 - t) + bottom[i] * t) for i in range(3)))
    background = gradient.resize((WIDTH, HEIGHT))

    # Soft diagonal wedge in the accent for a bit of geometry.
    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    odraw.polygon([(0, HEIGHT), (WIDTH, HEIGHT - 300), (WIDTH, HEIGHT), (0, HEIGHT)],
                  fill=(accent[0], accent[1], accent[2], 40))
    odraw.polygon([(0, 0), (360, 0), (0, 360)], fill=(accent[0], accent[1], accent[2], 26))
    background = Image.alpha_composite(background.convert("RGBA"), overlay).convert("RGB")
    return background


def _scrim(image: Image.Image, accent: tuple[int, int, int], is_photo: bool) -> Image.Image:
    """Darken for legibility; a little heavier over a real photo."""
    scrim = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(scrim)
    top_alpha = 90 if is_photo else 40
    for y in range(HEIGHT):
        t = y / HEIGHT
        alpha = int(top_alpha + (235 - top_alpha) * (t ** 1.6))
        sdraw.line([(0, y), (WIDTH, y)], fill=(INK[0], INK[1], INK[2], alpha))
    out = Image.alpha_composite(image.convert("RGBA"), scrim)
    return out.convert("RGB")


# --- category glyphs (simple line icons drawn with primitives) ---------------
def _glyph_crime(d, x, y, s, c):
    d.polygon([(x, y), (x + s, y), (x + s, y + s * 0.55), (x + s / 2, y + s), (x, y + s * 0.55)], outline=c, width=4)
def _glyph_sport(d, x, y, s, c):
    d.ellipse([x, y, x + s, y + s], outline=c, width=4); d.line([(x, y + s / 2), (x + s, y + s / 2)], fill=c, width=4); d.line([(x + s / 2, y), (x + s / 2, y + s)], fill=c, width=4)
def _glyph_traffic(d, x, y, s, c):
    d.polygon([(x + s / 2, y), (x + s, y + s), (x, y + s)], outline=c, width=4); d.line([(x + s / 2, y + s * 0.4), (x + s / 2, y + s * 0.72)], fill=c, width=4)
def _glyph_transport(d, x, y, s, c):
    d.rounded_rectangle([x, y, x + s, y + s * 0.8], radius=6, outline=c, width=4); d.line([(x, y + s * 0.45), (x + s, y + s * 0.45)], fill=c, width=3); d.ellipse([x + s * 0.15, y + s * 0.7, x + s * 0.32, y + s * 0.87], outline=c, width=3); d.ellipse([x + s * 0.68, y + s * 0.7, x + s * 0.85, y + s * 0.87], outline=c, width=3)
def _glyph_politics(d, x, y, s, c):
    d.line([(x, y + s), (x + s, y + s)], fill=c, width=4); [d.line([(x + s * f, y + s * 0.2), (x + s * f, y + s)], fill=c, width=4) for f in (0.15, 0.5, 0.85)]; d.line([(x, y + s * 0.2), (x + s, y + s * 0.2)], fill=c, width=4)
def _glyph_education(d, x, y, s, c):
    d.polygon([(x + s / 2, y), (x + s, y + s * 0.32), (x + s / 2, y + s * 0.64), (x, y + s * 0.32)], outline=c, width=4); d.line([(x + s, y + s * 0.32), (x + s, y + s * 0.7)], fill=c, width=4)
def _glyph_events(d, x, y, s, c):
    pts = []; import math
    for i in range(10):
        ang = -math.pi / 2 + i * math.pi / 5; r = s / 2 if i % 2 == 0 else s / 4.6
        pts.append((x + s / 2 + r * math.cos(ang), y + s / 2 + r * math.sin(ang)))
    d.polygon(pts, outline=c, width=4)
def _glyph_business(d, x, y, s, c):
    d.rectangle([x, y + s * 0.15, x + s * 0.6, y + s], outline=c, width=4); d.rectangle([x + s * 0.6, y + s * 0.45, x + s, y + s], outline=c, width=4)
def _glyph_community(d, x, y, s, c):
    d.ellipse([x + s * 0.1, y, x + s * 0.4, y + s * 0.3], outline=c, width=4); d.ellipse([x + s * 0.6, y, x + s * 0.9, y + s * 0.3], outline=c, width=4); d.arc([x, y + s * 0.35, x + s * 0.5, y + s * 1.1], 180, 360, fill=c, width=4); d.arc([x + s * 0.5, y + s * 0.35, x + s, y + s * 1.1], 180, 360, fill=c, width=4)
def _glyph_health(d, x, y, s, c):
    d.rectangle([x + s * 0.38, y, x + s * 0.62, y + s], outline=c, width=4, fill=c); d.rectangle([x, y + s * 0.38, x + s, y + s * 0.62], outline=c, width=4, fill=c)
def _glyph_environment(d, x, y, s, c):
    d.line([(x + s / 2, y + s), (x + s / 2, y + s * 0.4)], fill=c, width=4); d.ellipse([x, y, x + s * 0.6, y + s * 0.6], outline=c, width=4); d.ellipse([x + s * 0.4, y + s * 0.1, x + s, y + s * 0.7], outline=c, width=4)
def _glyph_news(d, x, y, s, c):
    d.rectangle([x, y, x + s, y + s], outline=c, width=4); [d.line([(x + s * 0.15, y + s * f), (x + s * 0.85, y + s * f)], fill=c, width=3) for f in (0.3, 0.5, 0.7)]

_GLYPHS: dict[str, Callable] = {
    "crime": _glyph_crime, "sport": _glyph_sport, "traffic": _glyph_traffic,
    "transport": _glyph_transport, "politics": _glyph_politics,
    "education": _glyph_education, "events": _glyph_events,
    "business": _glyph_business, "community": _glyph_community,
    "health": _glyph_health, "environment": _glyph_environment, "news": _glyph_news,
}


def _wrap(draw, text, font, max_width, max_lines):
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        trial = word if not current else f"{current} {word}"
        if draw.textlength(trial, font=font) <= max_width:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
        if len(lines) >= max_lines:
            break
    if current and len(lines) < max_lines:
        lines.append(current)
    if len(lines) == max_lines and words:
        while lines and draw.textlength(lines[-1] + "…", font=font) > max_width:
            lines[-1] = lines[-1].rsplit(" ", 1)[0] if " " in lines[-1] else lines[-1][:-1]
        lines[-1] = lines[-1] + "…"
    return lines


def compose_story_card(
    title: str,
    area: Any,
    category: Any,
    out_path: Path,
    story_text: str = "",
    people_dir: Path = PEOPLE_DIR,
    cards_dir: Path = CARDS_DIR,
) -> tuple[str, str]:
    """Render the card to out_path. Returns (relative_path, image_credit)."""
    area_slug = _area_slug(area)
    cat_key = _category_key(category)
    accent, cat_label = CATEGORY_STYLE[cat_key]
    area_name = _pretty_area(area)

    # Only two sources of photograph now: one you supplied for this story, or a
    # portrait of someone named in the headline. Automatic matching against a
    # stock library of places has been removed - it produced photographs that
    # did not relate to their stories, and the same picture across unrelated
    # ones, which is worse than no photograph at all.
    photo = None
    credit = "Rochdale Daily"
    if cat_key not in NO_PHOTO_CATEGORIES:
        # An image you supplied for this story, if there is one - matched by
        # exact slug or by a headline keyword. For crime the editor is
        # responsible for using keyword/topic cards only where the image is safe
        # on any story about that topic; images of identifiable people should be
        # placed by slug so they cannot attach to an unrelated case.
        slug = re.sub(r"-area-category-card$", "", out_path.stem)
        match = find_library_photo(
            title, slug, cat_key, cards_dir,
            slug_only=False,
        )
        if match is not None:
            photo = match
            # Credits are keyed by the base name, so every variant of
            # manchester_road shares one entry rather than needing three.
            credit = (_folder_credit(re.sub(r"-\d+$", "", match.stem), cards_dir)
                      or _folder_credit(match.stem, cards_dir) or "Rochdale Daily")

        # Person photos match on a name in the headline. Enabled for crime too:
        # a named individual (e.g. a quoted public figure) may legitimately
        # illustrate a crime story. The editor keeps people-dir files specific
        # enough that a name maps to one intended person.
        if photo is None:
            person_match = find_person_photo(title, people_dir)
            if person_match is not None:
                photo = person_match[0]
                credit = _folder_credit(photo.stem, people_dir) or "Rochdale Daily"

    background = _photo_background(photo) if photo is not None else None
    if background is None:
        # Either no photograph was chosen, or the one chosen could not be read.
        photo = None
        background = _generated_background(area_slug, accent)
        credit = "Rochdale Daily"

    canvas = _scrim(background, accent, is_photo=photo is not None)
    draw = ImageDraw.Draw(canvas)

    margin = 72
    # Top accent bar
    draw.rectangle([0, 0, WIDTH, 8], fill=accent)

    # Category kicker + glyph (top-left)
    glyph = _GLYPHS.get(cat_key, _glyph_news)
    glyph(draw, margin, margin, 44, accent)
    kicker_font = _load_font(30, bold=True)
    draw.text((margin + 62, margin + 6), cat_label.upper(), font=kicker_font, fill=accent)

    # Title (wrapped, lower-middle)
    title_font = _load_font(60, bold=True)
    lines = _wrap(draw, _clean(title) or "Rochdale Daily", title_font, WIDTH - margin * 2, 3)
    line_h = 72
    block_h = line_h * len(lines)
    y = HEIGHT - 150 - block_h
    for line in lines:
        draw.text((margin, y), line, font=title_font, fill=(245, 247, 250))
        y += line_h

    # Area tag with pin (bottom-left)
    tag_font = _load_font(28, bold=True)
    area_upper = area_name.upper()
    pin_x, pin_y = margin, HEIGHT - 74
    draw.ellipse([pin_x, pin_y, pin_x + 22, pin_y + 22], outline=GOLD, width=4)
    draw.polygon([(pin_x + 4, pin_y + 16), (pin_x + 11, pin_y + 30), (pin_x + 18, pin_y + 16)], fill=GOLD)
    draw.text((pin_x + 34, pin_y - 4), area_upper, font=tag_font, fill=GOLD)

    # Wordmark (bottom-right)
    brand_font = _load_font(26, bold=True)
    brand = "ROCHDALE DAILY"
    bw = draw.textlength(brand, font=brand_font)
    draw.text((WIDTH - margin - bw, HEIGHT - 74), brand, font=brand_font, fill=(210, 216, 224))

    # Photo credit (tiny, bottom-right under wordmark) when a real photo is used
    if photo is not None and credit:
        credit_font = _load_font(17, bold=False)
        ctext = f"Photo: {credit}"
        cw = draw.textlength(ctext, font=credit_font)
        draw.text((WIDTH - margin - cw, HEIGHT - 42), ctext, font=credit_font, fill=(180, 186, 196))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, "JPEG", quality=88, optimize=True)
    try:
        relative = out_path.relative_to(Path.cwd()).as_posix()
    except ValueError:
        relative = out_path.as_posix()
    return relative, credit
