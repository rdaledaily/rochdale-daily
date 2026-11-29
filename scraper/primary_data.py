#!/usr/bin/env python3
"""Primary-data sources on a rota: official records nobody else turns into news.

Why this exists
---------------
Measured 9 October 2026: a newsroom run collected 140 raw items, which merged
into 38 stories, almost all already covered; between 0 and 3 were new. The
paper is limited by supply, not by its gates. On the same day the evidence
guard began (claim_evidence.py): an automated story is published only when its
source is an ordinary HTML page on an approved official host and every claim
can be quoted from that page. Roughly three quarters of the old supply (other
outlets) can no longer publish on its own.

So new supply has to be official records, each with its own page on an approved
host. 75 candidate sources were surveyed on 9 October 2026. Most failed a hard
requirement (JavaScript-only listings, spreadsheets, logins, robots.txt, or a
host that is not approved). These passed and are built here:

  council_roadworks   rochdale.gov.uk roadworks directory     about 4-7 a week
  gazette_insolvency  The Gazette, corporate insolvency       about 2-3 a week
  written_answers     Parliament written answers naming the borough   about 1 a week when sitting
  gmca_decisions      GMCA decisions naming a borough place   under 1 a week
  ons_housing         ONS house price and rent page           1 a month

Added 19 October 2026, each measured from a GitHub runner before it was built:

  contract_notices    Find a Tender notices from borough buyers   about 2 a week
  weather_warnings    Met Office warnings that list Rochdale      seasonal; none on the day
  claimant_count      ONS claimant count for Rochdale (Nomis)     1 a month

Added 29 November 2026, each measured from a GitHub runner before it was built:

  river_levels        EA gauges on the Roch and Beal above typical range   wet spells only; 0 in the 30 days measured
  fixmystreet_weekly  weekly round-up of FixMyStreet reports            1 a week (about 12 reports a week)
  price_paid          HM Land Registry monthly price paid update        1 a month

The rota
--------
Each source has an interval (how often its listing is fetched) and a daily cap
(how many stories it may offer in one London day). Both are held in a state
file committed with the newsroom snapshot, so a source is not re-read by every
15-minute run and a backlog is released as a steady drip, not a flood. An item
is marked seen only when it is offered, so anything over the cap waits for the
next day.

This module only NOTICES that a record exists. Each record's source_url is the
official page; the pipeline fetches that page itself, grounds the rewrite on it
and fact-checks against it, exactly as it does for an Ofsted report.

No third-party dependencies. Network access is injected as `get`, so the tests
never touch the internet.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from typing import Any, Callable

try:
    from zoneinfo import ZoneInfo
    LONDON = ZoneInfo("Europe/London")
except Exception:  # pragma: no cover
    LONDON = timezone.utc

TIMEOUT = 15
SEEN_LIMIT = 3000

# source key: (interval in hours, stories offered per London day)
ROTA: dict[str, tuple[int, int]] = {
    "council_roadworks": (6, 4),
    "gazette_insolvency": (12, 2),
    "written_answers": (6, 3),
    "gmca_decisions": (12, 1),
    "ons_housing": (24, 1),
}

# Most specific first; "rochdale" last, because it is also the postal town.
BOROUGH_TOWNS = (
    "littleborough", "smithy bridge", "smallbridge", "castleton", "middleton",
    "alkrington", "firgrove", "heywood", "hopwood", "darnhill", "milnrow",
    "newhey", "wardle", "norden", "bamford", "kirkholt", "balderstone",
    "rochdale",
)
AREA_KEYS = {"smithy bridge": "smithy_bridge"}

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_MONTHS = {name: index for index, name in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"), start=1)}


def plain(value: Any) -> str:
    return _WS_RE.sub(" ", unescape(_TAG_RE.sub(" ", str(value or "")))).strip()


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def detect_town(text: str, default: str = "rochdale") -> str:
    lowered = str(text or "").lower()
    for town in BOROUGH_TOWNS:
        if re.search(rf"\b{re.escape(town)}\b", lowered):
            return AREA_KEYS.get(town, town)
    return default


def names_borough_place(text: str) -> bool:
    lowered = str(text or "").lower()
    return any(re.search(rf"\b{re.escape(town)}\b", lowered) for town in BOROUGH_TOWNS)


# --------------------------------------------------------------------------
# State and rota
# --------------------------------------------------------------------------

def load_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"sources": {}}
    if not isinstance(data, dict) or not isinstance(data.get("sources"), dict):
        return {"sources": {}}
    return data


def save_state(path: Path, state: dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _slot(state: dict[str, Any], key: str) -> dict[str, Any]:
    slot = state.setdefault("sources", {}).setdefault(key, {})
    slot.setdefault("seen", [])
    return slot


def is_due(state: dict[str, Any], key: str, now: datetime) -> bool:
    last = _slot(state, key).get("last_checked")
    if not last:
        return True
    try:
        checked = datetime.fromisoformat(str(last).replace("Z", "+00:00"))
    except ValueError:
        return True
    return now - checked >= timedelta(hours=ROTA[key][0])


def remaining_today(state: dict[str, Any], key: str, now: datetime) -> int:
    slot = _slot(state, key)
    today = now.astimezone(LONDON).strftime("%Y-%m-%d")
    if slot.get("day") != today:
        slot["day"] = today
        slot["offered_today"] = 0
    return max(0, ROTA[key][1] - int(slot.get("offered_today") or 0))


def mark_seen(state: dict[str, Any], key: str, identity: str) -> None:
    seen = _slot(state, key)["seen"]
    if identity not in seen:
        seen.append(identity)
    if len(seen) > SEEN_LIMIT:
        del seen[: len(seen) - SEEN_LIMIT]


def is_seen(state: dict[str, Any], key: str, identity: str) -> bool:
    return identity in _slot(state, key)["seen"]


def record(key: str, identity: str, *, name: str, url: str, title: str, summary: str,
           published: datetime, area: str, category: str, also_seen: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "source_key": key,
        "identity": identity,
        "also_seen": list(also_seen),
        "source_name": name,
        "source_url": url,
        "source_title": plain(title)[:160],
        "source_summary": plain(summary)[:900],
        "source_published_at": iso(published),
        "area": area,
        "category": category,
    }


# --------------------------------------------------------------------------
# Rochdale Borough Council roadworks directory
# --------------------------------------------------------------------------

ROADWORKS_LISTINGS = (
    "https://www.rochdale.gov.uk/directory/22/search-for-roadworks-in-rochdale-borough/category/140",
    "https://www.rochdale.gov.uk/directory/22/search-for-roadworks-in-rochdale-borough/category/140/2",
)
_ROADWORKS_LINK_RE = re.compile(
    r'<a[^>]+href="(?P<href>/directory-record/(?P<id>\d+)/[^"#?]+)"[^>]*>(?P<body>.*?)</a>', re.I | re.S)
_ROADWORKS_DATE_RE = re.compile(
    r"\b(?:from|on)\s+(?P<day>\d{1,2})\s+(?P<month>[A-Za-z]+)\s+(?P<year>20\d{2})\b", re.I)
# A closure is news shortly before it starts and for a day or two after. Works
# that began weeks ago are not, and works months away are offered nearer the time.
ROADWORKS_DAYS_AHEAD = 14
ROADWORKS_DAYS_BEHIND = 2


def parse_roadworks_listing(html: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    found: set[str] = set()
    for match in _ROADWORKS_LINK_RE.finditer(html or ""):
        record_id = match.group("id")
        title = plain(match.group("body"))
        if record_id in found or not title:
            continue
        found.add(record_id)
        start = None
        dated = _ROADWORKS_DATE_RE.search(title)
        if dated and dated.group("month").lower() in _MONTHS:
            try:
                start = datetime(int(dated.group("year")), _MONTHS[dated.group("month").lower()],
                                 int(dated.group("day")), tzinfo=LONDON)
            except ValueError:
                start = None
        rows.append({"id": record_id, "title": title, "start": start,
                     "url": "https://www.rochdale.gov.uk" + match.group("href")})
    return rows


ROADWORKS_LISTING_FILE = Path(__file__).resolve().parents[1] / "roadworks.json"


def save_roadworks_listing(rows: list[dict[str, Any]], now: datetime,
                           path: Path | None = None) -> None:
    """Keep the council's complete current listing for the /roadworks page.

    The news path below offers only a few notices a day; the page shows them
    all. Written only when the listing parsed to something, so a failed or
    empty fetch never blanks the page."""
    if not rows:
        return
    path = Path(path) if path is not None else ROADWORKS_LISTING_FILE  # read at call time: tests redirect it
    payload = {
        "source": "Rochdale Borough Council roadworks directory",
        "source_url": ROADWORKS_LISTINGS[0],
        "fetched_at": iso(now),
        "notices": [
            {"id": row["id"], "title": row["title"], "url": row["url"],
             "start": row["start"].date().isoformat() if row.get("start") else None,
             "area": detect_town(row["title"])}
            for row in rows
        ],
    }
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    except OSError:
        pass


def council_roadworks(get: Callable[..., Any], state: dict[str, Any], now: datetime, limit: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
    key = "council_roadworks"
    rows: list[dict[str, Any]] = []
    for url in ROADWORKS_LISTINGS:
        response = get(url, timeout=TIMEOUT)
        response.raise_for_status()
        page = parse_roadworks_listing(response.text)
        rows.extend(page)
        if len(page) < 50:      # the directory lists fifty to a page
            break
    save_roadworks_listing(rows, now)
    today = now.astimezone(LONDON).replace(hour=0, minute=0, second=0, microsecond=0)
    stats = {"listed": len(rows), "already_seen": 0, "started_long_ago": 0, "too_far_ahead": 0, "undated": 0, "in_window": 0}
    wanted: list[dict[str, Any]] = []
    for row in rows:
        if is_seen(state, key, row["id"]):
            stats["already_seen"] += 1
            continue
        if row["start"] is None:
            stats["undated"] += 1
            continue
        days = (row["start"] - today).days
        if days < -ROADWORKS_DAYS_BEHIND:
            stats["started_long_ago"] += 1
            mark_seen(state, key, row["id"])     # never news now; stop re-reading it
            continue
        if days > ROADWORKS_DAYS_AHEAD:
            stats["too_far_ahead"] += 1          # left unseen: offered nearer the time
            continue
        stats["in_window"] += 1
        wanted.append(row)
    wanted.sort(key=lambda row: row["start"])    # soonest first
    out = [record(
        key, row["id"], name="Rochdale Borough Council", url=row["url"], title=row["title"],
        summary=f"Rochdale Borough Council roadworks notice: {row['title']}.",
        published=now, area=detect_town(row["title"]), category="traffic",
    ) for row in wanted[:limit]]
    return out, stats


# --------------------------------------------------------------------------
# The Gazette: corporate insolvency notices for the borough
# --------------------------------------------------------------------------

GAZETTE_FEED = "https://www.thegazette.co.uk/insolvency/notice/data.json"
# Company notices that record something that HAS happened. Deliberately left
# out: petitions to wind up (2450), which are a creditor's application and not
# an outcome, and every notice about a private individual (bankruptcy 25xx,
# deceased estates 29xx). The paper does not report people's personal insolvency.
GAZETTE_NOTICE_CODES = {
    "2441": "Resolutions for Winding-up",
    "2443": "Appointment of Liquidators",
    "2452": "Winding-Up Orders",
}
GAZETTE_LOOKBACK_DAYS = 10
GAZETTE_NOTICE_PAGE = "https://www.thegazette.co.uk/notice/{notice_id}"

# Why the notice page is read before a story is offered (30 October 2026).
# The feed's local-authority filter matches ANY address in a notice, including
# the liquidator's. A Rochdale insolvency firm (PO Box, OL16) therefore pulls in
# its clients from all over the country: measured on the feed for 20-30 October,
# 12 notices listed, 7 of them companies registered and trading elsewhere
# (Elland, Chorley, Oxford, Malvern, Newcastle, Hartlepool), and one of them,
# Hilton Process Solutions of Elland, was published as Rochdale news. The feed's
# own copy of the notice text is cut short with an ellipsis, so it cannot be
# trusted to contain the company's addresses; the notice page always does.
#
# Rule: a notice is borough news only when the COMPANY's registered office or
# trading address carries a borough postcode. Liquidator and office-holder
# addresses are never read. A notice whose company address cannot be found is
# reported as a shortfall, not guessed at.
POSTCODE_DISTRICT_AREAS = {
    "OL10": "heywood",
    "OL11": "rochdale",
    "OL12": "rochdale",      # includes Whitworth, which the paper covers
    "OL15": "littleborough",
    "OL16": "rochdale",
    "M24": "middleton",
}
# One list for every source that tests an address (also Find a Tender buyers).
BOROUGH_POSTCODE_DISTRICTS = set(POSTCODE_DISTRICT_AREAS)
_COMPANY_ADDRESS_LABEL_RE = re.compile(
    r"(?<!former )(?<!previous )\b(?:principal trading address|trading address|"
    r"registered office(?: address)?|registered address|company address)\b\s*:?", re.I)
# Where a company address ends: the next field of the notice, above all the
# office holder's details, which must never be read as the company's address.
_COMPANY_ADDRESS_END_RE = re.compile(
    r"\b(?:liquidators?|joint liquidators?|office[- ]holders?|insolvency practitioners?|ip no|ip number|"
    r"nature of business|type of liquidation|date of appointment|by whom appointed|telephone|tel|"
    r"e-?mail|further details|company number|name of company|previous names?|trading names?|former|"
    r"principal trading address|trading address|registered office|registered address|company address)\b", re.I)
_POSTCODE_RE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\s*(\d[A-Z]{2})\b", re.I)


def gazette_company_addresses(page_html: str) -> list[dict[str, str]]:
    """The company's own addresses in a Gazette notice page, each with its postcode district."""
    text = plain(page_html)
    found: list[dict[str, str]] = []
    for label in _COMPANY_ADDRESS_LABEL_RE.finditer(text):
        segment = text[label.end(): label.end() + 250]
        end = _COMPANY_ADDRESS_END_RE.search(segment)
        if end:
            segment = segment[: end.start()]
        postcode = _POSTCODE_RE.search(segment)
        if not postcode:
            continue
        address = segment[: postcode.end()].strip(" ,;:-")
        if any(item["address"] == address for item in found):
            continue
        found.append({"address": address, "district": postcode.group(1).upper(),
                      "postcode": f"{postcode.group(1)} {postcode.group(2)}".upper()})
    return found


def gazette_borough_address(addresses: list[dict[str, str]]) -> dict[str, str] | None:
    for item in addresses:
        if item["district"] in BOROUGH_POSTCODE_DISTRICTS:
            return item
    return None


def _company_key(name: str) -> str:
    return "company:" + re.sub(r"[^a-z0-9]+", "", str(name or "").lower())


def gazette_insolvency(get: Callable[..., Any], state: dict[str, Any], now: datetime, limit: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
    key = "gazette_insolvency"
    today = now.astimezone(LONDON)
    response = get(GAZETTE_FEED, params={
        "location-local-authority-1": "rochdale",
        "start-publish-date": (today - timedelta(days=GAZETTE_LOOKBACK_DAYS)).strftime("%Y-%m-%d"),
        "end-publish-date": today.strftime("%Y-%m-%d"),
        "results-page-size": "50",
        "sort-by": "latest-date",
    }, timeout=TIMEOUT)
    response.raise_for_status()
    entries = response.json().get("entry") or []
    if isinstance(entries, dict):
        entries = [entries]
    stats = {"listed": len(entries), "other_notice_types": 0, "already_seen": 0, "new": 0,
             "outside_borough": 0, "no_company_address": 0, "notice_unreadable": 0}
    out: list[dict[str, Any]] = []
    offered_companies: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        code = str(entry.get("f:notice-code") or "")
        if code not in GAZETTE_NOTICE_CODES:
            stats["other_notice_types"] += 1
            continue
        notice_id = str(entry.get("id") or "").rstrip("/").rsplit("/", 1)[-1]
        company = plain(entry.get("title"))
        if not notice_id.isdigit() or not company:
            continue
        company_key = _company_key(company)
        # One company produces two or three notices; it is one story.
        if is_seen(state, key, notice_id) or is_seen(state, key, company_key) or company_key in offered_companies:
            stats["already_seen"] += 1
            mark_seen(state, key, notice_id)
            continue
        stats["new"] += 1
        if len(out) >= limit:
            continue
        url = GAZETTE_NOTICE_PAGE.format(notice_id=notice_id)
        try:
            page = get(url, timeout=TIMEOUT)
            page.raise_for_status()
            page_html = page.text or ""
        except Exception:
            # Not marked seen: it is read again on the next interval.
            stats["notice_unreadable"] += 1
            continue
        addresses = gazette_company_addresses(page_html)
        if not addresses:
            stats["no_company_address"] += 1
            mark_seen(state, key, notice_id)
            continue
        local = gazette_borough_address(addresses)
        if local is None:
            # The company is elsewhere; only its liquidator's address named the borough.
            stats["outside_borough"] += 1
            mark_seen(state, key, notice_id)
            mark_seen(state, key, company_key)
            continue
        offered_companies.add(company_key)
        try:
            published = datetime.fromisoformat(str(entry.get("published"))).replace(tzinfo=LONDON)
        except ValueError:
            published = now
        kind = GAZETTE_NOTICE_CODES[code]
        area = detect_town(local["address"], default=POSTCODE_DISTRICT_AREAS[local["district"]])
        out.append(record(
            key, notice_id, name="The Gazette", url=url,
            title=f"{company}: {kind}",
            summary=f"Official notice in The Gazette ({kind}). Company address: {local['address']}. "
                    f"{plain(entry.get('content'))}",
            published=published, area=area, category="business",
            also_seen=(company_key,),
        ))
    return out, stats


# --------------------------------------------------------------------------
# Parliament: written answers to the borough's MPs
# --------------------------------------------------------------------------

QUESTIONS_API = "https://questions-statements-api.parliament.uk/api/writtenquestions/questions"
# Member IDs and constituencies verified against the Members API, 9 October 2026.
# This list must be checked after every general election or by-election.
LOCAL_MPS = (
    {"member_id": 5071, "name": "Paul Waugh", "seat": "Rochdale", "area": "rochdale"},
    {"member_id": 5084, "name": "Elsie Blundell", "seat": "Heywood and Middleton North", "area": "heywood"},
)
QUESTIONS_LOOKBACK_DAYS = 14


def written_answers(get: Callable[..., Any], state: dict[str, Any], now: datetime, limit: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
    key = "written_answers"
    since = (now.astimezone(LONDON) - timedelta(days=QUESTIONS_LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    stats = {"listed": 0, "unanswered_or_holding": 0, "not_about_the_borough": 0, "already_seen": 0, "new": 0}
    fresh: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for mp in LOCAL_MPS:
        response = get(QUESTIONS_API, params={
            "askingMemberId": str(mp["member_id"]), "answeredWhenFrom": since, "take": "40",
        }, timeout=TIMEOUT)
        response.raise_for_status()
        for item in response.json().get("results") or []:
            value = item.get("value") if isinstance(item, dict) else None
            if not isinstance(value, dict):
                continue
            stats["listed"] += 1
            uin = str(value.get("uin") or "").strip()
            tabled = str(value.get("dateTabled") or "")[:10]
            answered = str(value.get("dateAnswered") or "")[:10]
            if (not uin or not tabled or not answered or not plain(value.get("heading"))
                    or not plain(value.get("answerText"))
                    or value.get("isWithdrawn") or value.get("answerIsHolding")):
                stats["unanswered_or_holding"] += 1
                continue
            identity = f"{tabled}/{uin}"
            if is_seen(state, key, identity):
                stats["already_seen"] += 1
                continue
            # An MP asks about everything from water bills to prisons. Only an
            # exchange that names a place in the borough is local news, and
            # only that can pass the paper's locality rule.
            exchange = " ".join(plain(value.get(field)) for field in ("heading", "questionText", "answerText"))
            if not names_borough_place(exchange):
                stats["not_about_the_borough"] += 1
                mark_seen(state, key, identity)
                continue
            stats["new"] += 1
            fresh.append((answered, mp, value))
    fresh.sort(key=lambda row: row[0], reverse=True)       # newest answer first
    out: list[dict[str, Any]] = []
    for answered, mp, value in fresh[:limit]:
        tabled = str(value["dateTabled"])[:10]
        uin = str(value["uin"]).strip()
        department = plain(value.get("answeringBodyName")) or "the government"
        try:
            published = datetime.fromisoformat(answered).replace(tzinfo=LONDON)
        except ValueError:
            published = now
        out.append(record(
            key, f"{tabled}/{uin}", name="UK Parliament",
            url=f"https://questions-statements.parliament.uk/written-questions/detail/{tabled}/{uin}",
            title=f"{mp['seat']} MP {mp['name']} gets written answer on {plain(value.get('heading'))}",
            summary=(f"{mp['name']}, MP for {mp['seat']}, asked: {plain(value.get('questionText'))} "
                     f"{department} answered: {plain(value.get('answerText'))}"),
            published=published, area=mp["area"], category="politics",
        ))
    return out, stats


# --------------------------------------------------------------------------
# Greater Manchester Combined Authority decisions naming a borough place
# --------------------------------------------------------------------------

GMCA_HOST = "https://democracy.greatermanchester-ca.gov.uk"
GMCA_RSS = GMCA_HOST + "/mgRss.aspx?XXR=0&M=0"
_RSS_ITEM_RE = re.compile(r"<item\b[^>]*>(?P<body>.*?)</item>", re.I | re.S)
_RSS_FIELD_RE = {name: re.compile(rf"<{name}\b[^>]*>(?P<v>.*?)</{name}>", re.I | re.S) for name in ("title", "link", "pubDate", "category")}
_GMCA_DECISION_RE = re.compile(r"ieDecisionDetails\.aspx\?(?:[^\"'<>\s]*?&(?:amp;)?)?ID=(?P<id>\d+)", re.I)
_CDATA_RE = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)


def _rss_field(body: str, name: str) -> str:
    match = _RSS_FIELD_RE[name].search(body)
    if not match:
        return ""
    return plain(_CDATA_RE.sub(lambda m: m.group(1), match.group("v")))


def gmca_decisions(get: Callable[..., Any], state: dict[str, Any], now: datetime, limit: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
    key = "gmca_decisions"
    response = get(GMCA_RSS, timeout=TIMEOUT)
    response.raise_for_status()
    stats = {"listed": 0, "not_decisions": 0, "no_borough_place": 0, "already_seen": 0, "new": 0}
    out: list[dict[str, Any]] = []
    in_this_feed: set[str] = set()
    for item in _RSS_ITEM_RE.finditer(response.text or ""):
        body = item.group("body")
        stats["listed"] += 1
        decision = _GMCA_DECISION_RE.search(body)
        if not decision:
            stats["not_decisions"] += 1
            continue
        decision_id = decision.group("id")
        if decision_id in in_this_feed:      # the feed repeats a decision once per signatory
            continue
        in_this_feed.add(decision_id)
        title = _rss_field(body, "title")
        if is_seen(state, key, decision_id):
            stats["already_seen"] += 1
            continue
        if not names_borough_place(title):
            stats["no_borough_place"] += 1
            mark_seen(state, key, decision_id)
            continue
        stats["new"] += 1
        if len(out) >= limit:
            continue
        out.append(record(
            key, decision_id, name="Greater Manchester Combined Authority",
            url=f"{GMCA_HOST}/ieDecisionDetails.aspx?ID={decision_id}",
            title=f"GMCA decision: {title}",
            summary=f"Decision published by the Greater Manchester Combined Authority: {title}.",
            published=now, area=detect_town(title), category="politics",
        ))
    return out, stats


# --------------------------------------------------------------------------
# ONS: house prices and private rents in Rochdale (monthly)
# --------------------------------------------------------------------------

ONS_HOUSING_URL = "https://www.ons.gov.uk/visualisations/housingpriceslocal/E08000005/"
_ONS_UPDATED_RE = re.compile(r"Last updated:\s*(?P<date>\d{1,2}\s+[A-Za-z]+\s+20\d{2})")
_ONS_PRICE_RE = re.compile(r"The average house price in Rochdale was[^.]*?\d[^.]*\.(?:\d[^.]*\.)?")
_ONS_RENT_RE = re.compile(r"Private rents (?:rose|fell|were unchanged)[^.]*?\d[^.]*\.(?:\d[^.]*\.)?")
_SCRIPT_RE = re.compile(r"<(script|style)\b.*?</\1>", re.I | re.S)


def ons_housing(get: Callable[..., Any], state: dict[str, Any], now: datetime, limit: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
    key = "ons_housing"
    response = get(ONS_HOUSING_URL, timeout=TIMEOUT)
    response.raise_for_status()
    text = plain(_SCRIPT_RE.sub(" ", response.text or ""))
    updated = _ONS_UPDATED_RE.search(text)
    price = _ONS_PRICE_RE.search(text)
    stats = {"listed": 1 if updated else 0, "already_seen": 0, "new": 0}
    if not updated or not price:
        # The page changed shape. Say nothing rather than guess a figure.
        stats["unreadable"] = 1
        return [], stats
    stamp = _WS_RE.sub("-", updated.group("date").strip().lower())
    if is_seen(state, key, stamp):
        stats["already_seen"] = 1
        return [], stats
    stats["new"] = 1
    if limit < 1:
        return [], stats
    rent = _ONS_RENT_RE.search(text)
    summary = price.group(0) + (" " + rent.group(0) if rent else "")
    # The address is the same every month. The fragment makes each month's
    # release a different source to the rewrite ledger, as the FSA roundup does.
    return [record(
        key, stamp, name="Office for National Statistics", url=f"{ONS_HOUSING_URL}#updated-{stamp}",
        title=f"Rochdale house prices and rents: ONS figures updated {updated.group('date')}",
        summary=summary, published=now, area="rochdale", category="business",
    )], stats


# --------------------------------------------------------------------------
# Find a Tender: contracts the borough's public bodies put out and award
# --------------------------------------------------------------------------
#
# Measured 19 October 2026 from a GitHub runner: the national OCDS feed carries
# about 1,300 releases a day (100 releases covered two hours). In 1.5 days it
# held four from borough bodies -- two Rochdale Borough Council notices (a
# school render contract in Middleton, a homelessness prevention service) and
# two from Hopwood Hall College. The service answers 429 after about twenty
# quick requests, so pages are fetched with a pause between them.
#
# A buyer is local only when its own registered address is in a borough
# postcode district. Matching any party or address anywhere in the release
# produced false positives in the measurement (a Salford housing body; a
# Belfast bus contract won by a supplier with "Bamford" in its name).

FTS_API = "https://www.find-tender.service.gov.uk/api/1.0/ocdsReleasePackages"
FTS_NOTICE = "https://www.find-tender.service.gov.uk/Notice/"
FTS_FIRST_LOOKBACK_HOURS = 48
FTS_MAX_PAGES = 30
FTS_PAUSE_SECONDS = 2.5
# Only notices that tell a reader something has started or been decided.
FTS_STORY_TAGS = {"tender": "invites bids", "award": "awards contract"}
_FTS_ID_RE = re.compile(r"^\d{6}-20\d{2}$")


def _postcode_district(postcode: Any) -> str:
    text = str(postcode or "").upper().strip()
    return text.split()[0] if " " in text else text[:-3].strip() if len(text) > 4 else text


def _buyer_party(release: dict[str, Any]) -> dict[str, Any]:
    buyer_id = str((release.get("buyer") or {}).get("id") or "")
    for party in release.get("parties") or []:
        if not isinstance(party, dict):
            continue
        if (buyer_id and str(party.get("id")) == buyer_id) or "buyer" in (party.get("roles") or []):
            return party
    return {}


def is_borough_buyer(release: dict[str, Any]) -> bool:
    """The buyer's own address is in the borough.

    A buyer with no postcode at all counts only when its own name carries a
    borough place ("Rochdale Borough Council"); a postcode elsewhere always
    wins over a name.
    """
    party = _buyer_party(release)
    address = party.get("address") or {}
    district = _postcode_district(address.get("postalCode"))
    if district:
        return district in BOROUGH_POSTCODE_DISTRICTS
    name = plain(party.get("name") or (release.get("buyer") or {}).get("name"))
    return names_borough_place(name)


def _money(value: Any) -> str:
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return ""
    return f"£{amount:,.0f}"


def describe_release(release: dict[str, Any]) -> tuple[str, str, str] | None:
    """(story kind, title, summary) built only from fields in the notice."""
    tags = set(release.get("tag") or [])
    kind = "award" if "award" in tags else "tender" if "tender" in tags else ""
    if not kind:
        return None
    buyer = plain((release.get("buyer") or {}).get("name")) or plain(_buyer_party(release).get("name"))
    tender = release.get("tender") or {}
    subject = plain(tender.get("title"))
    facts: list[str] = []
    if kind == "award":
        awards = [a for a in release.get("awards") or [] if isinstance(a, dict)]
        if not subject and awards:
            subject = plain(awards[0].get("title"))
        for award in awards[:3]:
            suppliers = ", ".join(plain(s.get("name")) for s in award.get("suppliers") or [] if plain(s.get("name")))
            value = award.get("value") or {}
            line = plain(award.get("title")) or subject
            if suppliers:
                line += f" awarded to {suppliers}"
            if _money(value.get("amount")):
                line += f", value {_money(value.get('amount'))} excluding VAT"
            period = award.get("contractPeriod") or {}
            if period.get("startDate") and period.get("endDate"):
                line += f", running {str(period['startDate'])[:10]} to {str(period['endDate'])[:10]}"
            facts.append(line + ".")
    else:
        value = tender.get("value") or {}
        if _money(value.get("amount")):
            facts.append(f"Estimated value {_money(value.get('amount'))}.")
        period = tender.get("tenderPeriod") or {}
        if period.get("endDate"):
            facts.append(f"Bids close {str(period['endDate'])[:10]}.")
    if not buyer or not subject:
        return None
    description = plain(tender.get("description"))
    summary = (f"Notice published on Find a Tender by {buyer}: {subject}. " + " ".join(facts)
               + (f" {description}" if description else ""))
    return kind, f"{buyer} {FTS_STORY_TAGS[kind]}: {subject}", summary


def _pause(seconds: float) -> None:
    import time
    time.sleep(seconds)


def contract_notices(get: Callable[..., Any], state: dict[str, Any], now: datetime, limit: int,
                     pause: Callable[[float], None] | None = None) -> tuple[list[dict[str, Any]], dict[str, int]]:
    key = "contract_notices"
    pause = pause or _pause
    slot = _slot(state, key)
    since = slot.get("read_until")
    try:
        start = datetime.fromisoformat(str(since).replace("Z", "+00:00")) if since else None
    except ValueError:
        start = None
    if start is None or now - start > timedelta(hours=FTS_FIRST_LOOKBACK_HOURS):
        start = now - timedelta(hours=FTS_FIRST_LOOKBACK_HOURS)
    window = {"updatedFrom": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
              "updatedTo": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"), "limit": "100"}
    stats = {"pages": 0, "releases": 0, "borough_buyer": 0, "not_story_type": 0, "already_seen": 0,
             "new": 0, "complete": 0}
    wanted: list[tuple[str, dict[str, Any], tuple[str, str, str]]] = []
    url, params = FTS_API, window
    while url and stats["pages"] < FTS_MAX_PAGES:
        if stats["pages"]:
            pause(FTS_PAUSE_SECONDS)
        response = get(url, params=params, timeout=TIMEOUT) if params else get(url, timeout=TIMEOUT)
        if getattr(response, "status_code", 200) == 429:
            break                                   # rate limited: keep what was read, try the rest next run
        response.raise_for_status()
        payload = response.json()
        stats["pages"] += 1
        for release in payload.get("releases") or []:
            if not isinstance(release, dict):
                continue
            stats["releases"] += 1
            if not is_borough_buyer(release):
                continue
            stats["borough_buyer"] += 1
            notice_id = str(release.get("id") or "")
            described = describe_release(release)
            if not _FTS_ID_RE.match(notice_id) or described is None:
                stats["not_story_type"] += 1
                continue
            if is_seen(state, key, notice_id):
                stats["already_seen"] += 1
                continue
            stats["new"] += 1
            wanted.append((notice_id, release, described))
        next_url = (payload.get("links") or {}).get("next")
        url, params = (next_url, None) if next_url else (None, None)
    if url is None:
        stats["complete"] = 1
        slot["read_until"] = iso(now)        # only a complete crawl moves the window on
    wanted.sort(key=lambda row: str(row[1].get("date") or ""))       # oldest first: a fair drip
    out = []
    for notice_id, release, (kind, title, summary) in wanted[:limit]:
        try:
            published = datetime.fromisoformat(str(release.get("date")))
        except ValueError:
            published = now
        locality = plain(((_buyer_party(release).get("address") or {}).get("locality")))
        out.append(record(
            key, notice_id, name="Find a Tender", url=FTS_NOTICE + notice_id, title=title, summary=summary,
            published=published, area=detect_town(f"{title} {locality}"), category="business",
        ))
    return out, stats


# --------------------------------------------------------------------------
# Met Office severe weather warnings that name Rochdale
# --------------------------------------------------------------------------
#
# Measured 19 October 2026: the regional North West England feed was empty
# while the UK feed carried four warnings, each listing the local authorities
# it covers ("... Bristol, Cornwall, Devon ... valid from 2300 Thu 22 Oct to
# 1100 Fri 23 Oct"). A warning is the borough's news only when Rochdale is in
# that list, so the UK feed is read and filtered on the named authority.

MET_OFFICE_WARNINGS_RSS = "https://www.metoffice.gov.uk/public/data/PWSCache/WarningsRSS/Region/UK"
_ITEM_DESCRIPTION_RE = re.compile(r"<description\b[^>]*>(?P<v>.*?)</description>", re.I | re.S)
_WARNING_ID_RE = re.compile(r"[?&](?:amp;)?id=(?P<id>[0-9a-f-]{20,})", re.I)
_WARNING_TITLE_RE = re.compile(r"^(?P<colour>Yellow|Amber|Red) warning of (?P<hazard>.+?) affecting ", re.I)


def weather_warnings(get: Callable[..., Any], state: dict[str, Any], now: datetime, limit: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
    key = "weather_warnings"
    response = get(MET_OFFICE_WARNINGS_RSS, timeout=TIMEOUT)
    response.raise_for_status()
    stats = {"listed": 0, "not_rochdale": 0, "already_seen": 0, "new": 0}
    out: list[dict[str, Any]] = []
    in_this_feed: set[str] = set()
    for item in _RSS_ITEM_RE.finditer(response.text or ""):
        body = item.group("body")
        stats["listed"] += 1
        title = _rss_field(body, "title")
        link = _rss_field(body, "link")
        match = _ITEM_DESCRIPTION_RE.search(body)
        description = plain(_CDATA_RE.sub(lambda m: m.group(1), match.group("v"))) if match else ""
        # The authority list follows the first colon and ends at "valid from";
        # Rochdale must be one of its entries, not merely part of one.
        authorities = description.split(":", 1)[1] if ":" in description else ""
        authorities = authorities.split(" valid from", 1)[0]
        if "Rochdale" not in {part.strip() for part in authorities.split(",")}:
            stats["not_rochdale"] += 1
            continue
        warning = _WARNING_ID_RE.search(link)
        colour = _WARNING_TITLE_RE.match(title)
        if not warning or not colour:
            continue
        # The same warning is repeated once per region; an upgrade or a new
        # validity period is a new story.
        validity = description.rsplit("valid from", 1)[-1].strip() if "valid from" in description else ""
        identity = f"{warning.group('id')}:{colour.group('colour').lower()}:{validity}"
        if identity in in_this_feed:
            continue
        in_this_feed.add(identity)
        if is_seen(state, key, identity):
            stats["already_seen"] += 1
            continue
        stats["new"] += 1
        if len(out) >= limit:
            continue
        try:
            published = datetime.strptime(_rss_field(response.text, "pubDate"), "%a, %d %b %Y %H:%M:%S %Z").replace(tzinfo=timezone.utc)
        except ValueError:
            published = now
        hazard = colour.group("hazard")
        out.append(record(
            key, identity, name="Met Office", url=link.replace("&amp;", "&"),
            title=f"{colour.group('colour').title()} Met Office warning of {hazard} covers Rochdale",
            summary=f"Met Office severe weather warning: {description}",
            published=published, area="rochdale", category="environment",
        ))
    return out, stats


# --------------------------------------------------------------------------
# ONS claimant count for Rochdale (monthly, via Nomis)
# --------------------------------------------------------------------------
#
# Measured 19 October 2026 from a GitHub runner: Nomis dataset NM_162_1,
# geography 1778385128 (Rochdale, E08000005) returned June 8,510 (5.8%),
# July 8,485 (5.8%), August 8,675 (6.0%). One story when a new month appears.

NOMIS_CLAIMANTS_CSV = "https://www.nomisweb.co.uk/api/v01/dataset/NM_162_1.data.csv"
NOMIS_ROCHDALE = "1778385128"
NOMIS_PROFILE_PAGE = "https://www.nomisweb.co.uk/reports/lmp/la/1946157091/report.aspx"


def parse_claimants_csv(text: str) -> list[dict[str, Any]]:
    """Rows of {month, count, rate}, oldest first. Months missing a figure are dropped."""
    import csv
    import io
    months: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for row in csv.DictReader(io.StringIO(text or "")):
        month = str(row.get("DATE_NAME") or "").strip()
        if row.get("GEOGRAPHY_CODE") != "E08000005" or not month:
            continue
        if month not in months:
            months[month] = {"month": month}
            order.append(month)
        value = str(row.get("OBS_VALUE") or "").strip()
        measure = str(row.get("MEASURE_NAME") or "").lower()
        try:
            number = float(value)
        except ValueError:
            continue
        if measure == "claimant count":
            months[month]["count"] = int(number)
        elif "proportion" in measure:
            months[month]["rate"] = number
    return [months[m] for m in order if "count" in months[m]]


def claimant_count(get: Callable[..., Any], state: dict[str, Any], now: datetime, limit: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
    key = "claimant_count"
    response = get(NOMIS_CLAIMANTS_CSV, params={
        "geography": NOMIS_ROCHDALE, "date": "latestMINUS12-latest", "gender": "0", "age": "0",
        "measure": "1,2", "measures": "20100",
        "select": "date_name,geography_name,geography_code,measure_name,obs_value",
    }, timeout=TIMEOUT)
    response.raise_for_status()
    rows = parse_claimants_csv(response.text)
    stats = {"months": len(rows), "already_seen": 0, "new": 0}
    if len(rows) < 2:
        stats["unreadable"] = 1           # no comparison possible: say nothing
        return [], stats
    latest, previous = rows[-1], rows[-2]
    identity = latest["month"].lower().replace(" ", "-")
    if is_seen(state, key, identity):
        stats["already_seen"] = 1
        return [], stats
    stats["new"] = 1
    if limit < 1:
        return [], stats
    change = latest["count"] - previous["count"]
    direction = "rose" if change > 0 else "fell" if change < 0 else "was unchanged"
    moved = f" by {abs(change):,}" if change else ""
    sentences = [
        f"The number of people claiming unemployment-related benefits in Rochdale {direction}{moved} "
        f"to {latest['count']:,} in {latest['month']}, from {previous['count']:,} in {previous['month']}.",
    ]
    if "rate" in latest:
        sentences.append(f"That is {latest['rate']:.1f}% of residents aged 16 to 64"
                         + (f", compared with {previous['rate']:.1f}% the month before." if "rate" in previous else "."))
    year_ago = rows[0] if len(rows) >= 13 else None
    if year_ago:
        sentences.append(f"A year earlier, in {year_ago['month']}, the figure was {year_ago['count']:,}.")
    sentences.append("The claimant count is published by the Office for National Statistics through Nomis; "
                     "the latest month is provisional and can be revised.")
    return [record(
        key, identity, name="Office for National Statistics (Nomis)",
        url=f"{NOMIS_PROFILE_PAGE}#claimants-{identity}",
        title=f"Rochdale claimant count {direction} in {latest['month']}",
        summary=" ".join(sentences), published=now, area="rochdale", category="business",
    )], stats


# --------------------------------------------------------------------------
# Environment Agency river levels on the borough's own gauges
# --------------------------------------------------------------------------
#
# Measured 29 November 2026 from a GitHub runner: 34 level gauges within 12 km.
# The borough's are below. A gauge is news when its latest reading is above the
# top of the range the Environment Agency itself calls typical for that gauge
# (stageScale.typicalRangeHigh). No threshold is invented: a gauge whose record
# carries none is reported as "no_threshold" and offers nothing. In the 30 days
# to 29 November no borough gauge went above its typical range, so this is a
# wet-weather source, not a daily one. Flood warnings stay with the separate
# Environment Agency collector in scraper.py.

EA_BASE = "https://environment.data.gov.uk/flood-monitoring"
BOROUGH_GAUGES: dict[str, str] = {
    "690203": "rochdale",        # River Roch at Rochdale
    "690206": "littleborough",   # River Roch at Littleborough
    "690207": "smallbridge",     # River Roch at Albert Royds Bridge
    "690200": "newhey",          # River Beal at Beal Bridge
    "690201": "milnrow",         # River Beal at Station Road
    "690211": "rochdale",        # Featherstall Brook
}


def _first(item: Any) -> dict[str, Any]:
    if isinstance(item, list):
        item = item[0] if item else {}
    return item if isinstance(item, dict) else {}


def river_levels(get: Callable[..., Any], state: dict[str, Any], now: datetime, limit: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
    key = "river_levels"
    stats = {"gauges": len(BOROUGH_GAUGES), "read": 0, "no_threshold": 0, "unreadable": 0,
             "within_typical_range": 0, "above_typical_range": 0, "already_seen": 0, "new": 0}
    out: list[dict[str, Any]] = []
    today = now.astimezone(LONDON).strftime("%Y-%m-%d")
    for ref, area in BOROUGH_GAUGES.items():
        try:
            meta = get(f"{EA_BASE}/id/stations/{ref}", timeout=30)   # measured: 15s times out
            meta.raise_for_status()
            station = _first(meta.json().get("items"))
            latest = get(f"{EA_BASE}/id/stations/{ref}/readings", params={"latest": ""}, timeout=30)
            latest.raise_for_status()
            readings = [r for r in (latest.json().get("items") or []) if isinstance(r, dict)
                        and isinstance(r.get("value"), (int, float)) and "level" in str(r.get("measure", "")).lower()]
        except Exception:  # one gauge failing never hides the others
            stats["unreadable"] += 1
            continue
        stats["read"] += 1
        scale = station.get("stageScale") if isinstance(station.get("stageScale"), dict) else {}
        high = scale.get("typicalRangeHigh")
        if not isinstance(high, (int, float)) or not readings:
            stats["no_threshold" if not isinstance(high, (int, float)) else "unreadable"] += 1
            continue
        reading = readings[0]
        value = float(reading["value"])
        if value <= high:
            stats["within_typical_range"] += 1
            continue
        stats["above_typical_range"] += 1
        identity = f"{ref}:{today}"          # at most one story per gauge per London day
        if is_seen(state, key, identity):
            stats["already_seen"] += 1
            continue
        stats["new"] += 1
        if len(out) >= limit:
            continue
        try:
            measured = datetime.fromisoformat(str(reading.get("dateTime")).replace("Z", "+00:00"))
        except ValueError:
            measured = now
        label = plain(station.get("label")) or ref
        river = plain(station.get("riverName")) or "The river"
        when = measured.astimezone(LONDON).strftime("%H:%M on %d %B %Y").lstrip("0")
        record_max = _first(scale.get("maxOnRecord")).get("value") if isinstance(scale.get("maxOnRecord"), (dict, list)) else None
        sentences = [
            f"{river} at the Environment Agency's {label} gauge measured {value:.2f}m at {when}, "
            f"above the top of its typical range of {float(high):.2f}m.",
        ]
        low = scale.get("typicalRangeLow")
        if isinstance(low, (int, float)):
            sentences.append(f"The Environment Agency gives the gauge's typical range as {float(low):.2f}m to {float(high):.2f}m.")
        if isinstance(record_max, (int, float)):
            sentences.append(f"The highest level on record at this gauge is {float(record_max):.2f}m.")
        sentences.append("A reading above the typical range is not itself a flood warning; "
                         "warnings are issued separately by the Environment Agency. "
                         "This uses Environment Agency flood and river level data from the real-time data API (Beta).")
        out.append(record(
            key, identity, name="Environment Agency",
            url=f"https://check-for-flooding.service.gov.uk/station/{ref}#{today}",
            title=f"{river} above its usual level at {label}",
            summary=" ".join(sentences), published=measured, area=area, category="environment",
        ))
    return out, stats


# --------------------------------------------------------------------------
# FixMyStreet: a weekly round-up of street problems residents reported
# --------------------------------------------------------------------------
#
# Measured 29 November 2026: fixmystreet.com robots.txt disallows only /photo/
# and /report/new (crawl-delay 3); the Rochdale feed carries the latest 20
# reports, about 1.7 a day. Single reports are not stories, so reports are
# banked as they appear and published once a week as a round-up of the
# previous Monday-to-Sunday.
#
# Privacy: residents' own words are NEVER used. They contain house numbers,
# vehicle registrations and postcodes (seen in the real feed). Only the
# category FixMyStreet assigns and the "nearest road" line OpenStreetMap
# generates are kept, with any leading house number removed.

FMS_RSS = "https://www.fixmystreet.com/rss/reports/Rochdale"
FMS_PAGE = "https://www.fixmystreet.com/reports/Rochdale"
_FMS_NEAREST_RE = re.compile(r"automatically generated by OpenStreetMap\):\s*(?P<v>[^<\n]+)", re.I)
_FMS_ID_RE = re.compile(r"/report/(?P<id>\d+)")
FMS_MIN_REPORTS = 5   # a week with fewer is reported as thin and published as nothing


def fms_nearest_road(description: str) -> tuple[str, str]:
    """(road, place) from FixMyStreet's OpenStreetMap line; never the resident's text."""
    match = _FMS_NEAREST_RE.search(unescape(unescape(description or "")))
    if not match:
        return "", ""
    parts = [p.strip() for p in match.group("v").split(",") if p.strip()]
    while parts and re.fullmatch(r"[\d\-/ ]+[a-z]?", parts[0], re.I):   # drop "430" and the like
        parts.pop(0)
    road = parts[0] if parts else ""
    place = detect_town(" ".join(parts[1:]), default="rochdale")
    return road, place


def _week_key(moment: datetime) -> str:
    year, week, _ = moment.astimezone(LONDON).isocalendar()
    return f"{year}-W{week:02d}"


def fixmystreet_weekly(get: Callable[..., Any], state: dict[str, Any], now: datetime, limit: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
    key = "fixmystreet_weekly"
    slot = _slot(state, key)
    bank: dict[str, dict[str, str]] = slot.setdefault("bank", {})
    response = get(FMS_RSS, timeout=TIMEOUT)
    response.raise_for_status()
    stats = {"listed": 0, "banked_new": 0, "banked_total": 0, "weeks_ready": 0, "thin_weeks": 0,
             "incomplete_weeks": 0, "new": 0}
    first_read = not bank and not slot.get("covered_from")
    oldest_in_feed: datetime | None = None
    for item in _RSS_ITEM_RE.finditer(response.text or ""):
        body = item.group("body")
        stats["listed"] += 1
        ident = _FMS_ID_RE.search(_rss_field(body, "link"))
        if not ident or ident.group("id") in bank:
            continue
        try:
            published = datetime.strptime(_rss_field(body, "pubDate"), "%a, %d %b %Y %H:%M:%S %z")
        except ValueError:
            continue
        match = _ITEM_DESCRIPTION_RE.search(body)
        road, place = fms_nearest_road(match.group("v") if match else "")
        oldest_in_feed = published if oldest_in_feed is None else min(oldest_in_feed, published)
        bank[ident.group("id")] = {"at": iso(published), "week": _week_key(published),
                                   "category": plain(_rss_field(body, "category")) or "Other", "road": road, "place": place}
        stats["banked_new"] += 1
    # The feed holds only the latest 20 reports. A week is complete only if the
    # bank already reached back before its Monday; earlier weeks are partial.
    if first_read and oldest_in_feed is not None:
        slot["covered_from"] = iso(oldest_in_feed)
    covered_from = str(slot.get("covered_from") or "")
    # Keep about ten weeks; older reports can never be published.
    cutoff = now - timedelta(days=70)
    for report_id in [k for k, v in bank.items() if v.get("at", "") < iso(cutoff)]:
        del bank[report_id]
    stats["banked_total"] = len(bank)
    current = _week_key(now)
    out: list[dict[str, Any]] = []
    for week in sorted({v["week"] for v in bank.values() if v["week"] < current}):
        if is_seen(state, key, week):
            continue
        monday = datetime.strptime(week + "-1", "%G-W%V-%u").date()
        if covered_from and monday.isoformat() < covered_from[:10]:
            stats["incomplete_weeks"] += 1
            mark_seen(state, key, week)
            continue
        reports = [v for v in bank.values() if v["week"] == week]
        if len(reports) < FMS_MIN_REPORTS:
            stats["thin_weeks"] += 1
            mark_seen(state, key, week)
            continue
        stats["weeks_ready"] += 1
        if len(out) >= limit:
            continue
        stats["new"] += 1
        from collections import Counter
        cats = Counter(r["category"] for r in reports).most_common(5)
        places = Counter(r["place"] for r in reports).most_common(4)
        roads = [road for road, n in Counter(r["road"] for r in reports if r["road"]).most_common(5) if n > 1]
        sunday = monday + timedelta(days=6)
        start = f"{monday.day}" if monday.month == sunday.month else f"{monday.day} {monday.strftime('%B')}"
        span = f"from {start} to {sunday.day} {sunday.strftime('%B %Y')}"
        sentences = [f"Residents reported {len(reports)} street problems to Rochdale Borough Council through FixMyStreet {span}."]
        sentences.append("The most common were " + ", ".join(f"{c.lower()} ({n})" for c, n in cats) + ".")
        sentences.append("By area: " + ", ".join(f"{p.replace('_', ' ').title()} {n}" for p, n in places) + ".")
        if roads:
            sentences.append("Roads with more than one report: " + ", ".join(roads) + ".")
        sentences.append("FixMyStreet is run by the charity mySociety; reports made directly to the council "
                         "through its own website or by phone are not included in these figures.")
        out.append(record(
            key, week, name="FixMyStreet (mySociety)", url=f"{FMS_PAGE}#week-{week}",
            title=f"{len(reports)} street problems reported across Rochdale borough in a week",
            summary=" ".join(sentences),
            published=datetime(sunday.year, sunday.month, sunday.day, 23, 59, tzinfo=timezone.utc),
            area="rochdale", category="community",
        ))
    return out, stats


# --------------------------------------------------------------------------
# HM Land Registry Price Paid: the monthly update for Rochdale district
# --------------------------------------------------------------------------
#
# Measured 29 November 2026 from a GitHub runner: landregistry.data.gov.uk
# (the linked-data API) answers 403, but the monthly update CSV on the Land
# Registry's public S3 site answers 200 (16.7 MB, no header row, 16 columns).
# One story when a new monthly file appears (its Last-Modified date is the
# identity). Only standard sales (PPD category A, record status A) are counted;
# category B covers repossessions, buy-to-let and transfers, which would skew a
# median. No house numbers or flat names are published, only street and town.

PRICE_PAID_CSV = ("http://prod.publicdata.landregistry.gov.uk.s3-website-eu-west-1.amazonaws.com/"
                  "pp-monthly-update-new-version.csv")
PRICE_PAID_PAGE = "https://www.gov.uk/government/statistical-data-sets/price-paid-data-downloads"
PROPERTY_TYPES = {"D": "detached", "S": "semi-detached", "T": "terraced", "F": "flats", "O": "other"}
PROPERTY_SINGULAR = {"D": "detached house", "S": "semi-detached house", "T": "terraced house", "F": "flat", "O": "property"}
# Middleton homes carry the postal town "Manchester", so places come from the
# postcode district, not the town column.
POSTCODE_PLACES = {"M24": "Middleton", "OL10": "Heywood", "OL15": "Littleborough",
                   "OL11": "Rochdale", "OL12": "Rochdale", "OL16": "Rochdale"}
# Measured 29 Nov 2026: the monthly file mixes in late registrations completed
# up to two years earlier. Only recent completions describe the current market.
PRICE_PAID_RECENT_DAYS = 120


def parse_price_paid(text: str, district: str = "ROCHDALE") -> list[dict[str, Any]]:
    import csv
    import io
    rows: list[dict[str, Any]] = []
    for cols in csv.reader(io.StringIO(text or "")):
        if len(cols) < 16 or cols[12].strip().upper() != district:
            continue
        if cols[14].strip() != "A" or cols[15].strip() != "A":
            continue
        try:
            price = int(cols[1])
            sold = datetime.strptime(cols[2][:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        rows.append({"price": price, "date": sold, "postcode": cols[3].strip(), "type": cols[4].strip(),
                     "new_build": cols[5].strip() == "Y", "street": cols[9].strip().title(),
                     "locality": cols[10].strip().title(), "town": cols[11].strip().title()})
    return rows


def _median(values: list[int]) -> int:
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) // 2


def price_paid(get: Callable[..., Any], state: dict[str, Any], now: datetime, limit: int) -> tuple[list[dict[str, Any]], dict[str, int]]:
    key = "price_paid"
    stats = {"already_seen": 0, "rochdale_sales": 0, "new": 0}
    head = get(PRICE_PAID_CSV, timeout=TIMEOUT, headers={"Range": "bytes=0-0"})
    head.raise_for_status()
    stamp = str((getattr(head, "headers", {}) or {}).get("Last-Modified") or "").strip()
    if not stamp:
        stats["no_last_modified"] = 1      # cannot tell months apart: say nothing
        return [], stats
    try:
        modified = datetime.strptime(stamp, "%a, %d %b %Y %H:%M:%S %Z").replace(tzinfo=timezone.utc)
    except ValueError:
        stats["no_last_modified"] = 1
        return [], stats
    identity = modified.strftime("%Y-%m-%d")
    if is_seen(state, key, identity):
        stats["already_seen"] = 1
        return [], stats
    if limit < 1:
        return [], stats
    response = get(PRICE_PAID_CSV, timeout=60)
    response.raise_for_status()
    all_rows = parse_price_paid(response.text)
    recent_from = (modified - timedelta(days=PRICE_PAID_RECENT_DAYS)).date()
    rows = [r for r in all_rows if r["date"] >= recent_from]
    stats["rochdale_sales"] = len(rows)
    stats["late_registrations_excluded"] = len(all_rows) - len(rows)
    if len(rows) < 20:                     # too few to describe a market: report, publish nothing
        stats["too_few"] = 1
        mark_seen(state, key, identity)
        return [], stats
    stats["new"] = 1
    from collections import Counter
    prices = [r["price"] for r in rows]
    first, last = min(r["date"] for r in rows), max(r["date"] for r in rows)
    types = Counter(r["type"] for r in rows)
    top = max(rows, key=lambda r: r["price"])
    towns = Counter(POSTCODE_PLACES.get(r["postcode"].split(" ")[0].upper(), r["town"]) for r in rows).most_common(4)
    new_builds = sum(1 for r in rows if r["new_build"])
    sentences = [
        f"HM Land Registry's latest monthly update records {len(rows):,} standard home sales in Rochdale borough, "
        f"completed between {first.day} {first.strftime('%B %Y')} and {last.day} {last.strftime('%B %Y')}.",
        f"The median price was £{_median(prices):,}.",
        "By type: " + ", ".join(f"{PROPERTY_TYPES.get(t, 'other')} {n}" for t, n in types.most_common()) + ".",
    ]
    for code in ("T", "S", "D", "F"):
        sub = [r["price"] for r in rows if r["type"] == code]
        if len(sub) >= 5:
            sentences.append(f"Median {PROPERTY_TYPES[code]}: £{_median(sub):,}.")
    place = top["locality"] or top["town"]
    sentences.append(f"The highest price was £{top['price']:,} for a {PROPERTY_SINGULAR.get(top['type'], 'property')} "
                     f"on {top['street']}, {place}." if top["street"] else f"The highest price was £{top['price']:,}.")
    if new_builds:
        sentences.append(f"{new_builds} were new builds.")
    sentences.append("By area: " + ", ".join(f"{t} {n}" for t, n in towns) + ". "
                     f"Only sales completed in the {PRICE_PAID_RECENT_DAYS} days before the update are counted; "
                     "sales appear when they are registered, often weeks after completion. "
                     "Contains HM Land Registry data © Crown copyright and database right, licensed under the Open Government Licence v3.0.")
    return [record(
        key, identity, name="HM Land Registry", url=f"{PRICE_PAID_PAGE}#rochdale-{identity}",
        title=f"{len(rows):,} homes sold in Rochdale borough in Land Registry's latest figures",
        summary=" ".join(sentences), published=modified, area="rochdale", category="business",
    )], stats


# --------------------------------------------------------------------------
# The rota itself
# --------------------------------------------------------------------------

ROTA.update({
    "contract_notices": (6, 3),
    "weather_warnings": (6, 2),
    "claimant_count": (24, 1),
    "river_levels": (1, 2),
    "fixmystreet_weekly": (6, 1),
    "price_paid": (24, 1),
})

SOURCES: dict[str, Callable[..., tuple[list[dict[str, Any]], dict[str, int]]]] = {
    "council_roadworks": council_roadworks,
    "gazette_insolvency": gazette_insolvency,
    "written_answers": written_answers,
    "gmca_decisions": gmca_decisions,
    "ons_housing": ons_housing,
    "contract_notices": contract_notices,
    "weather_warnings": weather_warnings,
    "claimant_count": claimant_count,
    "river_levels": river_levels,
    "fixmystreet_weekly": fixmystreet_weekly,
    "price_paid": price_paid,
}


def collect(get: Callable[..., Any], state: dict[str, Any], now: datetime | None = None,
            only: set[str] | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read every source that is due. Returns (records to offer, a report per source).

    One source failing never stops the others: it is reported as an error and
    tried again on its next interval. A source at its daily cap is still read,
    so its report shows what is waiting, but offers nothing.
    """
    now = now or datetime.now(timezone.utc)
    offered: list[dict[str, Any]] = []
    report: dict[str, Any] = {}
    for key, source in SOURCES.items():
        if only is not None and key not in only:
            continue
        if not is_due(state, key, now):
            report[key] = {"status": "not due", "last_checked": _slot(state, key).get("last_checked"),
                           "interval_hours": ROTA[key][0]}
            continue
        allowance = remaining_today(state, key, now)
        try:
            records, stats = source(get, state, now, allowance)
        except Exception as exc:                      # report it; do not take the run down
            report[key] = {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:200]}
            # Wait a full interval before retrying, so a broken source is not hit every run.
            _slot(state, key)["last_checked"] = iso(now)
            continue
        slot = _slot(state, key)
        slot["last_checked"] = iso(now)
        for item in records:
            mark_seen(state, key, item["identity"])
            for extra in item.get("also_seen") or []:
                mark_seen(state, key, extra)
        slot["offered_today"] = int(slot.get("offered_today") or 0) + len(records)
        offered.extend(records)
        report[key] = {"status": "ok", "offered": len(records), "daily_cap": ROTA[key][1],
                       "offered_today": slot["offered_today"], **stats}
    return offered, report
