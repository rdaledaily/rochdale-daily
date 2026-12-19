"""Rochdale locality validation.

This module deliberately has no third-party dependencies so it can be tested
before the main scraper imports Feedparser, Playwright, OpenAI or BeautifulSoup.

Scoring model
-------------
Positive evidence:
  +5  trusted first-party Rochdale source
  +5  strong direct term ("rochdale", "rochdale town centre")
  +3  specific multi-word local place ("hollingworth lake", "smithy bridge")
  +2  ambiguous single-word local place WITH geographical context
      ("in Norden", "Wardle village") — for a known Greater Manchester
      publisher, or when stronger evidence already anchors the article
  +1  the same contextual match from an UNKNOWN publisher: a lone
      ambiguous borough name never establishes locality for the open
      long tail ("in Middleton" is what Middleton, Nova Scotia says too),
      but two independent borough names together still can.
An article is local when the score reaches 2.

Negative evidence (new):
  1. Per-term impostors. Every ambiguous single-word locality has namesakes
     elsewhere in the country (Norden in Dorset, Norden Farm in Maidenhead,
     Castleton and Bamford in the Peak District, Meanwood in Leeds, ...).
     When an article mentions the known rival context for a term, that term
     contributes NOTHING — neither to the locality score nor to detect_area().
  2. Rival geography veto. When the ONLY positive evidence is contextual
     ambiguous terms (no trusted source, no "rochdale", no specific
     multi-word local place) AND the article, its source name or its source
     domain mentions clearly non-local geography — a distant county, a major
     city outside Greater Manchester, or a postcode outside the borough's
     OL / M / BL areas — the article is rejected.

Except for explicit overseas namesakes, a trusted first-party source outranks
rival geography: "A Rochdale man was jailed at Dorchester Crown Court" is
still local news.
"""

from __future__ import annotations

import html
import functools
import re
from typing import Any
from urllib.parse import urlparse

SOURCE_DENY_DOMAINS = {
    # SEO advertorial, not journalism ("Middleton residents can access
    # local and emergency plumbing services").
    "manchesterplumbers.com",
    # Property classifieds: a "House Rental Available at 1308 Shirley
    # Street, Middleton" listing (Middleton, US) published as local news.
    "apartments.com",
    # Scraper-spam subdomain that laundered a US "Montgomery County /
    # Middleton arson" story into Google News results.
    "presonus.com",
    # Hijacked university host serving "Crewe vs Rochdale LIVE free stream"
    # piracy pages: 70 rewrite slots in the week to 19 Oct 2026.
    "uco.es",
    # Campaigning legal group writing on behalf of its own clients, not a
    # news source. Its 3 Nov 2026 post on an Oulder Hill gym dispute was
    # published as a one-sided story with no right of reply; the editor
    # discarded the source permanently on 4 Nov 2026.
    "uklfi.com",
}
# Google News entries often carry only the publisher NAME, so the name is
# denied as well as the domain.
SOURCE_DENY_NAMES = {"uk lawyers for israel", "uklfi"}

# Gambling, betting-tips and piracy-stream sites are never a source and are
# never linked (23 Oct 2026). Three live match stories cited apwin.com (an
# illegal "watch online for free" stream site), bettingodds.com and
# whoscored.com's "bet builder tip" pages. Rochdale Daily must never steer
# readers -- including people who have self-excluded from gambling -- to
# them. Named domains catch known offenders; GAMBLING_PIRACY_HOST_RE catches
# the new domains these sites rotate through. Measured against all 514 hosts
# the paper had cited or seen: 7 matched, all gambling, zero false positives.
# Reporting ABOUT gambling (a refused betting-shop licence, addiction
# support) is unaffected: this checks where a story comes from, not its topic.
GAMBLING_PIRACY_DENY_DOMAINS = frozenset({
    "apwin.com", "bettingodds.com", "whoscored.com", "betshoot.com",
    "freetips.com", "oddschecker.com", "bettingtips4you.com",
    "online-bookmakers.com",
    # Hijacked Japanese town-council host serving "watch free" pirate-stream
    # pages; one was published as a Rochdale AFC story on 24 Oct 2026.
    "shodoshima.lg.jp",
})
GAMBLING_PIRACY_DENY_NAMES = (
    "apwin", "bettingodds", "whoscored", "betshoot", "oddschecker",
    "bet365", "betfred", "betfair", "betway", "paddy power", "william hill",
    "ladbrokes", "sky bet", "casino", "bookmaker", "gamstop",
    "bet club",
)
GAMBLING_PIRACY_HOST_RE = re.compile(
    r"(casino|betting|bookmaker|sportsbook|gamstop|oddschecker|freebets?"
    r"|slots?(?=[.-]|$)|poker|bingo|betfair|betfred|betway|betvictor|bet365"
    r"|skybet|paddypower|williamhill|ladbrokes|boylesports|livescorebet"
    r"|betshoot|crackstreams?|streameast|sportsurge|totalsportek|hesgoal"
    r"|buffstreams?|methstreams?|footybite|vipbox|soccerstreams?|strims|apwin"
    # "andysbetclub.co.uk" (29 Nov 2026): a betting-tips site published as a
    # Rochdale v Barnet "match stats" story; "bet" fused to "club" slipped the
    # bounded-token rule below.
    r"|betclubs?|bettips?|betslips?)"
    r"|(?:^|[.-])(?:bet|bets|odds|tips|tipster|tipsters|streams|livestream|freestream)(?=[.-]|$)"
    # Japanese local/national government hosts: never a Rochdale source, and
    # the hijacked ones are a known pirate-stream spam channel (like uco.es).
    r"|\.(?:lg|go)\.jp$",
    re.I,
)


def is_gambling_or_piracy_source(source_name: str = "", source_url: str = "") -> bool:
    name_text = normalise_text(source_name)
    # A source whose name has letters but none in the Latin alphabet
    # (e.g. "小豆島町") is not a Rochdale publisher; hijacked foreign hosts
    # surface this way through Google News.
    if re.search(r"[^\W\d_]", name_text) and not re.search(r"[A-Za-z]", name_text):
        return True
    host = domain_of(source_url)
    if host and (
        any(host == d or host.endswith("." + d) for d in GAMBLING_PIRACY_DENY_DOMAINS)
        or GAMBLING_PIRACY_HOST_RE.search(host)
    ):
        return True
    name = normalise_text(source_name).lower()
    return bool(name) and any(denied in name for denied in GAMBLING_PIRACY_DENY_NAMES)

# Editorial trust is independent of geography: these publishers can report
# elsewhere, so their name alone must not establish a Rochdale location.
TRUSTED_EDITORIAL_SOURCE_DOMAINS = frozenset({
    "rochvalleyradio.com", "rochdaletimes.co.uk",
})

TRUSTED_LOCAL_SOURCE_PREFIXES = (
    "Rochdale Borough Council",
    "Rochdale Council",
    "Rochdale AFC",
    "Rochdale Hornets",
    "Rochdale Development Agency",
    "Rochdale Town Hall",
    "Rochdale Police",
    "Action Together Rochdale",
    "Your Trust Rochdale",
    "Visit Rochdale",
    "Northern Care Alliance Rochdale",
    "Hopwood Hall College",
    "Rochdale Sixth Form College",
    "Facebook Events — Rochdale",
)

TRUSTED_LOCAL_DOMAINS = {
    "rochdale.gov.uk",
    "rochdaleafc.co.uk",
    "rochdalehornets.co.uk",
    "rochdaletownhall.co.uk",
    "actiontogether.org.uk",
    "yourtrustrochdale.co.uk",
    "visitrochdale.com",
    "hopwood.ac.uk",
    "rochdalesfc.ac.uk",
}

# ---------------------------------------------------------------------------
# Known Greater Manchester publishers. Not first-party Rochdale sources, but
# outlets whose "Middleton", "Heywood" or "Norden" reliably means the
# Greater Manchester place. For everyone else — the open long tail arriving
# through Google News with publisher identities like "x.com", "Source" or a
# spam subdomain — an ambiguous single-word borough name alone must never
# establish locality, however geographically it is phrased: "in Middleton"
# is exactly what a Middleton, Nova Scotia story says too.
# ---------------------------------------------------------------------------
KNOWN_GM_PUBLISHER_DOMAINS = {
    # Regional outlets are useful sources, but their name alone does not
    # prove the story concerns Rochdale Borough (e.g. Bury and Bolton news).
    "rochvalleyradio.com",
    "rochdaletimes.co.uk",
    "rochdaleonline.co.uk",
    "manchestereveningnews.co.uk",
    "bbc.co.uk",
    "bbc.com",
    "gmp.police.uk",
    "manchesterfire.gov.uk",
    "aboutmanchester.co.uk",
    "tfgm.com",
    "greatermanchester-ca.gov.uk",
    "northernrailway.co.uk",
    "nationalhighways.co.uk",
    "unitedutilities.com",
    "northerncarealliance.nhs.uk",
    "penninecare.nhs.uk",
    "rbh.org.uk",
    "rochdaleriverside.com",
    "environment.data.gov.uk",
    "itv.com",
}
KNOWN_GM_PUBLISHER_NAME_PREFIXES = (
    "Roch Valley Radio",
    "Rochdale Times",
    "BBC Manchester",
    "Manchester Evening News",
    "Greater Manchester Police",
    "Greater Manchester Fire",
    "About Manchester",
    "TfGM",
    "Bee Network",
    "GMCA",
    "Northern",
    "National Highways",
    "United Utilities",
    "Environment Agency",
    "Northern Care Alliance",
    "Pennine Care",
    "Rochdale Boroughwide Housing",
    # Google News truncates "Your Trust Rochdale" to "Your Trust".
    "Your Trust",
)


# Places outside Rochdale borough that must not establish locality merely
# because a story also contains an ambiguous local name. Bury is neighbouring
# Greater Manchester but is not part of the Rochdale Daily coverage area.
EXPLICIT_NON_LOCAL_RE = re.compile(
    r"\b(?:Bury|The Rock(?:,?\s+Bury)?|Bolton|Oldham|Manchester city centre|"
    r"Piccadilly Gardens|Salford|Stockport|Tameside|Wigan|Trafford|"
    r"Kingston,?\s+(?:Washington|New York|Jamaica)|Highway\s+101|"
    r"Montgomery County|United States|USA|Idaho|Wisconsin|California)\b",
    re.I,
)

def source_is_known_gm_publisher(source_name: str = "", source_url: str = "") -> bool:
    domain = domain_of(source_url)
    if domain in KNOWN_GM_PUBLISHER_DOMAINS:
        return True
    # Every school in the borough publishes under *.rochdale.sch.uk
    # (a live Norden environmental story from stedwardsce.rochdale.sch.uk
    # was rejected as an unknown publisher).
    if domain.endswith("rochdale.sch.uk"):
        return True
    name = normalise_text(source_name)
    # Google News often supplies the publisher's bare domain as the entry's
    # source NAME while the URL is a news.google.com redirect, so the name
    # must be checked as a domain too.
    name_as_domain = name.lower().strip().lstrip("www.")
    if name_as_domain in KNOWN_GM_PUBLISHER_DOMAINS or name_as_domain.endswith("rochdale.sch.uk"):
        return True
    return name.startswith(KNOWN_GM_PUBLISHER_NAME_PREFIXES)

# Langley is intentionally absent. It is not accepted as a standalone area.
AREA_KEYWORDS = {
    "darnhill": {"darnhill"},
    "hopwood": {"hopwood"},
    "alkrington": {"alkrington"},
    "boarshaw": {"boarshaw"},
    "newhey": {"newhey"},
    "smithy_bridge": {"smithy bridge"},
    "wardle": {"wardle"},
    "smallbridge": {"smallbridge"},
    "norden": {"norden"},
    "bamford": {"bamford"},
    "cutgate": {"cutgate", "caldershaw"},
    "kirkholt": {"kirkholt"},
    "castleton": {"castleton"},
    "spotland": {"spotland"},
    "falinge": {"falinge"},
    "deeplish": {"deeplish"},
    "balderstone": {"balderstone"},
    "firgrove": {"firgrove"},
    "shawclough": {"shawclough"},
    "healey": {"healey"},
    "syke": {"syke"},
    "wardleworth": {"wardleworth"},
    "sudden": {"sudden"},
    "lowerplace": {"lowerplace"},
    "meanwood": {"meanwood"},
    "littleborough": {"littleborough", "hollingworth lake", "summit"},
    "milnrow": {"milnrow", "slattocks"},
    "heywood": {"heywood"},
    "middleton": {"middleton"},
    "whitworth": {"whitworth"},
    "rochdale": {"rochdale", "rochdale town centre", "town centre"},
}

LOCAL_TERMS = {
    term for terms in AREA_KEYWORDS.values() for term in terms
} | {
    "belfield",
    "buersil",
    "cloverhall",
    "mandale park",
    "birch",
    # Distinctive multiword borough anchors. "Heywood Old Road in
    # Middleton" is the real A6045 through Middleton, and Meanwood
    # Community Nursery and Primary School is the borough's own school in
    # the Meanwood estate; both were rejected as unanchored ambiguous
    # names when they arrived from unknown publishers.
    "heywood old road",
    "meanwood community nursery",
}

# Only Rochdale is strong enough to count without context.
STRONG_DIRECT_TERMS = {"rochdale", "rochdale town centre"}

# Multi-word local names are generally specific enough to count directly.
DIRECT_MULTIWORD_TERMS = {
    term for term in LOCAL_TERMS if " " in term
} - {"town centre"}

# Every single-word locality can also be a surname, business name, artist name,
# ordinary word or a place elsewhere. It therefore needs geographical context.
CONTEXT_REQUIRED_TERMS = {
    term for term in LOCAL_TERMS if " " not in term
} - {"rochdale"}

# Borough names with well-known namesake places elsewhere. With geographical
# context these still read as places — but "in Middleton" is also what a
# Middleton, Nova Scotia story says, so for UNKNOWN publishers these terms
# carry half weight and cannot establish locality alone (see
# locality_evidence). Distinctive names such as Heywood, Kirkholt, Falinge
# and Spotland are deliberately absent and keep full weight.
HEAVY_NAMESAKE_TERMS = {
    "middleton", "norden", "bamford", "castleton", "healey", "wardle",
    "hopwood", "meanwood", "birch", "summit", "syke", "sudden",
}

# ---------------------------------------------------------------------------
# Negative evidence: known namesakes of each ambiguous local term.
#
# If any of these context terms appears anywhere in the article (or its source
# name / source domain), the associated local term is treated as referring to
# the OTHER place and is fully disqualified for this article.
#
# Live false positives that motivated this table:
#   - "collision near Norden" published from Swanage News (Norden, Dorset,
#     on the Swanage Railway near Corfe Castle).
#   - "Lightnin' Willie ... at Norden Farm Centre for the Arts" (Maidenhead,
#     Berkshire) — the body even said Maidenhead.
# ---------------------------------------------------------------------------
TERM_IMPOSTOR_CONTEXTS: dict[str, set[str]] = {
    # "Rochdale" itself has namesakes, and it is a STRONG term, so without
    # this entry any of them anchored an article as borough news. Live case
    # (30 Nov 2026): New York YIMBY's "South Rochdale Playground ... Jamaica,
    # Queens" published as Rochdale sport. Rochdale Village is a large
    # co-operative estate in South Jamaica, Queens; Rochdale, MA is a village
    # in Leicester, Massachusetts; Rochdale South is a Brisbane suburb. Only
    # markers that never describe the borough are listed (not "Queens" alone,
    # which would catch Queen's Park, Heywood).
    "rochdale": {
        "rochdale village", "south rochdale", "jamaica, queens",
        "south jamaica", "queens, ny", "queens, new york", "jamaica, ny",
        "new york city", "nyc parks", "new york yimby", "newyorkyimby.com",
        "rochdale, ma", "rochdale, massachusetts", "leicester/rochdale",
        "rochdale south", "brisbane", "logan road",
    },
    "norden": {
        "swanage", "corfe castle", "purbeck", "wareham", "dorset",
        "swanage railway", "norden farm", "maidenhead", "berkshire",
    },
    "middleton": {
        "teesdale", "county durham", "leeds", "north yorkshire",
        "middleton-on-sea", "middleton stoney", "middleton st george",
        # Middleton, Nova Scotia (Annapolis Valley, on Highway 101 near
        # Kingston NS): a fatal-crash story about its residents published
        # as borough news. Middleton also exists in Idaho and Wisconsin,
        # and a US "Montgomery County / Middleton" arson case reached the
        # live site the same week.
        "nova scotia", "annapolis", "kingston", "ontario",
        "montgomery county", "idaho", "wisconsin",
        # Middleton, Idaho sits in the Treasure Valley; a robbery story
        # naming Boise and Nampa scored contextual Middleton on the live
        # site without ever using the word "Idaho".
        "boise", "nampa", "kuna", "meridian", "caldwell", "treasure valley",
    },
    "castleton": {
        "derbyshire", "hope valley", "peak district", "blue john",
        "buxton", "whitby", "north yorkshire", "vermont",
    },
    "bamford": {
        "derbyshire", "hope valley", "peak district", "bamford edge",
    },
    "healey": {
        # Healey Ford / Healey Brothers: a Ford dealership group in New
        # York's Hudson Valley (Goshen, Poughkeepsie). A Facebook sales
        # post was published as a Rochdale story with the rewrite
        # asserting "a car dealership in Healey".
        "healey ford", "healey brothers", "goshen", "poughkeepsie",
        "hudson valley", "new york",
    },
    "heywood": {"wiltshire", "westbury"},
    "wardle": {"cheshire", "nantwich"},
    "hopwood": {"worcestershire", "hopwood park", "m42"},
    "meanwood": {"leeds"},
    "whitworth": {
        "whitworth art gallery", "whitworth street", "whitworth park",
        # Whitworth Hall / Whitworth Estate & Deer Park at Spennymoor, County
        # Durham. "whitworth park" above does not match the venue's actual
        # name, "Whitworth Estate & Deer Park", so a private wedding there was
        # published as a Rochdale ward story on 31 July 2026.
        "whitworth estate", "whitworth hall", "deer park",
        "spennymoor", "county durham",
    },
    "littleborough": {"nottinghamshire"},
    "smallbridge": {"suffolk"},
    "birch": {"essex", "colchester"},
}

# ---------------------------------------------------------------------------
# Negative evidence: clearly non-local geography.
#
# Deliberately conservative. It contains distant counties and major cities,
# NOT Greater Manchester boroughs, Lancashire (Whitworth sits in Rossendale)
# or generic words. It only ever vetoes an article whose sole positive
# evidence is an ambiguous single-word term; it can never override a genuine
# "rochdale" mention, a specific multi-word local place or a trusted source.
#
# Single-word rival terms are themselves ambiguous ("Devon" is a first name,
# "Kent" a surname, "Hull" a noun), so in article text they only count when
# they carry geographic context of their own ("in Devon", "Wardle, Cheshire").
# A rival term in the SOURCE name or domain ("Swanage News", "Leeds Homes")
# always counts directly. "Reading" is intentionally absent: it is far more
# often the gerund than the town, and even a context check cannot separate
# "participate in reading activities" from "in Reading".
# ---------------------------------------------------------------------------
RIVAL_GEOGRAPHY_TERMS = {
    # Counties well away from the borough.
    "dorset", "berkshire", "wiltshire", "hampshire", "surrey", "sussex",
    "kent", "essex", "norfolk", "suffolk", "cornwall", "devon", "somerset",
    "derbyshire", "leicestershire", "northamptonshire", "oxfordshire",
    "buckinghamshire", "hertfordshire", "cambridgeshire", "lincolnshire",
    "worcestershire", "gloucestershire", "shropshire", "warwickshire",
    "county durham", "northumberland", "cumbria", "teesdale",
    # Major cities and towns outside Greater Manchester, plus the towns tied
    # to the impostor table above.
    "london", "birmingham", "leeds", "sheffield", "liverpool", "bristol",
    "nottingham", "leicester", "coventry", "newcastle upon tyne",
    "sunderland", "plymouth", "southampton", "portsmouth", "brighton",
    "york", "hull", "cardiff", "swansea", "glasgow", "edinburgh",
    "aberdeen", "dundee", "belfast", "dublin",
    "maidenhead", "swanage", "wareham", "poole", "bournemouth",
    "dorchester", "corfe castle", "purbeck", "buxton", "matlock",
    "hope valley", "peak district", "milton keynes", "slough",
    # United States and other countries. A live example: a Castleton,
    # Vermont community Facebook page supplied wrestling clinics and pet
    # adoptions that published as Castleton, Rochdale. Single-word states
    # still require place context ("in Vermont", "Castleton, Vermont"), so
    # states that double as common personal names (Georgia, Virginia,
    # Washington, Jersey) are deliberately excluded.
    "vermont", "texas", "california", "florida", "ohio", "michigan",
    "arizona", "colorado", "oregon", "montana", "utah", "nevada", "idaho",
    "kansas", "iowa", "maine", "alaska", "hawaii", "nebraska", "wyoming",
    "oklahoma", "kentucky", "tennessee", "missouri", "arkansas",
    "louisiana", "alabama", "mississippi", "delaware", "connecticut",
    "massachusetts", "pennsylvania", "wisconsin", "minnesota", "illinois",
    "indiana", "maryland", "new jersey", "new mexico", "new hampshire",
    "new york", "north carolina", "south carolina", "north dakota",
    "south dakota", "rhode island", "west virginia", "ncaa",
    "united states", "usa", "canada", "australia", "new zealand",
    # Rochdale South is a Brisbane suburb (Queensland Police crash reports).
    "queensland", "new south wales",
    # Canadian provinces (a Middleton, Nova Scotia fatal-crash story
    # published as borough news), plus North American geography markers
    # that never describe the borough: numbered highways and US-style
    # counties. Multi-word terms count on any mention.
    "nova scotia", "annapolis valley", "new brunswick", "newfoundland",
    "british columbia", "saskatchewan", "manitoba", "alberta", "ontario",
    "quebec", "highway 101", "montgomery county",
}

# Postcode areas that cover the borough of Rochdale and its immediate edges:
# OL (Rochdale, Littleborough, Milnrow, Heywood OL10...), M (Middleton M24),
# BL (the Heywood / Bury boundary). Any other UK postcode area found in the
# text counts as rival geography.
LOCAL_POSTCODE_AREAS = {"OL", "M", "BL"}
POSTCODE_RE = re.compile(r"\b([A-Z]{1,2})\d{1,2}[A-Z]?\s+\d[A-Z]{2}\b")

PLACE_PREFIXES = (
    "in",
    "at",
    "near",
    "around",
    "across",
    "from",
    "within",
    "throughout",
    "towards",
    "toward",
    "outside",
    "serving",
    "based in",
    "located in",
    "residents of",
    "people in",
    "businesses in",
    "schools in",
    "school in",
    "police in",
    "firefighters in",
    "travelling to",
    "roads in",
    "homes in",
    "families in",
)

PLACE_SUFFIXES = (
    "town",
    "town centre",
    "area",
    "ward",
    "estate",
    "village",
    "residents",
    "resident",
    "community",
    "council",
    "borough",
    "school",
    "college",
    "library",
    "road",
    "street",
    "lane",
    "avenue",
    "park",
    "station",
    "market",
    "police",
    "fire station",
    "hospital",
    "clinic",
    "businesses",
    "business",
    "shops",
    "shop",
    "pub",
    "club",
    "team",
    "events",
    "traffic",
    "services",
    "neighbourhood",
    "man",
    "woman",
    "family",
    "families",
    "councillor",
    "flooding",
    "flood alert",
    "roadworks",
)

TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"\s+")

# Matches a capitalised "Firstname Surname" pair anywhere in the text, e.g.
# "Kate Middleton", "David Wardle", "Bill Heywood". Used to detect that an
# ambiguous place term is actually being used as somebody's surname in this
# article, so a later bare mention of the same word ("... message from
# Middleton ...") is not mistaken for a second, independent place reference.
FULL_NAME_RE = re.compile(r"\b[A-Z][a-zA-Z'-]+\s+([A-Z][a-zA-Z'-]+)\b")


def normalise_text(value: Any) -> str:
    text = html.unescape(str(value or ""))
    text = TAG_RE.sub(" ", text)
    return SPACE_RE.sub(" ", text).strip()


def domain_of(url: str) -> str:
    host = (urlparse(str(url or "")).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def source_is_denied(source_name: str = "", source_url: str = "") -> bool:
    name = normalise_text(source_name).lower()
    domain = domain_of(source_url)
    # Aggregator links (Google News redirects) hide the real domain in the
    # URL, but the source NAME often carries it — check both.
    return (
        domain in SOURCE_DENY_DOMAINS
        or any(denied in name for denied in SOURCE_DENY_NAMES)
        or any(denied in name for denied in SOURCE_DENY_DOMAINS)
        or is_gambling_or_piracy_source(source_name, source_url)
    )


def source_is_trusted_local(source_name: str = "", source_url: str = "") -> bool:
    if source_is_denied(source_name, source_url):
        return False
    name = normalise_text(source_name)
    return name.startswith(TRUSTED_LOCAL_SOURCE_PREFIXES) or (
        domain_of(source_url) in TRUSTED_LOCAL_DOMAINS
    )


# PLACE_PREFIXES / PLACE_SUFFIXES are fixed tuples, so their regex
# alternations are built once rather than on every term of every article.
_PREFIX_ALTERNATION = "|".join(
    re.escape(prefix) for prefix in sorted(PLACE_PREFIXES, key=len, reverse=True)
)
_SUFFIX_ALTERNATION = "|".join(
    re.escape(suffix) for suffix in sorted(PLACE_SUFFIXES, key=len, reverse=True)
)


@functools.lru_cache(maxsize=None)
def _compiled(pattern: str, flags: int) -> "re.Pattern[str]":
    """Compile each locality pattern once per process.

    The checks build several thousand distinct patterns (every rival and local
    term against the place prefixes). That is far more than the re module's
    own 512-entry cache holds, so without this every call recompiled them and
    re-checking the archive took about five minutes a run.
    """
    return re.compile(pattern, flags)


def term_pattern(term: str) -> str:
    return rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])"


def contains_term(text: str, term: str) -> bool:
    return bool(_compiled(term_pattern(term), re.IGNORECASE).search(text))


def mentioned_as_surname(text: str, term: str) -> bool:
    """True if `term` appears anywhere as the surname half of a capitalised
    "Firstname Surname" pair (e.g. "Kate Middleton", "David Wardle").

    Once an ambiguous local word has been introduced as somebody's surname
    anywhere in an article, later bare mentions of that same word ("a message
    from Middleton", "Wardle's comments") almost always refer back to that
    person, not to the place. Articles are checked as a whole, not sentence
    by sentence, since surnames are commonly introduced once in full and then
    referred to by surname alone for the rest of the piece.
    """
    for match in FULL_NAME_RE.finditer(text):
        surname = match.group(1).lower()
        # Strip a trailing possessive ('s or 's) so "Middleton's" matches
        # the bare term "middleton" rather than being compared as one word.
        surname = re.sub(r"[\u2019']s$", "", surname)
        if surname == term:
            return True
    return False


def term_is_impostor(text: str, term: str) -> bool:
    """True if the article's own wording shows that `term` refers to a
    namesake elsewhere in the country rather than the Rochdale-borough place.

    "Norden Farm Centre for the Arts", "Castleton in the Peak District" and
    "Meanwood, Leeds" are all real cases this catches. The check runs against
    the combined text of the article plus its source name and source domain,
    so an item syndicated from "Swanage News" disqualifies Norden even when
    the article body itself never names Dorset.
    """
    contexts = TERM_IMPOSTOR_CONTEXTS.get(term)
    if not contexts:
        return False
    return any(contains_term(text, context) for context in contexts)


def rival_term_used_as_place(text: str, term: str) -> bool:
    """True when a rival term appears in `text` as a place, not as a name.

    Multi-word rivals ("corfe castle", "peak district") are specific enough
    to count on any mention. Single-word rivals double as first names and
    surnames ("Devon Simmonds-Caines", "Clark Kent"), so they need the same
    kind of geographic context the local terms need: a place preposition
    ("in Devon", "near Nantwich") or a preceding comma in a place list
    ("Meanwood, Leeds", "Heywood, Wiltshire").
    """
    if " " in term:
        return contains_term(text, term)
    escaped_term = term_pattern(term)
    prefixes = _PREFIX_ALTERNATION
    patterns = (
        rf"\b(?:{prefixes})\s+(?:the\s+)?{escaped_term}",
        rf",\s*{escaped_term}",
    )
    return any(_compiled(pattern, re.IGNORECASE).search(text) for pattern in patterns)


def rival_geography_evidence(text: str, source_text: str = "") -> list[str]:
    """Return evidence strings for clearly non-local geography.

    Three kinds of signal: rival place names used as places in the article
    text, rival place names anywhere in the source name or domain, and UK
    postcodes outside the borough's OL / M / BL areas. The caller decides
    whether this evidence matters; it only ever vetoes weak
    (ambiguous-term-only) matches.
    """
    evidence: list[str] = []
    for term in sorted(RIVAL_GEOGRAPHY_TERMS, key=len, reverse=True):
        if rival_term_used_as_place(text, term):
            evidence.append(f"rival-place:{term}")
        elif source_text and contains_term(source_text, term):
            evidence.append(f"rival-source:{term}")
    for match in POSTCODE_RE.finditer(text):
        if match.group(1).upper() not in LOCAL_POSTCODE_AREAS:
            evidence.append(f"rival-postcode:{match.group(0)}")
    return evidence


def has_geographical_context(text: str, term: str) -> bool:
    if term in CONTEXT_REQUIRED_TERMS and mentioned_as_surname(text, term):
        return False

    escaped_term = term_pattern(term)
    prefixes = _PREFIX_ALTERNATION
    suffixes = _SUFFIX_ALTERNATION

    patterns = (
        rf"\b(?:{prefixes})\s+(?:the\s+)?{escaped_term}",
        rf"{escaped_term}(?:'s)?\s+(?:{suffixes})\b",
        rf"{escaped_term}\s*,\s*(?:Rochdale|Greater Manchester)\b",
        rf"\b(?:road|rd|street|lane|avenue|close|way|canal)\s*,\s*{escaped_term}\b",
        rf"{escaped_term}.{{0,80}}\b(?:OL|M)\d{{1,2}}\s*\d[A-Z]{{2}}\b",
    )
    return any(_compiled(pattern, re.IGNORECASE).search(text) for pattern in patterns)


# Issue 104. An assigned area, a publisher or a rewrite can all add the
# word "Rochdale" to a Canadian street story. Match the original location
# before applying any of the source, traffic or newsletter exceptions.
_REGINA_STREET_RE = re.compile(r"\brochdale[\s-]+(?:boulevard|blvd)\b", re.I)
_MIDDLETON_RE = re.compile(r"\bmiddleton\b", re.I)
_MIDDLETON_FOREIGN_RE = re.compile(
    r"\b(?:Idaho|Boise|Nampa|Kuna|Treasure Valley|Nova Scotia|Wisconsin)\b"
    r"|\bMiddleton,\s*ID\b", re.I,
)


def overseas_namesake(text: str) -> str:
    """Return the ambiguous borough name when the location is demonstrably overseas."""
    if _REGINA_STREET_RE.search(text):
        return "rochdale"
    if _MIDDLETON_RE.search(text) and _MIDDLETON_FOREIGN_RE.search(text):
        return "middleton"
    return ""



# 19 Dec 2026. "Rochdale" inside a street or canal name, or as one item in
# a list of Greater Manchester districts, says nothing about where a story
# happened. Live examples: the Marble Arch pub on Rochdale Road, Manchester;
# roadworks on Rochdale Road in Royton; a crash on Rochdale Road in
# Ripponden; lock gates on the Rochdale Canal in Manchester; and a Home
# Office unit "launched across Bury, Bolton and Rochdale" raiding a shop in
# Astley Bridge, Bolton. Those mentions are blanked before any locality
# evidence is counted. "Rochdale Road, Middleton" still counts, because the
# road's own town is a borough place. The canal is NOT blanked here: it
# runs through the middle of the borough, so "a body found in the Rochdale
# canal near the town centre" is a borough story; canal stories elsewhere
# (Todmorden, Lock 80 in Manchester) are caught by the headline rule below.
# District lists are blanked only when testing whether copy has a borough
# angle (copy_has_borough_angle) and when recording source evidence, never
# in general locality scoring: Greater Manchester-wide stories such as the
# mayoral election list "Rochdale, Manchester, Salford, Bolton..." and
# belong in the paper.
NON_PLACE_ROCHDALE_RE = re.compile(
    r"\b(?:Old\s+|New\s+)?Rochdale\s+(?:Road|Rd|Lane|Street|St|Way|Avenue|Close)\b",
    re.IGNORECASE,
)
ROCHDALE_CANAL_RE = re.compile(r"\bRochdale\s+Canal\b", re.IGNORECASE)
GM_DISTRICT_NAMES = (
    "bolton", "bury", "oldham", "salford", "stockport", "tameside",
    "trafford", "wigan", "manchester", "rochdale",
)
_DISTRICT = r"(?:%s)" % "|".join(GM_DISTRICT_NAMES)
DISTRICT_LIST_RE = re.compile(
    rf"(?<!Greater\s)\b{_DISTRICT}\b(?:\s*(?:,|and|&|,\s*and)\s*\b{_DISTRICT}\b){{2,}}",
    re.IGNORECASE,
)


def mask_non_place_mentions(text: str, district_lists: bool = True) -> str:
    """Blank borough names that are not being used as the story's location."""
    text = NON_PLACE_ROCHDALE_RE.sub("the road", text)
    if not district_lists:
        return text

    def _list(match: "re.Match[str]") -> str:
        return re.sub(r"\brochdale\b", "the district", match.group(0), flags=re.IGNORECASE)

    return DISTRICT_LIST_RE.sub(_list, text)


# Places outside the borough that headlines name as a story's location.
# Used only by headline_places_story_elsewhere(); they are not rival
# evidence elsewhere, because borough stories routinely mention them.
ELSEWHERE_PLACES = (
    "bolton", "bury", "oldham", "salford", "stockport", "tameside",
    "trafford", "trafford centre", "trafford park", "wigan", "manchester",
    "manchester city centre", "ancoats", "piccadilly", "royton", "chadderton",
    "failsworth", "shaw and crompton", "prestwich", "whitefield", "radcliffe",
    "ramsbottom", "tottington", "ashton-under-lyne", "hyde", "sale",
    "altrincham", "eccles", "leigh", "astley bridge", "farnworth",
    "ripponden", "todmorden", "hebden bridge", "sowerby bridge",
    "mytholmroyd", "halifax", "calderdale", "rossendale", "bacup",
    "rawtenstall", "haslingden", "burnley", "blackburn", "huddersfield",
    "saddleworth", "uppermill",
)
_ELSEWHERE_PREFIXES = r"in|at|near|outside|across|for|on|of|from|into|around"


def headline_places_story_elsewhere(title: str) -> str:
    """Return the outside place a headline locates the story in, if any.

    "Loan shark arrested in Bolton", "2,500-home development proposed for
    Trafford countryside", "panto at Trafford Centre". A headline that also
    names a borough place is never treated as elsewhere.
    """
    plain = ROCHDALE_CANAL_RE.sub("the canal", mask_non_place_mentions(normalise_text(title)))
    if any(contains_term(plain, term) for term in STRONG_DIRECT_TERMS | DIRECT_MULTIWORD_TERMS):
        return ""
    if any(has_geographical_context(plain, term) for term in CONTEXT_REQUIRED_TERMS):
        return ""
    for place in sorted(ELSEWHERE_PLACES, key=len, reverse=True):
        pattern = rf"\b(?:{_ELSEWHERE_PREFIXES})\s+(?:the\s+)?{term_pattern(place)}(?!\s+(?:Road|Rd|Street|Lane|Wanderers|FC|Evening\s+News)\b)"
        if place in {"manchester"}:
            pattern = rf"(?<!Greater\s){pattern}"
        if _compiled(pattern, re.IGNORECASE).search(plain):
            return place
    return ""


def copy_has_borough_angle(text: str) -> bool:
    """True when finished copy itself places the story in the borough.

    Source name and stored source evidence are deliberately ignored: this is
    the test of whether the words readers see give a Rochdale reason to be
    in the paper. Road names and district lists do not count.
    """
    plain = mask_non_place_mentions(normalise_text(text))
    # Once a headline puts the story elsewhere, the canal's name is just
    # the canal's name: "the Rochdale Canal at Todmorden".
    plain = ROCHDALE_CANAL_RE.sub("the canal", plain)
    return bool(locality_evidence(plain)["local"])


def locality_evidence(
    text: str,
    source_name: str = "",
    source_url: str = "",
) -> dict[str, Any]:
    plain = mask_non_place_mentions(normalise_text(text), district_lists=False)
    # Impostor and rival checks also see the source name and domain, so a
    # "Swanage News" byline counts against an otherwise bare "near Norden".
    scan_text = " ".join(
        part
        for part in (plain, normalise_text(source_name), domain_of(source_url))
        if part
    )
    evidence: list[str] = []
    score = 0
    anchored = False  # True once evidence stronger than an ambiguous term exists.

    if source_is_denied(source_name, source_url):
        return {"local": False, "score": 0, "evidence": ["denied-source"]}

    overseas = overseas_namesake(scan_text)
    if overseas:
        return {"local": False, "score": 0, "evidence": [f"impostor:{overseas}"]}

    if source_is_trusted_local(source_name, source_url):
        score += 5
        anchored = True
        evidence.append("trusted-local-source")

    for term in STRONG_DIRECT_TERMS:
        if contains_term(plain, term):
            if term_is_impostor(scan_text, term):
                evidence.append(f"impostor:{term}")
                continue
            score += 5
            anchored = True
            evidence.append(f"strong-place:{term}")

    for term in sorted(DIRECT_MULTIWORD_TERMS, key=len, reverse=True):
        if contains_term(plain, term):
            score += 3
            anchored = True
            evidence.append(f"specific-place:{term}")

    # Structural rule: a HEAVY-NAMESAKE borough name alone never
    # establishes locality for an unknown publisher. "In Middleton" is
    # exactly what a Middleton, Nova Scotia crash report says; "from
    # Middleton" is what a Wisconsin obituary says. For known Greater
    # Manchester publishers, or when stronger evidence already anchors the
    # article, these terms keep their full weight; for the open long tail
    # each scores 1, so a lone heavy-namesake name cannot reach the
    # threshold, while two independent borough names together still can.
    # Distinctive names (Heywood, Kirkholt, Falinge, Spotland...) keep
    # full weight from any publisher: their namesakes are rare, and the
    # per-term impostor tables cover the known ones.
    known_gm = source_is_known_gm_publisher(source_name, source_url)
    for term in sorted(CONTEXT_REQUIRED_TERMS, key=len, reverse=True):
        if not has_geographical_context(plain, term):
            continue
        if term_is_impostor(scan_text, term):
            evidence.append(f"impostor:{term}")
            continue
        qualified = re.search(rf"{term_pattern(term)}\s*,\s*Greater Manchester\b", plain, re.I)
        if term in HEAVY_NAMESAKE_TERMS and not (anchored or known_gm or qualified):
            score += 1
        else:
            score += 2
        evidence.append(f"contextual-place:{term}")

    source_text = " ".join(
        part for part in (normalise_text(source_name), domain_of(source_url)) if part
    )
    # Rival evidence only affects unanchored stories. Avoid scanning the
    # full text for every county and city when the decision is already made.
    rivals = [] if anchored else rival_geography_evidence(plain, source_text)
    if rivals:
        # The only positive evidence is ambiguous single-word terms, and the
        # article names somewhere else entirely. Treat it as non-local.
        evidence.extend(rivals)
        return {"local": False, "score": 0, "evidence": evidence}

    return {
        "local": score >= 2,
        "score": score,
        "evidence": evidence,
    }


def is_local(text: str, source_name: str = "", source_url: str = "") -> bool:
    return bool(locality_evidence(text, source_name, source_url)["local"])


def detect_area(
    text: str,
    fallback: str = "",
    source_name: str = "",
    source_url: str = "",
) -> str:
    """Return a proven Rochdale-area location, otherwise an empty string.

    A caller-provided fallback is accepted only for a verified first-party
    Rochdale source. A surname such as Middleton, Wardle or Heywood must never
    become a location merely because the caller supplied "rochdale", and a
    namesake elsewhere (Norden Farm in Maidenhead, Castleton in Derbyshire)
    must never be tagged as the borough's area of the same name.
    """
    plain = normalise_text(text)
    scan_text = " ".join(
        part
        for part in (plain, normalise_text(source_name), domain_of(source_url))
        if part
    )

    if overseas_namesake(scan_text):
        return ""

    # Specific area matching first.
    for area, terms in AREA_KEYWORDS.items():
        if area == "rochdale":
            continue
        for term in sorted(terms, key=len, reverse=True):
            if term_is_impostor(scan_text, term):
                continue
            if " " in term:
                if contains_term(plain, term):
                    return area
            elif has_geographical_context(plain, term):
                return area

    if contains_term(plain, "rochdale"):
        return "" if term_is_impostor(scan_text, "rochdale") else "rochdale"

    if fallback and source_is_trusted_local(source_name, source_url):
        return fallback

    return ""


def has_disqualifying_evidence(
    text: str,
    source_name: str = "",
    source_url: str = "",
) -> bool:
    """True when the article shows impostor or rival-geography evidence.

    Weak acceptance paths elsewhere in the pipeline (traffic-desk copy, a
    borough place name appearing in finished text) must never override this:
    the wrong-town articles that motivated the negative-evidence rules all
    mention a borough place name precisely BECAUSE the namesake fooled the
    system. Anchored articles (a genuine Rochdale mention, a specific
    multi-word local place, a trusted source) never report rival evidence,
    so they are never disqualified here.
    """
    evidence = locality_evidence(text, source_name, source_url)["evidence"]
    return any(item.startswith(("impostor:", "rival-", "denied-source")) for item in evidence)


def article_is_local(article: dict[str, Any]) -> bool:
    text = " ".join(
        str(article.get(field) or "")
        for field in (
            "title",
            "excerpt",
            "summary",
            "content_html",
            "event_location",
        )
    )
    return is_local(
        text,
        str(article.get("source_name") or ""),
        str(article.get("source_url") or ""),
    )
