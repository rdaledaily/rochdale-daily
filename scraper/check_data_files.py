#!/usr/bin/env python3
"""
Rochdale Daily — validate the hand-edited data files.

WHY THIS EXISTS
---------------
Several files on this site are edited by hand through the GitHub web interface:
manual_articles.json, manual_events.json, adverts.json, ward_areas.json and the
blocklist. They are read by code that fails quietly.

manual_articles.py is the clearest case. It parses the file inside a try/except
and returns an empty list on any error, because a broken file must not stop the
news pipeline. The consequence is that one stray comma removes EVERY manual
article from the site at once, with no error anywhere: valid-looking JSON in the
editor, a green pipeline run, and articles that simply are not there. That
happened five times in a single day.

The same shape of failure applies elsewhere. ads.js catches a bad adverts.json
and leaves the placeholders up, so a malformed file means no advertising with no
warning — on a site whose costs are covered by advertising.

This script turns those silent failures into a failed CI run naming the file and
the line. It only reads; it never writes or repairs.

Usage:
    python scraper/check_data_files.py
    python scraper/check_data_files.py --warn-only    # report, exit 0
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

VALID_CATEGORIES = {
    "news", "crime", "politics", "traffic", "transport", "sport", "business",
    "health", "education", "environment", "community", "events",
}

# Markers ChatGPT leaves behind when it has been browsing. They render as
# literal text mid-sentence.
CITATION_MARKER = re.compile(r"::?contentReference\[oaicite:\d+\]\{index=\d+\}")

# UTF-8 read as Latin-1: "Â£15", "19Â°C", "cafÃ©s", "â" for an em dash.
MOJIBAKE = re.compile(r"Â[£°]|Ã[©¨¡]|â€|â\u0080")

problems: list[str] = []
notes: list[str] = []


def fail(where: str, message: str) -> None:
    problems.append(f"{where}: {message}")


def note(where: str, message: str) -> None:
    notes.append(f"{where}: {message}")


def load(path: Path):
    """Parse JSON, reporting the line and column of any syntax error."""
    if not path.exists():
        return None
    raw = path.read_text(encoding="utf-8")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        lines = raw.splitlines()
        context = ""
        if 0 < exc.lineno <= len(lines):
            context = f"  ->  {lines[exc.lineno - 1].strip()[:90]}"
        hint = ""
        if exc.lineno <= len(lines):
            previous = lines[exc.lineno - 2].rstrip() if exc.lineno >= 2 else ""
            if previous.endswith(",") and lines[exc.lineno - 1].strip() in ("]", "}"):
                hint = ("  (a trailing comma on the line above: the last item in a "
                        "list or object must not end with one)")
        fail(path.name, f"invalid JSON at line {exc.lineno}, column {exc.colno}{hint}{context}")
        return None


def check_text(where: str, field: str, value) -> None:
    if not isinstance(value, str):
        return
    if CITATION_MARKER.search(value):
        fail(where, f"{field} contains a citation marker left by an AI tool "
                    "(:contentReference[oaicite:...]) — it will print on the page")
    if MOJIBAKE.search(value):
        fail(where, f"{field} contains mojibake (Â£, Ã©, â) — UTF-8 text saved as Latin-1")


def check_manual_articles() -> None:
    path = REPO_ROOT / "manual_articles.json"
    data = load(path)
    if data is None:
        return
    if not isinstance(data, list):
        fail(path.name, "top level must be a list of articles, i.e. [ { ... } ]")
        return

    live = 0
    slugs: dict[str, int] = {}
    for index, entry in enumerate(data):
        where = f"{path.name}[{index}]"
        if not isinstance(entry, dict):
            fail(where, "entry is not an object")
            continue
        label = str(entry.get("slug") or entry.get("title") or f"entry {index}")[:48]
        where = f"{path.name} ({label})"

        # The block schema: headline/content instead of title/body. Entries in
        # that shape either vanish (no title) or print a Python list on the page.
        if entry.get("headline") and not entry.get("title"):
            fail(where, 'uses "headline" instead of "title" — this entry will not publish')
        if isinstance(entry.get("content"), list) or isinstance(entry.get("body"), list):
            fail(where, '"body"/"content" is a list of blocks; it must be plain text '
                        "with \\n\\n between paragraphs, or the raw structure prints on the page")

        if not entry.get("title"):
            fail(where, "missing title — this entry will be skipped silently")
        if not (entry.get("body") or entry.get("content")):
            fail(where, "missing body — this entry will be skipped silently")

        for field in ("title", "body", "excerpt"):
            check_text(where, field, entry.get(field))

        # A paid-for piece must say so where a reader cannot miss it. UK
        # advertising rules require it, and the paper's own advertising page
        # promises it. The flag alone is invisible, so the label is checked.
        if entry.get("sponsored") is True:
            if not str(entry.get("title") or "").lower().startswith("sponsored"):
                fail(where, 'sponsored article: the title must begin with "Sponsored"')
            if "sponsored" not in str(entry.get("byline") or "").lower():
                fail(where, 'sponsored article: the byline must say "Sponsored content"')
            if "advertisement" not in str(entry.get("legal_disclaimer") or "").lower():
                fail(where, "sponsored article: legal_disclaimer must state it is an advertisement feature")

        category = str(entry.get("category") or "").lower()
        if category and category not in VALID_CATEGORIES:
            note(where, f'category "{category}" is not recognised and will become "news"')

        image = str(entry.get("image_url") or "")
        if image and not image.startswith("http") and not (REPO_ROOT / image).is_file():
            fail(where, f"image_url points at a file that does not exist: {image}")

        if str(entry.get("right_to_reply") or "").lower().startswith("right to reply"):
            note(where, 'right_to_reply repeats the "Right to reply:" label the page already prints')

        corrections = entry.get("corrections")
        if corrections is not None:
            if not isinstance(corrections, list):
                fail(where, '"corrections" must be a list of {"date", "note"} objects — '
                            "any other shape is silently ignored")
            else:
                for c_index, item in enumerate(corrections):
                    c_where = f"{where} corrections[{c_index}]"
                    if isinstance(item, str):
                        check_text(c_where, "note", item)
                        note(c_where, "correction has no date; the page will say "
                                      '"This article has been amended" without one')
                        continue
                    if not isinstance(item, dict):
                        fail(c_where, "entry must be an object or a string — it will be dropped")
                        continue
                    text = str(item.get("note") or item.get("text") or "").strip()
                    if not text:
                        fail(c_where, 'missing "note" — this correction will be dropped silently')
                    check_text(c_where, "note", text)
                    date = str(item.get("date") or "").strip()
                    if date and not re.match(r"^\d{4}-\d{2}-\d{2}", date):
                        fail(c_where, f'date "{date}" is not YYYY-MM-DD — it will sort as '
                                      "undated and print no date on the page")

        slug = str(entry.get("slug") or "")
        if slug:
            if slug in slugs:
                fail(where, f"duplicate slug, also used by entry {slugs[slug]}")
            slugs[slug] = index

        if not entry.get("draft") and entry.get("enabled") is not False:
            live += 1

    note(path.name, f"{len(data)} entries, {live} would publish")


# A story written from a press release must name the press office that issued
# it (editor's rule, 12 Nov 2026). The wording a writer uses when crediting a
# release; a sentence saying no release was published does not match.
PRESS_RELEASE_RE = re.compile(
    r"press releases?(?:,)? (?:supplied|issued|sent|from|dated)|"
    r"(?:a|the) press release (?:supplied|issued|sent)|"
    r"press release supplied|from a press release|"
    r"\bpress release\b(?= supplied| issued|[;.)]?\s*$)",
    re.I,
)


def manual_entries() -> list[tuple[str, dict]]:
    """Every hand-written entry, from manual_articles.json and manual_articles.d."""
    found: list[tuple[str, dict]] = []
    data = load(REPO_ROOT / "manual_articles.json")
    for index, entry in enumerate(data if isinstance(data, list) else []):
        if isinstance(entry, dict):
            found.append((f"manual_articles.json ({str(entry.get('slug') or index)[:48]})", entry))
    folder = REPO_ROOT / "manual_articles.d"
    # Recursive, like the publication loader (dated subfolders hold 30 stories).
    for path in sorted(folder.rglob("*.json")) if folder.is_dir() else []:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue  # reported by the loader and the publish workflow
        for entry in payload if isinstance(payload, list) else [payload]:
            if isinstance(entry, dict):
                found.append((path.relative_to(REPO_ROOT).as_posix(), entry))
    return found


def check_press_offices() -> None:
    for where, entry in manual_entries():
        if entry.get("draft") or entry.get("enabled") is False:
            continue
        office = str(entry.get("press_office") or "").strip()
        text = " ".join(str(entry.get(k) or "") for k in ("body", "content", "source_name"))
        if entry.get("press_release") is True and not office:
            fail(where, 'press_release is true but "press_office" is empty — name the press office '
                        'that issued it, e.g. "Greater Manchester Police press office"')
        elif not office and PRESS_RELEASE_RE.search(text):
            fail(where, 'written from a press release but has no "press_office" — add the issuing '
                        'press office, e.g. "press_office": "Greater Manchester Police press office"')
        if office and "press office" not in office.lower() and "agency" not in office.lower():
            note(where, f'press_office "{office}" does not say "press office"; check it names the office')


def check_email_story_approval() -> None:
    """Editor's rule, 15 Dec 2026 (scraper/email_hold.py): stories from emails
    to news@ or press releases, other than GMP, Rochdale Council, NHS and the
    emergency services, are held until she approves them. Held stories are not
    published; this lists them (as notes, so no run fails) for the session to
    report to the editor."""
    import email_hold
    email_slugs = email_hold.email_sourced_slugs(REPO_ROOT)
    for where, entry in manual_entries():
        if entry.get("draft") or entry.get("enabled") is False:
            continue
        if email_hold.is_held(entry, email_slugs):
            note(where, "HELD for the editor: written from an email to news@ or a press release "
                        "(not GMP, council, NHS or emergency services). It will not publish until "
                        'she approves it and "editor_approved": "YYYY-MM-DD" is added. Tell her.')

def advert_is_live(ad: dict, today: str | None = None) -> bool:
    """True when today falls inside the placement's booked date range."""
    stamp = today or datetime.now(timezone.utc).date().isoformat()
    start = str(ad.get("start") or "")[:10]
    end = str(ad.get("end") or "")[:10]
    if start and stamp < start:
        return False
    if end and stamp > end:
        return False
    return bool(start or end)


# Section slugs ads.js can match: the article:section values the generator
# writes, slugified (generate_pages.CATEGORY_LABELS), plus Courts.
AD_SECTIONS = {
    "crime", "courts", "traffic", "transport", "politics", "education", "sport",
    "events", "business", "community", "health", "environment", "news",
}
AD_SLOTS_TARGETABLE = {"article-leaderboard", "article-incontent", "article-mrec", "article-ward"}


def _dates_overlap(a: dict, b: dict) -> bool:
    a0, a1 = str(a.get("start") or "")[:10], str(a.get("end") or "9999-12-31")[:10]
    b0, b1 = str(b.get("start") or "")[:10], str(b.get("end") or "9999-12-31")[:10]
    return a0 <= b1 and b0 <= a1


def check_advert_targeting(name: str, placements: list) -> None:
    """Section/ward targeting (ads.js, 1 Dec 2026).

    A typo in a section or ward name does not error in the browser: the advert
    simply never matches a page, so a paying advertiser gets nothing. Those are
    failures here. "exclusive": true promises one advertiser per slot, target
    and date; a second booking that overlaps it is a double sale.
    """
    ward_file = load(REPO_ROOT / "ward_areas.json") or {}
    ward_names = {str(k).strip().lower() for k in (ward_file.get("wards") or {})}
    real = [ad for ad in placements if isinstance(ad, dict) and not str(ad.get("id", "")).startswith("template-")]
    for ad in real:
        where = f"{name} ({ad.get('id')})"
        sections = ad.get("sections")
        wards = ad.get("wards")
        if sections is not None:
            if not isinstance(sections, list) or not sections:
                fail(where, '"sections" must be a non-empty list, e.g. ["sport"]')
            else:
                for value in sections:
                    if str(value).strip().lower() not in AD_SECTIONS:
                        fail(where, f'unknown section "{value}" (use one of: {", ".join(sorted(AD_SECTIONS))})')
        if wards is not None:
            if not isinstance(wards, list) or not wards:
                fail(where, '"wards" must be a non-empty list of ward names from ward_areas.json')
            else:
                for value in wards:
                    if str(value).strip().lower() not in ward_names:
                        fail(where, f'unknown ward "{value}" (spell it exactly as in ward_areas.json)')
        if (sections or wards) and ad.get("slot") not in AD_SLOTS_TARGETABLE:
            fail(where, f'slot "{ad.get("slot")}" cannot be targeted; use one of {sorted(AD_SLOTS_TARGETABLE)}')
        if ad.get("slot") == "article-ward" and not wards:
            fail(where, 'the article-ward slot only appears for a ward advert: add "wards"')
        label = ad.get("label")
        if label is not None and (not isinstance(label, str) or len(label) > 60):
            fail(where, '"label" must be text of 60 characters or fewer')

    def target(ad: dict) -> tuple:
        return (
            ad.get("slot"),
            tuple(sorted(str(v).strip().lower() for v in ad.get("sections") or [])),
            tuple(sorted(str(v).strip().lower() for v in ad.get("wards") or [])),
        )

    for i, a in enumerate(real):
        for b in real[i + 1:]:
            if target(a) == target(b) and (a.get("exclusive") or b.get("exclusive")) and _dates_overlap(a, b):
                fail(f"{name} ({a.get('id')} / {b.get('id')})",
                     "double booking: an exclusive placement overlaps another on the same slot, target and dates")


def check_adverts() -> None:
    path = REPO_ROOT / "adverts.json"
    data = load(path)
    if data is None:
        return
    if not isinstance(data, dict) or not isinstance(data.get("placements"), list):
        fail(path.name, 'must be an object with a "placements" list')
        return

    live = 0
    for index, ad in enumerate(data["placements"]):
        if not isinstance(ad, dict):
            fail(f"{path.name}[{index}]", "placement is not an object")
            continue
        where = f"{path.name} ({ad.get('id') or index})"
        if str(ad.get("id", "")).startswith("template-"):
            continue
        live += 1
        for field in ("id", "slot", "image", "url", "start", "end"):
            if not ad.get(field):
                fail(where, f"missing {field}")
        image = str(ad.get("image") or "")
        if image and not (REPO_ROOT / image.lstrip("/")).is_file():
            fail(where, f"image file does not exist: {image}")
        mobile = str(ad.get("image_mobile") or "")
        if mobile and not (REPO_ROOT / mobile.lstrip("/")).is_file():
            fail(where, f"image_mobile file does not exist: {mobile}")
        url = str(ad.get("url") or "")
        if "REPLACE" in url.upper() or "example.com" in url:
            # A placeholder in a booking that is not running yet is housekeeping.
            # A placeholder in a booking that is live is a paying advertiser whose
            # advert goes nowhere, which is what happened to NEB Electrical from
            # 1 August 2026 onwards. That is a failure, not a note.
            if advert_is_live(ad):
                fail(where, f"live advert has a placeholder click-through: {url}")
            else:
                note(where, "url is still a placeholder (booking is not live)")
    check_advert_targeting(path.name, data["placements"])
    note(path.name, f"{live} live placement(s)")

    # Directory listings. ads.js builds the Local services directory from this
    # list alone, so a duplicate id splits one advertiser's click count in two,
    # a missing logo file shows an empty tile, and an email address here would
    # be published to every reader: adverts.json is a public file.
    directory = data.get("directory") or []
    if not isinstance(directory, list):
        fail(path.name, '"directory" must be a list')
        return
    seen_ids: set[str] = set()
    listed = 0
    for index, item in enumerate(directory):
        if not isinstance(item, dict):
            fail(f"{path.name} directory[{index}]", "listing is not an object")
            continue
        ident = str(item.get("id") or "")
        where = f"{path.name} directory ({ident or index})"
        if ident.startswith("template-"):
            continue
        listed += 1
        for field in ("id", "category", "name", "start", "end"):
            if not item.get(field):
                fail(where, f"missing {field}")
        if ident in seen_ids:
            fail(where, "duplicate id: clicks for two listings would be counted as one")
        seen_ids.add(ident)
        if not item.get("url") and not item.get("phone"):
            fail(where, "has neither url nor phone: the card would give readers nothing to act on")
        logo = str(item.get("logo") or "")
        if logo and not (REPO_ROOT / logo.lstrip("/")).is_file():
            fail(where, f"logo file does not exist: {logo}")
        url = str(item.get("url") or "")
        if url and not url.startswith(("https://", "http://", "tel:")):
            fail(where, f"url must start with https://: {url}")
        if "@" in json.dumps({k: v for k, v in item.items() if k != "url"}):
            fail(where, "contains an email address: adverts.json is public, keep advertiser emails out of it")
    note(path.name, f"{listed} directory listing(s)")


def check_simple(name: str, expect_list: bool = True, key: str | None = None) -> None:
    path = REPO_ROOT / name
    data = load(path)
    if data is None:
        return
    if key:
        if not isinstance(data, dict) or key not in data:
            fail(name, f'expected an object containing "{key}"')
            return
        data = data[key]
    if expect_list and not isinstance(data, (list, dict)):
        fail(name, "unexpected shape")
        return
    note(name, f"{len(data)} entries")


def check_ward_map() -> None:
    path = REPO_ROOT / "ward_areas.json"
    data = load(path)
    if data is None:
        return
    wards = (data or {}).get("wards")
    if not isinstance(wards, dict):
        fail(path.name, 'expected an object with a "wards" map')
        return
    areas_dir = REPO_ROOT / "articles" / "areas"
    known = {p.stem for p in areas_dir.glob("*.json")} if areas_dir.exists() else set()
    for ward, config in wards.items():
        for area in (config or {}).get("areas") or []:
            if known and area not in known:
                note(f"ward_areas.json ({ward})",
                     f'area "{area}" has no feed at articles/areas/{area}.json')
    note(path.name, f"{len(wards)} wards")


def check_card_aliases() -> None:
    """assets/img/cards/aliases.json: editor-curated phrase groups.

    The pipeline deliberately ignores a malformed file so a typo cannot stop
    publication; this is where that typo gets reported instead. Every image
    base listed must exist in the cards library, and every group needs at
    least one phrase, otherwise the group silently matches nothing.
    """
    cards_dir = REPO_ROOT / "assets" / "img" / "cards"
    path = cards_dir / "aliases.json"
    if not path.exists():
        return
    data = load(path)
    if data is None:
        return
    if not isinstance(data, dict):
        fail(path.name, "expected an object of alias groups")
        return
    import re as _re
    stems = set()
    for p in cards_dir.iterdir():
        if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
            stem = _re.sub(r"[^a-z0-9]+", "_", _re.sub(r"-\d+$", "", p.stem).lower()).strip("_")
            stems.add(stem)
    groups = 0
    for name, spec in data.items():
        where = f"{path.name} ({name})"
        if not isinstance(spec, dict):
            fail(where, "group must be an object with images and phrases")
            continue
        groups += 1
        images = spec.get("images") or []
        phrases = spec.get("phrases") or []
        if not images:
            fail(where, "group lists no images, so it can never match")
        for base in images:
            key = _re.sub(r"[^a-z0-9]+", "_", str(base).lower()).strip("_")
            if key not in stems:
                fail(where, f'image "{base}" matches no file in assets/img/cards/')
        if not phrases:
            note(where, "group has no phrases; only the group name itself will match")
    note(path.name, f"{groups} alias group(s)")


def check_live_updates(name: str = "feel-good-live.json") -> None:
    """Live coverage feeds are hand-edited mid-event, under time pressure —
    exactly when a stray comma is most likely and least affordable. The page
    JS catches a bad file and keeps showing the last good render, so like
    manual_articles.json the failure is silent: a green commit and an update
    that never appears."""
    from datetime import datetime, timezone

    path = REPO_ROOT / name
    if not path.exists():
        return
    data = load(path)
    if data is None:
        return
    if not isinstance(data, dict):
        fail(name, 'top level must be an object: { "title": ..., "status": ..., "updates": [ ... ] }')
        return

    status = str(data.get("status") or "").lower()
    if status and status not in {"upcoming", "live", "ended"}:
        note(name, f'status "{status}" is not upcoming/live/ended; the page will treat it as ended')

    updates = data.get("updates")
    if not isinstance(updates, list):
        fail(name, '"updates" must be a list')
        return
    now = datetime.now(timezone.utc)
    for index, item in enumerate(updates):
        where = f"{name}[{index}]"
        if not isinstance(item, dict):
            fail(where, "update is not an object")
            continue
        if item.get("draft"):
            continue  # inline template — the page skips it too
        if not str(item.get("body") or "").strip():
            fail(where, 'missing "body" — this update will render empty')
        for field in ("title", "body"):
            check_text(where, field, item.get(field))
        time_value = str(item.get("time") or "").strip()
        if time_value:
            try:
                parsed = datetime.fromisoformat(time_value.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    note(where, f'time "{time_value}" has no timezone; it will be read as UTC, '
                                "which is an hour behind UK time in August")
                elif (parsed - now).total_seconds() > 3600:
                    note(where, f'time "{time_value}" is in the future')
            except ValueError:
                fail(where, f'time "{time_value}" is not an ISO timestamp '
                            '(use e.g. "2026-08-08T14:30:00+01:00")')
        else:
            note(where, "update has no time; it will show without a timestamp")
    note(name, f"{len(updates)} update(s), status {status or 'unset'}")


def check_banned_links() -> None:
    """No public file may link a gambling, betting, piracy or denied site."""
    import link_ban
    for name, urls in sorted(link_ban.sweep(REPO_ROOT, fix=False).items()):
        for url in urls[:5]:
            fail(name, f"links a banned site (gambling/betting/piracy/denied outlet): {url} "
                       "-- run: python scraper/link_ban.py --fix")


def check_self_credit_links() -> None:
    """No image credit may link our own homepage (self_credit_links.py)."""
    import self_credit_links
    for name, count in sorted(self_credit_links.sweep(REPO_ROOT, fix=False).items())[:20]:
        fail(name, f"{count} image credit link(s) to our own homepage "
                   "-- run: python scraper/self_credit_links.py --fix")


# Cloudflare Pages refuses any deployment of more than 20,000 files, and says
# so only in its own dashboard. On 13 Nov 2026 the repository passed that at
# 23:05 and the live site stopped updating for over ten hours while every
# workflow here stayed green.
CLOUDFLARE_FILE_LIMIT = 20000
FILE_COUNT_ERROR = 19000
FILE_COUNT_WARNING = 15000


def site_file_count(root: Path = REPO_ROOT) -> tuple[int, list[tuple[int, str]]]:
    """Files Cloudflare would be sent, and the folders holding most of them."""
    import os
    from collections import Counter

    total = 0
    by_folder: Counter[str] = Counter()
    for folder, subfolders, files in os.walk(root):
        subfolders[:] = [name for name in subfolders if name not in (".git", "node_modules", "__pycache__", ".pytest_cache")]
        rel = os.path.relpath(folder, root)
        total += len(files)
        by_folder["/".join(rel.split(os.sep)[:3])] += len(files)
    return total, [(count, name) for name, count in by_folder.most_common(3)]


def check_file_count() -> None:
    total, largest = site_file_count()
    where = "site file count"
    biggest = ", ".join(f"{name} ({count:,})" for count, name in largest)
    if total >= FILE_COUNT_ERROR:
        fail(where, f"{total:,} files; Cloudflare Pages stops deploying at {CLOUDFLARE_FILE_LIMIT:,}. Largest folders: {biggest}")
    elif total >= FILE_COUNT_WARNING:
        print(f"::warning title=Site file count::{total:,} files; Cloudflare Pages stops deploying at {CLOUDFLARE_FILE_LIMIT:,}. Largest folders: {biggest}")
        note(where, f"{total:,} files, approaching Cloudflare's {CLOUDFLARE_FILE_LIMIT:,} limit. Largest folders: {biggest}")
    else:
        note(where, f"{total:,} files (Cloudflare Pages limit {CLOUDFLARE_FILE_LIMIT:,})")


def check_redirects_not_lost() -> None:
    """A redirect removed since HEAD must have a page serving its address again
    (see check_redirects_kept.py, 30 Nov 2026)."""
    try:
        import check_redirects_kept as guard
    except Exception:  # noqa: BLE001 - run from another directory
        return
    before = guard.git_show("HEAD")
    path = guard.ROOT / "_redirects"
    if before is None or not path.is_file():
        return
    for lost_path in guard.lost(before, path.read_text(encoding="utf-8")):
        problems.append(f"_redirects: redirect for {lost_path} removed but no page serves it "
                        "(rebuild from the latest main; never rewrite _redirects from an older copy)")


# Measured 15 Dec 2026: PR #283 deleted assets/img/cards/paul-hopkinson-author-supplied.png
# in the same commit that pointed its story at a new photo. Cloudflare deployed the
# commit at once, but the built article page, articles.json, RSS, image sitemap and
# about 150 related-story boxes still named the old file until the next publish
# rebuild, so every one of them showed a broken image. An image may only leave the
# repository once nothing that is served still points at it.
# Social-card crops (assets/img/og/) count too: on 15 Dec 2026 a story page's
# Open Graph and Twitter tags kept naming three crops deleted with their source
# image, so every share of it asked for a missing preview.
CARD_IMAGE_REF = re.compile(r"assets/img/(?:cards|og)/[^\"'\s?#)<>\\]+")


def served_files(root: Path = REPO_ROOT) -> list[Path]:
    """Built output readers are served: feeds, sitemaps and generated pages."""
    files = [root / "articles.json", root / "rss.xml", root / "image-sitemap.xml"]
    files += sorted((root / "articles").rglob("*.json"))
    files += sorted((root / "articles").glob("*.html"))
    files += sorted((root / "news").glob("*.html"))
    return [path for path in files if path.is_file()]


def missing_card_images(root: Path = REPO_ROOT) -> dict[str, list[str]]:
    """Card images named by served files that are not in the repository."""
    from urllib.parse import unquote

    missing: dict[str, list[str]] = {}
    for path in served_files(root):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for ref in set(CARD_IMAGE_REF.findall(text)):
            rel = unquote(ref)
            if not (root / rel).is_file():
                missing.setdefault(rel, []).append(str(path.relative_to(root)))
    return missing


def check_card_images_present() -> None:
    for rel, users in sorted(missing_card_images().items()):
        shown = ", ".join(users[:3]) + (f" and {len(users) - 3} more" if len(users) > 3 else "")
        fail(rel, f"is named by {len(users)} served file(s) ({shown}) but is not in the repository "
                  "-- keep an image until a rebuild has stopped every page pointing at it")


def check_image_provenance() -> None:
    """No image listed in image_provenance_blocklist.json (no recorded source;
    Alamy claim 15 Dec 2026) may be back in the library or on a story."""
    try:
        import image_provenance
    except Exception:  # noqa: BLE001 - run from another directory
        return
    for line in image_provenance.problems(REPO_ROOT):
        problems.append(f"image provenance: {line}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate hand-edited data files.")
    parser.add_argument("--warn-only", action="store_true",
                        help="report problems but exit 0")
    args = parser.parse_args()

    check_manual_articles()
    check_press_offices()
    check_email_story_approval()
    check_adverts()
    check_card_aliases()
    check_ward_map()
    check_live_updates()
    check_simple("manual_events.json")
    check_simple("story_blocklist.json", key=None)
    check_simple("council_roster.json", key="councillors")
    check_banned_links()
    check_self_credit_links()
    check_file_count()
    check_redirects_not_lost()
    check_card_images_present()
    check_image_provenance()

    for line in notes:
        print(f"  note   {line}")
    for line in problems:
        print(f"  ERROR  {line}", file=sys.stderr)

    if problems:
        print(f"\n{len(problems)} problem(s) found.", file=sys.stderr)
        return 0 if args.warn_only else 1
    print("\nAll data files valid.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
