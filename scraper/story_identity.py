"""Story clustering and de-duplication for Rochdale Daily.

This module deliberately has no third-party dependencies.  It is used twice by
``scraper.py``: first to cluster newly discovered source records, and again to
collapse the existing ``articles.json`` feed with newly rewritten articles.

The matcher uses a strict ordinary threshold plus a guarded "ongoing story"
route.  The guarded route is important for rolling news where publishers use
very different wording for the same underlying development (for example
"repatriate", "deport" and "take back").
"""

from __future__ import annotations

import hashlib
import html
from functools import lru_cache
import re
from datetime import datetime, timezone
from typing import Any, Iterable
from urllib.parse import urlparse, urlunparse


# Per-record memo for dedupe_article_records only. Clustering compares every
# record with every other (~650,000 pairs for 800 stories) and each comparison
# recomputed the same per-record text features from scratch: merge_feeds.py
# spent 93s of every push-race recovery here (30 Nov 2026), long enough for
# main to move again. Inside that loop the records are private copies that are
# never mutated, so a feature is computed once per record. The memo exists only
# while the loop runs (ids are reused afterwards) and set results are handed
# out as copies, so callers see exactly what an uncached call returns.
# id(record) -> (record, {function name: result}). Only the loop's own records
# are registered, and the stored object is checked with `is`, so a temporary
# dict that happens to reuse a freed id can never read another record's result.
_RECORD_MEMO: dict[int, tuple[dict[str, Any], dict[str, Any]]] | None = None


def _copy_result(value: Any) -> Any:
    if isinstance(value, set):
        return set(value)
    if isinstance(value, tuple):
        return tuple(_copy_result(part) for part in value)
    return value


def _per_record(function):
    name = function.__name__

    def wrapper(item: Any):
        memo = _RECORD_MEMO
        entry = memo.get(id(item)) if memo is not None else None
        if entry is None or entry[0] is not item:
            return function(item)
        results = entry[1]
        if name not in results:
            results[name] = function(item)
        return _copy_result(results[name])

    wrapper.__name__ = name
    wrapper.__doc__ = function.__doc__
    wrapper.__wrapped__ = function
    return wrapper

TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"\s+")
TOKEN_RE = re.compile(r"[a-z0-9]+")
ENTITY_RE = re.compile(
    r"\b(?:[A-Z][a-z][A-Za-z'-]*|[A-Z]{2,})"
    r"(?:\s+(?:[A-Z][a-z][A-Za-z'-]*|[A-Z]{2,})){1,3}\b"
)
PUBLISHER_SUFFIX_RE = re.compile(r"\s+(?:-|–|—|\|)\s+[^-|–—]{2,45}$")

# Precise incident locations are deliberately narrower than the broad article
# ``area`` field.  "Rochdale" alone is not enough to merge two incidents; a
# street, road, named venue or postcode must match.
STREET_LOCATION_RE = re.compile(
    r"\b(?:[A-Z0-9][A-Za-z0-9'’.-]*\s+){1,5}"
    r"(?i:Road|Rd|Street|St|Avenue|Ave|Lane|Ln|Drive|Dr|Close|Way|"
    r"Crescent|Place|Terrace|Gardens|Square|Parade|Boulevard|Grove|"
    r"Court|Hill|Park|Mews)\b"
)
POSTCODE_RE = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", re.I)
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|[\r\n]+")

STORY_KEY_VERSION = "v3"
DEFAULT_MATCH_THRESHOLD = 0.72
INCIDENT_FACT_WINDOW_HOURS = 72

LOCALITY_ALIASES = {
    "rochdale": "rochdale",
    "heywood": "heywood",
    "middleton": "middleton",
    "littleborough": "littleborough",
    "milnrow": "milnrow",
    "newhey": "newhey",
    "wardle": "wardle",
    "norden": "norden",
    "castleton": "castleton",
    "kirkholt": "kirkholt",
    "spotland": "spotland",
    "falinge": "falinge",
    "deeplish": "deeplish",
    "whitworth": "whitworth",
}

STOPWORDS = {
    "about", "after", "again", "against", "ahead", "also", "among",
    "another", "around", "because", "before", "being", "between",
    "could", "first", "from", "have", "into", "latest", "local",
    "more", "news", "new", "over", "said", "says", "that", "their",
    "there", "these", "they", "this", "through", "today", "under",
    "update", "updates", "what", "when", "where", "which", "with",
    "would", "will", "likely", "expected", "report", "reports",
    "reported", "reportedly", "breaking", "live", "online", "exclusive",
    "rochdale", "heywood", "middleton", "littleborough", "milnrow",
    "newhey", "wardle", "norden", "castleton", "kirkholt", "spotland",
    "falinge", "deeplish", "whitworth", "greater", "manchester",
}

GENERIC_ENTITIES = {
    "greater manchester",
    "greater manchester police",
    "rochdale daily",
    "rochdale council",
    "rochdale borough council",
    "rochdale afc",
    "rochdale hornets",
    "bee network",
    "national highways",
    "northern care alliance",
    "pennine care",
    "united kingdom",
    "crown oil arena",
    "facebook events",
    "house of commons",
}

# A publication's name and page furniture are not what a story is about.
# Every Rochdale Times article carries "Rochdale Times" (and often "Read More"),
# so counting them as named entities made ANY two of its articles share an
# entity; one shared action word ("reject") then routed them through
# ongoing_story_match to a forced 0.78 merge. Measured 23 Oct 2026: five live
# records fused 3-5 unrelated Rochdale Times stories (a garden-fence appeal
# under a car-wash URL; crime-gang and scam stories swallowed by a Hopwood
# Hall ruling; planning and junction closures inside a survivors-support
# story). The item's own source names are excluded dynamically as well, so a
# new publisher cannot reopen the hole.
PUBLISHER_AND_FURNITURE_ENTITIES = {
    "rochdale times", "rochdale online", "rochdale observer",
    "roch valley radio", "manchester evening news", "oldham times",
    "bury times", "bolton news", "lancashire telegraph", "bbc news",
    "bbc manchester", "itv news", "sky news", "about manchester",
    "i love manchester", "google news", "yahoo news",
    "read more", "read full", "full story", "click here", "find out more",
    "share this", "sign up", "latest news", "related articles",
    "related stories", "more news", "most read",
}


@lru_cache(maxsize=256)
def _publisher_cutter(ignored: frozenset[str]) -> "re.Pattern[str]":
    return re.compile(
        r"(?<![A-Za-z0-9])(?:"
        + "|".join(re.escape(name) for name in sorted(ignored, key=len, reverse=True) if name)
        + r")(?![A-Za-z0-9])",
        re.I,
    )


def _publisher_entities(item: Any) -> set[str]:
    names = {str(get_value(item, "source_name", "") or "")}
    for related in get_value(item, "related_sources", []) or []:
        if isinstance(related, dict):
            names.add(str(related.get("name") or ""))
    names.update(str(name or "") for name in (get_value(item, "source_names", []) or []))
    return {normalise_text(name).lower() for name in names if name} | PUBLISHER_AND_FURNITURE_ENTITIES

# Words which commonly create false two-word "entities" in title case.
ENTITY_VERB_WORDS = {
    "announces", "announced", "backs", "backed", "calls", "called",
    "charges", "charged", "confirms", "confirmed", "declines", "denies",
    "discusses", "faces", "launches", "likely", "opens", "rejects",
    "responds", "says", "signs", "speaks", "wins", "won",
}

AUTHORITATIVE_ACTION_WORDS = {
    "announces", "announced", "confirms", "confirmed", "signs", "signed",
    "launches", "launched", "opens", "opened", "closes", "closed",
    "issues", "issued", "arrests", "arrested", "charges", "charged",
    "wins", "won", "appoints", "appointed", "sentences", "sentenced",
}

FOLLOWUP_WORDS = {
    "interview", "reaction", "discusses", "speaks", "explains", "responds",
    "preview", "gallery", "pictures", "video", "watch", "hear from",
}

CATEGORY_FAMILIES = {
    "traffic": "transport",
    "transport": "transport",
    "crime": "crime",
    "politics": "public-affairs",
    "community": "community",
    "charity": "community",
    "health": "health",
    "education": "education",
    "sport": "sport",
    "events": "events",
    "business": "business",
    "environment": "environment",
    "news": "news",
}

HARD_NEWS_FAMILIES = {"crime", "news", "public-affairs"}

# The replacements below are concepts, not headline-specific exceptions.  They
# let semantically equivalent wording converge before token comparison.
PHRASE_ALIASES: tuple[tuple[re.Pattern[str], str], ...] = (
    # Family-role and emergency wording equivalence.  These are used for
    # matching only; the published wording is never rewritten by this module.
    (re.compile(r"\b(?:mum|mom|mummy|mommy)\b", re.I), " mother "),
    (re.compile(r"\b(?:dad|daddy)\b", re.I), " father "),
    (re.compile(r"\b(?:blaze|blazes)\b", re.I), " fire "),
    (re.compile(r"\bbreak[- ]?in(?:s)?\b", re.I), " burglary "),
    (re.compile(r"\bmugg(?:ed|ing|ings)\b", re.I), " robbery "),
    (
        re.compile(r"\bgrooming[- ]gang\s+(?:ring)?leader\b", re.I),
        " groominggang gangleader ",
    ),
    (re.compile(r"\bgrooming[- ]gangs?\b", re.I), " groominggang "),
    (re.compile(r"\b(?:gang\s+)?ringleader\b|\bgang\s+leader\b", re.I), " gangleader "),
    (re.compile(r"\battempted\s+murder\b", re.I), " attemptedmurder "),
    (re.compile(r"\btrain\s+stabbing\b", re.I), " trainstabbing "),
    (re.compile(r"\bknife\s+attack\b", re.I), " knifeattack "),
    (re.compile(r"\broad\s+traffic\s+(?:collision|crash)\b", re.I), " collision "),
    (
        re.compile(
            r"\b(?:take|takes|taking|accept|accepts|accepted|send|sends|sending)\s+"
            r"(?:(?:him|her|them|the|a|an)\s+)?back\b",
            re.I,
        ),
        " deport ",
    ),
    (re.compile(r"\brepatriat(?:e|es|ed|ing|ion|ions)\b", re.I), " deport "),
    (re.compile(r"\bdeport(?:ation|ations|ed|ing|s)?\b", re.I), " deport "),
    (
        re.compile(
            r"\b(?:refus(?:e|es|ed|ing|al)|reject(?:s|ed|ing|ion)?|"
            r"declin(?:e|es|ed|ing)|won[’']?t|will\s+not)\b",
            re.I,
        ),
        " reject ",
    ),
    (
        re.compile(
            r"\b(?:law|laws|legislation|legal)\s+"
            r"(?:is\s+|to\s+be\s+|could\s+be\s+|will\s+be\s+)?"
            r"(?:chang(?:e|es|ed|ing)|amend(?:ed|ment|ments|ing)?)\b",
            re.I,
        ),
        " lawchange ",
    ),
    (
        re.compile(
            r"\b(?:chang(?:e|es|ed|ing)|amend(?:ed|ment|ments|ing)?)\s+"
            r"(?:the\s+)?(?:law|laws|legislation)\b",
            re.I,
        ),
        " lawchange ",
    ),
)

TOKEN_ALIASES = {
    "announced": "announce", "announces": "announce", "announcing": "announce",
    "arrested": "arrest", "arrests": "arrest", "arresting": "arrest",
    "charged": "charge", "charges": "charge", "charging": "charge",
    "convicted": "convict", "conviction": "convict", "convictions": "convict",
    "sentenced": "sentence", "sentences": "sentence", "sentencing": "sentence",
    "stabbed": "stabbing", "stabs": "stabbing",
    "shot": "shooting", "shoots": "shooting",
    "assaulted": "assault", "assaults": "assault", "attacked": "assault",
    "attacks": "assault", "beaten": "assault", "battered": "assault",
    "robbed": "robbery", "robs": "robbery",
    "burgled": "burglary", "burglaries": "burglary",
    "stolen": "theft", "stole": "theft", "steals": "theft",
    "killed": "kill", "kills": "kill",
    "murdered": "murder", "murders": "murder",
    "died": "death", "dies": "death", "dead": "death",
    "collided": "collision", "crashed": "collision", "crashes": "collision",
    "blaze": "fire", "blazes": "fire", "fires": "fire",
    "hospitalized": "hospitalised", "hospitalization": "hospitalised",
    "closed": "closure", "closes": "closure",
    "opened": "open", "opens": "open",
    "signed": "sign", "signing": "sign", "signs": "sign",
    "appointed": "appoint", "appoints": "appoint",
    "resigned": "resign", "resigns": "resign",
    "released": "release", "releases": "release",
}

ACTION_CONCEPTS = {
    "announce", "appoint", "arrest", "assault", "ban", "burglary", "charge",
    "closure", "collision", "convict", "death", "deport", "deny", "fire",
    "fraud", "investigate", "kill", "kidnap", "lawchange", "murder", "open",
    "reject", "release", "resign", "robbery", "sentence", "shooting", "sign",
    "stabbing", "theft", "trial", "vandalism", "win",
}

# Publication verbs shared by unrelated stories ("announced", "launches",
# "opens").  They still contribute to similarity scoring, but they are never
# evidence AGAINST subject divergence: two different programmes at the same
# venue are both "announced".
BLAND_ACTION_CONCEPTS = {"announce", "launch", "open"}

# A shared incident concept is required by the structured incident matcher.
# This covers both crimes and non-criminal emergencies such as fires.
INCIDENT_CONCEPTS = {
    "arson", "assault", "attemptedmurder", "burglary", "collision", "death",
    "fire", "fraud", "kidnap", "kill", "knifeattack", "murder", "robbery",
    "shooting", "stabbing", "theft", "trainstabbing", "vandalism",
}

VICTIM_OUTCOME_MARKERS = {
    "assault", "attack", "death", "die", "died", "escape", "escaped",
    "escaping", "fire", "found dead", "hospital", "hospitalised", "hurt",
    "injured", "kill", "killed", "murder", "rescued",
    "robbed", "shot", "stabbing", "stabbed", "treated", "victim",
}

PERPETRATOR_MARKERS = {
    "accused", "arrest", "arrested", "attacker", "charged", "convict",
    "convicted", "jailed", "offender", "perpetrator", "police seek",
    "sentenced", "suspect", "wanted",
}

ETHNICITY_ALIASES = {
    "british pakistani": "pakistani",
    "pakistani": "pakistani",
    "british indian": "indian",
    "indian": "indian",
    "british bangladeshi": "bangladeshi",
    "bangladeshi": "bangladeshi",
    "british chinese": "chinese",
    "chinese": "chinese",
    "british asian": "asian",
    "south asian": "south-asian",
    "east asian": "east-asian",
    "asian": "asian",
    "black": "black",
    "black british": "black",
    "white": "white",
    "white british": "white",
    "mixed race": "mixed",
    "mixed-race": "mixed",
    "middle eastern": "middle-eastern",
    "arab": "arab",
}

STREET_SUFFIX_ALIASES = {
    "rd": "road", "st": "street", "ave": "avenue", "ln": "lane",
    "dr": "drive",
}

# Compound concepts are strong enough to support an ongoing-story match when
# at least one other guarded signal is present.  Two shared compounds are a
# particularly strong subject identity.
STRONG_SUBJECT_CONCEPTS = {
    "groominggang", "gangleader", "attemptedmurder", "trainstabbing",
    "knifeattack",
}

GENERIC_SUBJECT_WORDS = {
    "authority", "authorities", "boss", "case", "court", "council",
    "country", "government", "leader", "man", "men", "minister", "mp",
    "official", "officials", "people", "person", "police", "public",
    "resident", "residents", "service", "services", "story", "woman", "women",
    "mother", "father", "child", "children", "girl", "boy", "victim",
}



def get_value(item: Any, name: str, default: Any = "") -> Any:
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def normalise_text(value: Any) -> str:
    return _normalise_text_cached(str(value or ""))


@lru_cache(maxsize=16384)
def _normalise_text_cached(raw: str) -> str:
    text = html.unescape(raw)
    text = TAG_RE.sub(" ", text)
    return SPACE_RE.sub(" ", text).strip()


def strip_publisher_suffix(value: Any) -> str:
    title = normalise_text(value)
    return PUBLISHER_SUFFIX_RE.sub("", title).strip()


def canonicalise_url(url: str) -> str:
    return _canonicalise_url_text(str(url or "").strip())


# A pure function of the text, called ~700,000 times in one feed merge.
@lru_cache(maxsize=65536)
def _canonicalise_url_text(raw: str) -> str:
    if not raw:
        return ""
    parsed = urlparse(raw)
    if not parsed.netloc and not parsed.path:
        return ""

    query_parts = []
    for part in parsed.query.split("&"):
        lower = part.lower()
        if part and not lower.startswith(
            ("utm_", "fbclid=", "gclid=", "at_medium=", "at_campaign=")
        ):
            query_parts.append(part)

    return urlunparse((
        parsed.scheme or "https",
        parsed.netloc.lower(),
        parsed.path.rstrip("/"),
        "",
        "&".join(query_parts),
        "",
    ))


def text_fields(item: Any, *, title_only: bool = False) -> list[str]:
    fields = ("source_title", "title") if title_only else (
        "source_title", "title", "source_summary", "summary", "excerpt",
        "source_body_excerpt", "content_html", "event_location",
    )
    values = []
    for field in fields:
        value = get_value(item, field, "")
        if value:
            values.append(normalise_text(value))
    return values


@_per_record
def combined_text(item: Any) -> str:
    return normalise_text(" ".join(text_fields(item)))


def _apply_phrase_aliases(text: str) -> str:
    value = html.unescape(text).replace("’", "'")
    for pattern, replacement in PHRASE_ALIASES:
        value = pattern.sub(replacement, value)
    return value.lower()


def _canonical_token(token: str) -> str:
    token = TOKEN_ALIASES.get(token, token)
    if token in STOPWORDS:
        return ""
    # Very light plural normalisation.  Avoid broad stemming because names and
    # street names are important to local-news identity.
    if len(token) > 5 and token.endswith("ies"):
        token = token[:-3] + "y"
    elif len(token) > 5 and token.endswith("s") and not token.endswith("ss"):
        token = token[:-1]
    return TOKEN_ALIASES.get(token, token)


def concept_sequence_from_text(text: str) -> list[str]:
    # Pure function of the text. Pairwise story comparison on the frontpage
    # feed calls this ~90k times per publish for a few hundred distinct
    # strings, so the tokenisation is memoised; callers get a fresh list.
    return list(_concept_sequence_cached(text))


@lru_cache(maxsize=16384)
def _concept_sequence_cached(text: str) -> tuple[str, ...]:
    aliased = _apply_phrase_aliases(text)
    output: list[str] = []
    for raw in TOKEN_RE.findall(aliased):
        token = _canonical_token(raw)
        if len(token) >= 3 and token:
            output.append(token)
    return tuple(output)


def title_concept_sequence(item: Any) -> list[str]:
    title = strip_publisher_suffix(
        get_value(item, "source_title", "") or get_value(item, "title", "")
    )
    return concept_sequence_from_text(title)


@_per_record
def title_tokens(item: Any) -> set[str]:
    return set(title_concept_sequence(item))


@_per_record
def content_tokens(item: Any) -> set[str]:
    tokens: set[str] = set()
    for text in text_fields(item):
        tokens.update(concept_sequence_from_text(text))
    return tokens


@_per_record
def title_bigrams(item: Any) -> set[str]:
    sequence = title_concept_sequence(item)
    return {
        f"{left}:{right}"
        for left, right in zip(sequence, sequence[1:])
        if left != right
    }


@_per_record
def action_tokens(item: Any) -> set[str]:
    return content_tokens(item) & ACTION_CONCEPTS


@_per_record
def incident_tokens(item: Any) -> set[str]:
    """Return canonical crime/emergency concepts explicitly present."""
    return content_tokens(item) & INCIDENT_CONCEPTS


def _semantic_sentences(item: Any) -> list[str]:
    sentences: list[str] = []
    for field_text in text_fields(item):
        for sentence in SENTENCE_RE.split(normalise_text(field_text)):
            semantic = _apply_phrase_aliases(sentence).strip().lower()
            if semantic:
                sentences.append(semantic)
    return sentences


def _contains_marker(text: str, markers: set[str]) -> bool:
    return any(marker in text for marker in markers)


def _mask_obvious_perpetrators(text: str) -> str:
    descriptor = r"(?:man|male|woman|female|boy|girl)"
    marker = (
        r"(?:accused|arrested|attacker|charged|convicted|jailed|offender|"
        r"perpetrator|sentenced|suspect|wanted)"
    )
    text = re.sub(
        rf"\b{descriptor}\b\s+(?:was\s+|has\s+been\s+)?{marker}\b",
        " ",
        text,
    )
    text = re.sub(
        rf"\b{marker}\b.{{0,24}}\b{descriptor}\b",
        " ",
        text,
    )
    return text


@_per_record
def victim_genders(item: Any) -> set[str]:
    """Extract explicitly described victim genders without inferring identity.

    Family-role semantics are normalised first, so ``mum`` and ``mother`` both
    become a female-victim signal when they occur with an injury/outcome term.
    """
    genders: set[str] = set()
    female_terms = (
        "mother", "woman", "women", "female", "girl", "daughter", "wife",
        "grandmother",
    )
    male_terms = (
        "father", "man", "men", "male", "boy", "son", "husband",
        "grandfather",
    )

    for sentence in _semantic_sentences(item):
        if not _contains_marker(sentence, VICTIM_OUTCOME_MARKERS):
            continue
        candidate = _mask_obvious_perpetrators(sentence)
        if any(re.search(rf"\b{re.escape(term)}\b", candidate) for term in female_terms):
            genders.add("female")
        if any(re.search(rf"\b{re.escape(term)}\b", candidate) for term in male_terms):
            genders.add("male")
    return genders


def _perpetrator_windows(item: Any) -> list[str]:
    windows: list[str] = []
    for sentence in _semantic_sentences(item):
        for marker in PERPETRATOR_MARKERS:
            start = sentence.find(marker)
            if start < 0:
                continue
            windows.append(sentence[max(0, start - 100): start + len(marker) + 100])
    return windows


@_per_record
def perpetrator_genders(item: Any) -> set[str]:
    genders: set[str] = set()
    for window in _perpetrator_windows(item):
        if re.search(r"\b(?:man|male|boy)\b", window):
            genders.add("male")
        if re.search(r"\b(?:woman|female|girl)\b", window):
            genders.add("female")
    return genders


@_per_record
def perpetrator_ethnicities(item: Any) -> set[str]:
    """Return only explicit ethnicity descriptors; never infer from names."""
    ethnicities: set[str] = set()
    for window in _perpetrator_windows(item):
        for phrase, canonical in ETHNICITY_ALIASES.items():
            if re.search(rf"\b{re.escape(phrase)}\b", window):
                ethnicities.add(canonical)
    return ethnicities


def _normalise_location(value: Any) -> str:
    words = TOKEN_RE.findall(normalise_text(value).lower())
    if not words:
        return ""
    words[-1] = STREET_SUFFIX_ALIASES.get(words[-1], words[-1])
    return " ".join(words)


@_per_record
def precise_locations(item: Any) -> set[str]:
    """Extract street/venue/postcode locations, excluding broad town areas."""
    locations: set[str] = set()
    generic = {
        "rochdale", "rochdale area", "rochdale borough", "greater manchester",
        "heywood", "middleton", "littleborough", "milnrow", "newhey",
        "wardle", "norden", "castleton", "kirkholt", "spotland", "falinge",
        "deeplish",
    }

    for field_text in text_fields(item):
        for match in STREET_LOCATION_RE.findall(field_text):
            location = _normalise_location(match)
            if location and location not in generic:
                locations.add(location)
        for match in POSTCODE_RE.findall(field_text):
            locations.add(SPACE_RE.sub("", match).lower())

    event_location = normalise_text(get_value(item, "event_location", ""))
    if event_location:
        for match in STREET_LOCATION_RE.findall(event_location):
            location = _normalise_location(match)
            if location and location not in generic:
                locations.add(location)
        normalised_event = _normalise_location(event_location)
        if (
            normalised_event
            and normalised_event not in generic
            and len(normalised_event.split()) >= 2
        ):
            locations.add(normalised_event)

    return locations


@_per_record
def incident_locations(item: Any) -> set[str]:
    """Return all explicit incident locations, from streets down to locality.

    A matching named street/postcode remains the strongest signal, but a shared
    explicit locality such as ``Littleborough`` also counts as the same location
    for the user's structured incident rule.  The value must be present in the
    record or its text; a missing area is never silently treated as Rochdale.
    """
    locations = set(precise_locations(item))

    explicit_area = _normalise_location(get_value(item, "area", ""))
    if explicit_area in LOCALITY_ALIASES:
        locations.add(LOCALITY_ALIASES[explicit_area])

    event_location = _normalise_location(get_value(item, "event_location", ""))
    if event_location in LOCALITY_ALIASES:
        locations.add(LOCALITY_ALIASES[event_location])

    haystack = combined_text(item).lower()
    for phrase, canonical in LOCALITY_ALIASES.items():
        if re.search(rf"\b{re.escape(phrase)}\b", haystack):
            locations.add(canonical)

    return locations


def incident_fact_match(left: Any, right: Any) -> bool:
    """Match reports using the user's explicit incident-fact rules.

    Rules:
    * same location + same incident/crime + same victim gender; or
    * same location + same incident/crime + same perpetrator gender and same
      explicitly stated ethnicity.

    ``mum`` and ``mother`` are treated as the same female-victim concept, while
    ``blaze`` and ``fire`` are treated as the same incident concept.  Reports
    must be within 72 hours.  Ethnicity is only read from explicit article text
    and is never inferred from a person's name or image.
    """
    left_date, right_date = _parsed_datetime(left), _parsed_datetime(right)
    if left_date is None or right_date is None:
        return False
    if abs((left_date - right_date).total_seconds()) > INCIDENT_FACT_WINDOW_HOURS * 3600:
        return False

    left_precise = precise_locations(left)
    right_precise = precise_locations(right)
    if left_precise and right_precise:
        # When both reports name a street, venue or postcode, the precise
        # location must match; a shared broad area must not override a conflict.
        shared_locations = left_precise & right_precise
    elif left_precise or right_precise:
        # One report names a street and the other names only the town. The
        # town alone is not the same place: on 14 Nov 2026 the editor's
        # Buckley Hall Prison article (no street; mentions assaults, a man and
        # Rochdale) matched a police appeal on King Street and an attack on
        # Boundary Street on exactly that, took the appeal's id, and both
        # stories left the live feed. Same route: a flat-fire death in
        # Middleton against a feature on the borough's war dead.
        return False
    else:
        shared_locations = incident_locations(left) & incident_locations(right)
    if not shared_locations:
        return False

    shared_incidents = incident_tokens(left) & incident_tokens(right)
    if not shared_incidents:
        return False

    if victim_genders(left) & victim_genders(right):
        return True

    same_perpetrator_gender = perpetrator_genders(left) & perpetrator_genders(right)
    same_explicit_ethnicity = (
        perpetrator_ethnicities(left) & perpetrator_ethnicities(right)
    )
    if same_perpetrator_gender and same_explicit_ethnicity:
        return True

    return False


@_per_record
def subject_tokens(item: Any) -> set[str]:
    tokens = title_tokens(item)
    return {
        token for token in tokens
        if token not in ACTION_CONCEPTS
        and token not in GENERIC_SUBJECT_WORDS
        and token not in STOPWORDS
    }


@_per_record
def named_entities(item: Any) -> set[str]:
    entities: set[str] = set()
    ignored = _publisher_entities(item)
    # Cut publisher names and link text out BEFORE extraction: left in, they
    # glue onto neighbouring capitals ("Read More Rochdale Times") and slip
    # past an exact-match list as a longer fake entity.
    cutter = _publisher_cutter(frozenset(ignored))
    # Analyse fields separately so the end of a headline cannot join the start
    # of an excerpt into a fake entity such as "Leader Pakistan".
    for field_text in text_fields(item):
        field_text = cutter.sub(" . ", field_text)
        for match in ENTITY_RE.findall(field_text):
            entity = normalise_text(match).lower()
            words = entity.split()
            if entity in GENERIC_ENTITIES or entity in ignored or len(words) < 2:
                continue
            if all(word in STOPWORDS for word in words):
                continue
            if any(word in ENTITY_VERB_WORDS for word in words):
                continue
            entities.add(entity)
    return entities


def primary_entity(item: Any) -> str:
    entities = named_entities(item)
    if not entities:
        return ""
    text = combined_text(item).lower()
    ranked = sorted(
        entities,
        key=lambda entity: (
            text.count(entity),
            len(entity.split()),
            len(entity),
            entity,
        ),
        reverse=True,
    )
    return ranked[0]


def jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


@_per_record
def _parsed_datetime(item: Any) -> datetime | None:
    raw = (
        get_value(item, "event_start_at", "")
        or get_value(item, "published_at", "")
        or get_value(item, "source_published_at", "")
    )
    try:
        value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def date_key(item: Any) -> str:
    value = _parsed_datetime(item)
    return value.date().isoformat() if value else ""


def hours_apart(left: Any, right: Any) -> float:
    first, second = _parsed_datetime(left), _parsed_datetime(right)
    if first is None or second is None:
        return 0.0
    return abs((first - second).total_seconds()) / 3600


@_per_record
def category_family(item: Any) -> str:
    category = str(
        get_value(item, "category", "")
        or (
            (get_value(item, "types", []) or ["news"])[0]
            if isinstance(get_value(item, "types", []), list)
            else "news"
        )
        or "news"
    ).lower()
    return CATEGORY_FAMILIES.get(category, category)


def family_key(item: Any) -> str:
    family = category_family(item)
    return "hard-news" if family in HARD_NEWS_FAMILIES else family


# Cross-family merging needs this many shared subject tokens. One event is
# routinely categorised differently by different publishers - a shisha lounge
# closed over carbon monoxide read as "business" to one source and
# "environment" to another - and an exact family match then made the two
# reports permanently unmergeable.
#
# Relaxing the family rule outright is not safe: measured against the live
# feed it merged a Baguley Crescent day of action into that same closure,
# because once the family check passes, nothing else separates two unrelated
# Rochdale stories from the same week. The family rule had been silently doing
# that work.
#
# So cross-family matches must show positive evidence instead. The two shisha
# reports share four subject tokens (carbon, lounge, monoxide, shisha); the
# closure and the day of action share none.
CROSS_FAMILY_SUBJECT_OVERLAP = 3


def categories_compatible(left: Any, right: Any) -> bool:
    left_family = category_family(left)
    right_family = category_family(right)
    if left_family == right_family:
        return True
    if {left_family, right_family} <= HARD_NEWS_FAMILIES:
        return True
    shared = subject_tokens(left) & subject_tokens(right)
    return len(shared) >= CROSS_FAMILY_SUBJECT_OVERLAP


def area_key(item: Any) -> str:
    return str(get_value(item, "area", "") or "rochdale").lower()


def areas_compatible(left: Any, right: Any) -> bool:
    left_area, right_area = area_key(left), area_key(right)
    return left_area == right_area or "rochdale" in {left_area, right_area}


def story_window_hours(left: Any, right: Any) -> float:
    families = {category_family(left), category_family(right)}
    if families <= HARD_NEWS_FAMILIES:
        return 14 * 24
    if families == {"events"}:
        return 60 * 24
    if families <= {"transport"}:
        return 48
    if families <= {"sport"}:
        return 7 * 24
    return 7 * 24


def _shared_person_or_named_entity(left: Any, right: Any) -> bool:
    shared = named_entities(left) & named_entities(right)
    return bool(shared)


def _subject_divergence(left: Any, right: Any) -> bool:
    """True when two items are DIFFERENT stories sharing a venue or place.

    The live failure: "Indoor 5 A Side Football Sessions Announced at
    Whitworth Swimming Baths" merged with "Back Care Yoga Sessions ... at
    Whitworth Swimming Baths" and published a football headline over a yoga
    body.  The shared entity was the venue, the "shared subjects" were the
    venue's own words, and the real subjects (football/indoor vs
    yoga/back/care) were completely disjoint.

    Divergence requires each side to have at least two distinctive subject
    tokens the other lacks, at most one genuinely shared subject once the
    shared entities' own words are set aside, and no shared strong compound,
    incident or action concepts.  Genuine rolling stories fail at least one
    of those conditions, so this never blocks a real follow-up.
    """
    shared_entities = named_entities(left) & named_entities(right)
    entity_words: set[str] = set()
    for entity in shared_entities:
        entity_words.update(concept_sequence_from_text(entity))

    left_subject, right_subject = subject_tokens(left), subject_tokens(right)
    shared_beyond_entity = (left_subject & right_subject) - entity_words
    left_distinct = left_subject - right_subject - entity_words
    right_distinct = right_subject - left_subject - entity_words

    if len(left_distinct) < 2 or len(right_distinct) < 2:
        return False
    if len(shared_beyond_entity) > 1:
        return False
    if (left_subject & right_subject) & STRONG_SUBJECT_CONCEPTS:
        return False
    if incident_tokens(left) & incident_tokens(right):
        return False
    meaningful_actions = (
        action_tokens(left) & action_tokens(right)
    ) - BLAND_ACTION_CONCEPTS
    if meaningful_actions:
        return False
    return True


# Different fixtures are different stories (15 Nov 2026).
#
# Match coverage shares almost every word: the club, the league, "defeat",
# "clash", the manager. On 6 Nov 2026 the report of the 4-2 league defeat at
# Port Vale (31 Oct) was folded into the report of the 4-1 Trophy defeat to
# Doncaster Rovers (3 Nov) and left the feed; a "watch Port Vale v Rochdale"
# piece was folded into the FA Cup preview against Fleetwood Town; on 30 Oct
# the Accrington Stanley report and preview and the Grimsby Town draw were all
# folded into a Port Vale preview. What separates them is the opponent, and
# it is in the headline. Same opponent (two previews, or a preview and its
# report) is untouched.
_FIXTURE_CLUBS = frozenset("""
accrington stanley|afc wimbledon|aldershot town|altrincham|arsenal|aston villa|atherton|barnet|barnsley|barrow|
birmingham city|blackburn rovers|blackpool|bolton wanderers|boreham wood|boston united|bradford city|braintree town|
brentford|brighton|bristol city|bristol rovers|bromley|burnley|burton albion|bury|cambridge united|cardiff city|
carlisle united|charlton athletic|chelsea|cheltenham town|chesterfield|colchester united|coventry city|crawley town|
crewe alexandra|crewe|crystal palace|dagenham|derby county|doncaster rovers|eastleigh|everton|exeter city|
fc halifax town|halifax town|fc united of manchester|fleetwood town|forest green rovers|fulham|gateshead|gillingham|
grimsby town|harrogate town|hartlepool united|huddersfield town|hull city|ipswich town|leeds united|leicester city|
leyton orient|lincoln city|liverpool|luton town|maidenhead united|manchester city|manchester united|mansfield town|
middlesbrough|millwall|mk dons|morecambe|newcastle united|newport county|northampton town|norwich city|nottingham forest|
notts county|oldham athletic|oldham|oxford united|peterborough united|plymouth argyle|port vale|portsmouth|preston north end|
queens park rangers|reading|rotherham united|salford city|salford|scunthorpe united|sheffield united|sheffield wednesday|
shrewsbury town|solihull moors|southampton|southend united|southport|stevenage|stockport county|stoke city|sunderland|
sutton united|swansea city|swindon town|tamworth|tottenham hotspur|tranmere rovers|walsall|watford|wealdstone|
west bromwich albion|west ham united|wigan athletic|woking|wolverhampton wanderers|wrexham|wycombe wanderers|yeovil town|
york city|nantwich town|wythenshawe town|wythenshawe|lionesses
""".replace("\n", "").split("|"))
_FIXTURE_CLUB_RE = re.compile(
    r"\b(" + "|".join(sorted((re.escape(club) for club in _FIXTURE_CLUBS if club), key=len, reverse=True)) + r")\b"
)
_FIXTURE_SUFFIX_RE = re.compile(
    r"\b([A-Z][a-z]+(?: [A-Z][a-z]+)? (?:Town|City|United|Rovers|Athletic|Wanderers|County|Albion|Rangers|Stanley|Alexandra|Argyle|Orient))\b"
)


@_per_record
def fixture_opponents(item: Any) -> set[str]:
    """Clubs other than Rochdale named in a headline."""
    title = strip_publisher_suffix(get_value(item, "title", "") or "")
    lowered = title.lower().replace("’", "'")
    found = {match.group(1) for match in _FIXTURE_CLUB_RE.finditer(lowered)}
    found |= {match.group(1).lower() for match in _FIXTURE_SUFFIX_RE.finditer(title)}
    found = {club for club in found if not club.startswith("rochdale")}
    # "crewe" inside "crewe alexandra", "oldham" inside "oldham athletic".
    return {club for club in found if not any(club != other and club in other for other in found)}


def different_fixtures(left: Any, right: Any) -> bool:
    """True when two sport stories name different opponents in their headlines."""
    if category_family(left) != "sport" or category_family(right) != "sport":
        return False
    left_clubs, right_clubs = fixture_opponents(left), fixture_opponents(right)
    if not left_clubs or not right_clubs:
        return False
    for mine in left_clubs:
        for theirs in right_clubs:
            if mine == theirs or mine in theirs or theirs in mine:
                return False
    return True


@_per_record
def missing_person_report(item: Any) -> bool:
    text = combined_text(item).lower()
    return bool(re.search(r"\bmissing\b", text) and re.search(
        r"\b(?:person|people|man|woman|boy|girl|child|teenager|aged|year.old|appeal|whereabouts)\b", text
    ))


@_per_record
def missing_person_facts(item: Any) -> tuple[set[str], set[str], set[str]]:
    # Headline/summary/body facts only: attribution and shared police/borough
    # names are never evidence that two appeals concern the same person.
    text = combined_text(item)
    ages = set(re.findall(r"\b(\d{1,3})[ -]year[ -]old\b|\baged\s+(\d{1,3})\b", text, re.I))
    ages = {a or b for a, b in ages}
    names: set[str] = set()
    for pattern in (
        r"\bnamed\s+([A-Z][a-z]+)",
        r"\b(?:locate|find|tracing|locating)\s+(?:a missing (?:man|woman|boy|girl),?\s*)?([A-Z][a-z]+)",
        r"\b([A-Z][a-z]+),?\s+(?:a\s+)?(?:\d{1,3}[ -]year[ -]old|aged\s+\d{1,3})\b",
        r"\bmissing (?:man|woman|boy|girl),?\s+([A-Z][a-z]+)\b",
    ):
        names.update(name.casefold() for name in re.findall(pattern, text))
    refs = set(re.findall(r"\b(?:log|reference|incident)(?:\s+number)?\s+([A-Z0-9]+(?:[-/][A-Z0-9]+)+)\b", text, re.I))
    return names, ages, {ref.casefold() for ref in refs}


def missing_person_match(left: Any, right: Any) -> bool | None:
    if not (missing_person_report(left) or missing_person_report(right)):
        return None
    if not (missing_person_report(left) and missing_person_report(right)):
        return False
    ln, la, lr = missing_person_facts(left)
    rn, ra, rr = missing_person_facts(right)
    if (ln and rn and ln.isdisjoint(rn)) or (la and ra and la.isdisjoint(ra)):
        return False
    if lr and rr and lr.isdisjoint(rr):
        return False
    urls = [canonicalise_url(str(get_value(item, "source_url", ""))).removesuffix(".amp") for item in (left, right)]
    if urls[0] and urls[0] == urls[1]:
        return True
    if lr & rr:
        return True
    return bool(
        ln & rn and la & ra
        and areas_compatible(left, right)
        and hours_apart(left, right) <= 14 * 24
    )


_OFFICIAL_RECORD_RE = re.compile(
    r"rochdale\.gov\.uk/directory-record/(\d+)"
    r"|publicaccess\.rochdale\.gov\.uk/online-applications/applicationDetails\.do\?.*?keyVal=([A-Za-z0-9]+)",
    re.I,
)


def _official_record_id(url: str) -> str:
    match = _OFFICIAL_RECORD_RE.search(str(url or ""))
    return (match.group(1) or match.group(2) or "") if match else ""


def _distinct_official_records(left_url: str, right_url: str) -> bool:
    """Two different numbered council records are two different things.

    Each council roadworks notice (directory-record/<id>) covers one road and
    each planning application (keyVal) one site. Their headlines share most
    words ("X Street, roadworks in Rochdale from ... 2026"), so notices for
    different streets scored 0.80-0.94 and merged: on 24 Oct 2026 four live
    stories carried 4-17 notices each, and one ran under the headline of a
    notice its text never covered (Trafalgar/Joy Street over Nowell Road)."""
    left_id, right_id = _official_record_id(left_url), _official_record_id(right_url)
    return bool(left_id and right_id and left_id != right_id)


def ongoing_story_match(left: Any, right: Any) -> bool:
    """Guarded low-threshold route for differently worded updates.

    It never runs across incompatible sections, distant dates or unrelated
    areas.  It then requires either a shared named entity or a strong compound
    subject plus corroborating subject/action overlap.
    """
    if _distinct_official_records(
        get_value(left, "source_url", "") or get_value(left, "url", ""),
        get_value(right, "source_url", "") or get_value(right, "url", ""),
    ):
        return False
    if not categories_compatible(left, right):
        return False
    if not areas_compatible(left, right):
        return False
    if hours_apart(left, right) > story_window_hours(left, right):
        return False

    if different_fixtures(left, right):
        return False

    person_match = missing_person_match(left, right)
    if person_match is not None:
        return person_match

    # Structured incident facts override a weak headline similarity score.
    # This is what combines, for example, "mum" and "mother" reports about
    # the same fire on the same named road.
    if incident_fact_match(left, right):
        return True

    # Two different stories at the same venue share the venue's words in
    # their titles, so every title-overlap branch below is fooled by them.
    # Once the subjects have provably diverged, no wording-based route may
    # merge the pair.
    if _subject_divergence(left, right):
        return False

    left_title, right_title = title_tokens(left), title_tokens(right)
    shared_title = left_title & right_title
    title_score = jaccard(left_title, right_title)

    left_subject, right_subject = subject_tokens(left), subject_tokens(right)
    shared_subject = left_subject & right_subject
    shared_strong = shared_subject & STRONG_SUBJECT_CONCEPTS
    shared_actions = action_tokens(left) & action_tokens(right)
    shared_bigrams = title_bigrams(left) & title_bigrams(right)

    if _shared_person_or_named_entity(left, right):
        if shared_actions or len(shared_title) >= 2 or title_score >= 0.22:
            return True

    # Two exact compound subjects identify the same underlying case even when
    # one source concentrates on a law change and another on a foreign state's
    # refusal.  This is the route used by the grooming-gang deportation cluster.
    if len(shared_strong) >= 2:
        return True

    if shared_strong and len(shared_subject) >= 2 and (
        shared_actions or len(shared_title) >= 3 or shared_bigrams
    ):
        return True

    if len(shared_title) >= 4 and title_score >= 0.42:
        return True

    smaller = min(len(left_title), len(right_title))
    if smaller >= 5 and len(shared_title) / smaller >= 0.72:
        return True

    return False


# A homepage or section index is where a story was found, not which story it
# is. Measured 14 Dec 2026 in articles.json: eight stories recorded only
# https://www.gmp.police.uk/, seven https://www.facebook.com/, two
# https://www.rochdale.gov.uk/news - and an identical URL scored 1.0, so the
# Touchstones restoration and the death of veteran Kenneth Wright matched.
INDEX_SEGMENTS = frozenset({
    "news", "latest", "latest-news", "media", "press", "press-releases", "newsroom",
    "updates", "blog", "articles", "events", "whats-on", "home", "index", "posts",
})


def is_specific_url(url: str) -> bool:
    """True when the URL names one item rather than a site or section index."""
    path = re.sub(r"^[a-z]+://[^/]+", "", str(url or "").strip().lower()).split("?")[0].split("#")[0]
    segments = [part for part in path.split("/") if part]
    if not segments:
        return False
    last = segments[-1].rsplit(".", 1)[0]
    return last not in INDEX_SEGMENTS


def story_similarity(left: Any, right: Any) -> float:
    person_match = missing_person_match(left, right)
    if person_match is not None:
        return 1.0 if person_match else 0.0
    left_url = canonicalise_url(
        get_value(left, "source_url", "") or get_value(left, "url", "")
    )
    right_url = canonicalise_url(
        get_value(right, "source_url", "") or get_value(right, "url", "")
    )
    if left_url and right_url and left_url == right_url and is_specific_url(left_url):
        return 1.0
    if _distinct_official_records(left_url, right_url):
        return 0.0

    if not categories_compatible(left, right):
        return 0.0
    if not areas_compatible(left, right):
        return 0.0
    if hours_apart(left, right) > story_window_hours(left, right):
        return 0.0

    if different_fixtures(left, right):
        return 0.0

    score = 0.0

    left_entities = named_entities(left)
    right_entities = named_entities(right)
    shared_entities = left_entities & right_entities
    if shared_entities:
        score += 0.34
        score += min(0.12, 0.04 * (len(shared_entities) - 1))

    left_title, right_title = title_tokens(left), title_tokens(right)
    title_score = jaccard(left_title, right_title)
    score += title_score * 0.45

    left_content, right_content = content_tokens(left), content_tokens(right)
    content_score = jaccard(left_content, right_content)
    score += min(0.22, content_score * 0.32)

    left_subject, right_subject = subject_tokens(left), subject_tokens(right)
    shared_subject = left_subject & right_subject
    if shared_subject:
        score += min(0.24, 0.08 * len(shared_subject))
    if shared_subject & STRONG_SUBJECT_CONCEPTS:
        score += 0.12

    shared_actions = action_tokens(left) & action_tokens(right)
    if shared_actions:
        score += min(0.12, 0.06 * len(shared_actions))

    if title_bigrams(left) & title_bigrams(right):
        score += 0.08

    if area_key(left) == area_key(right):
        score += 0.05

    left_source = str(get_value(left, "source_name", "")).lower()
    right_source = str(get_value(right, "source_name", "")).lower()
    if left_source and left_source == right_source:
        score += 0.05

    left_event = str(get_value(left, "event_start_at", "") or "")
    right_event = str(get_value(right, "event_start_at", "") or "")
    if left_event and right_event and date_key(left) == date_key(right):
        score += 0.42

    if _subject_divergence(left, right):
        score *= 0.55

    if ongoing_story_match(left, right):
        score = max(score, 0.78)

    return min(score, 1.0)


# Records that carry their own official identity. Two FSA rating stories have
# near-identical wording ("<name> rated 1 out of 5 for food hygiene") and scored
# as the same story, which would have merged two different takeaways and
# silently dropped one. For these the identity is the record itself: the FSA
# business page plus the rating and its date, carried in the source URL.
_KEYED_RECORD_RE = re.compile(r"^https://ratings\.food\.gov\.uk/business/\d+#rating-\d-\d{4}-\d{2}-\d{2}$")


@_per_record
def keyed_record_identity(record: Any) -> str:
    urls = [get_value(record, "source_url", "")] + list(get_value(record, "source_urls", []) or [])
    for url in urls:
        if isinstance(url, str) and _KEYED_RECORD_RE.match(url.strip()):
            return url.strip()
    return ""


def same_story(left: Any, right: Any) -> bool:
    left_key = keyed_record_identity(left)
    right_key = keyed_record_identity(right)
    if left_key and right_key:
        return left_key == right_key
    # A Morning Briefing lists the day's stories, so its text resembles every
    # one of them. It is only ever the same record as itself. This guard lived
    # in two clustering loops but not here, so any OTHER caller of same_story
    # could still fold a real story into a briefing. Measured 16 Nov 2026:
    # manual_articles' fold-in (briefings are editor records) let the
    # 12 November briefing absorb the Springhill Hospice attacks story's
    # identity, and the injector then deleted the story as a duplicate. The
    # flat-fire death, fire festival and others were lost the same way and
    # logged only as "missing from feed after repeated publication attempts".
    if _is_roundup_like(left) or _is_roundup_like(right):
        return any(
            get_value(left, field, "") and get_value(left, field, "") == get_value(right, field, "")
            for field in ("id", "slug")
        )
    person_match = missing_person_match(left, right)
    if person_match is not None:
        return person_match
    # An identical id is a stronger statement than any text score: two records
    # only carry the same id because the pipeline already decided they are the
    # same story. Three reports of the Britain in Bloom judging sat in the feed
    # separately, two of them sharing an id, because matching went only on text
    # similarity and scored them 0.48-0.59 against a 0.72 threshold.
    #
    # Lowering that threshold was measured and rejected: at 0.65 it merges
    # Oktoberfest into a Halloween rock night, and at 0.60 it merges unrelated
    # roadworks. The false merges arrive before the right ones do, so the fix
    # has to be a stronger signal rather than a weaker bar.
    left_id = str(get_value(left, "id", "") or "").strip()
    right_id = str(get_value(right, "id", "") or "").strip()
    if left_id and left_id == right_id:
        return True

    return story_similarity(left, right) >= DEFAULT_MATCH_THRESHOLD


# Editorial twins (editor, 10 Nov 2026: "remove duplicates as a rule").
#
# The pipeline kept publishing its own rewrite of a story the editor had
# already published by hand: the 'Adam' drug-line sentencing (0.64) and the
# family-gold burglary warning (0.66) each ran twice on the front page, the
# automated copy with a place card instead of her photo. Both pairs score
# under DEFAULT_MATCH_THRESHOLD, and lowering that bar globally was measured
# and rejected (it merges unrelated events first - see same_story()).
#
# The narrower case is safe at a lower bar. Measured 10 Nov 2026 over all 591
# live records: of every editor-vs-automated pair published within 48 hours,
# exactly three score 0.55 or more, and all three are the same story told
# twice (the two above plus the Asda worker story, 0.60). The next pair down
# is 0.48 (a College Bank feature against a different College Bank report).
# Two of the editor's own stories never pass through here: she decides those.
EDITORIAL_TWIN_THRESHOLD = 0.55
EDITORIAL_TWIN_HOURS = 48.0


def _is_roundup_like(record: Any) -> bool:
    # Briefings summarise many stories and resemble each of them (see _is_roundup).
    return bool(ROUNDUP_SLUG_RE.match(str(get_value(record, "slug", "") or ""))
                or str(get_value(record, "id", "") or "").startswith("briefing-"))


def is_editor_record(record: Any) -> bool:
    return bool(get_value(record, "manual_article", False) or get_value(record, "editorial_lock", False))


def editorial_twin(editor: Any, automated: Any) -> bool:
    """True when ``automated`` is the pipeline's copy of the editor's story."""
    if not is_editor_record(editor) or is_editor_record(automated):
        return False
    if _is_roundup_like(editor) or _is_roundup_like(automated):
        return False
    if _parsed_datetime(editor) is None or _parsed_datetime(automated) is None:
        return False
    if same_release_figures(editor, automated):
        return True
    if hours_apart(editor, automated) > EDITORIAL_TWIN_HOURS:
        return False
    if category_family(editor) == "sport" or category_family(automated) == "sport":
        # A preview and a match report two days apart share every name.
        if date_key(editor) != date_key(automated):
            return False
    if not _twin_evidence(editor, automated):
        return False
    return story_similarity(editor, automated) >= EDITORIAL_TWIN_THRESHOLD


_TWIN_FILLER = frozenset({
    "about", "after", "also", "and", "are", "for", "from", "have", "into", "over",
    "says", "said", "that", "the", "their", "this", "what", "when", "where", "which",
    "while", "who", "will", "with", "rochdale", "borough", "local", "news",
})


def _twin_evidence(left: Any, right: Any) -> bool:
    """Shared facts, not just a shared floor.

    ongoing_story_match() lifts some unrelated pairs to 0.78 with nothing in
    common (measured: a Middleton flat-fire death against a war-memorial
    feature). A twin must share a named entity or two real subject words.
    """
    if named_entities(left) & named_entities(right):
        return True
    shared = {
        token for token in subject_tokens(left) & subject_tokens(right)
        if len(token) > 3 and token not in _TWIN_FILLER
    }
    return len(shared) >= 2


def editorial_twin_of(automated: Any, records: Iterable[Any]) -> Any:
    """The editor record ``automated`` duplicates, else None."""
    for record in records:
        if editorial_twin(record, automated):
            return record
    return None


# Follow-up release twins (editor, 15 Dec 2026: "Duplicates again").
#
# The Heywood school lockdown (7 Dec) ran three times: the editor's live story,
# her 11 Dec follow-up, and the pipeline's rewrite of GMP's 9 Dec update
# ("Heywood police investigate reports of suspicious male carrying sword").
# The pipeline copy scores 0.16 against the editor's story and is 54 hours
# later, so editorial_twin() (0.55 within 48 hours) never sees it: police
# releases on one incident use different words each time ("sword", "toy",
# "lightsaber") and the editor's live story names streets the release does not.
#
# What the copies share is the source and the thing itself: the same official
# newsroom, the same town or street, and a word almost no other story uses
# ("lightsaber"). Measured 15 Dec 2026 over all 898 live non-roundup records
# (464 editor x 434 automated pairs within seven days): requiring the same
# source host, a shared place other than "Rochdale", and a shared word of six
# or more letters that appears in at most five live stories and in one of the
# two headlines matches exactly two pairs, both the lightsaber copy. Dropping
# the same-host condition lets in eight to seventeen unrelated pairs
# (pantomimes, "revive", "tandoori"); widening to 14 days or ten stories lets
# in two council pairs (Hurstead roadworks, two "announces" items).
FOLLOW_UP_TWIN_DAYS = 7.0
FOLLOW_UP_TWIN_MAX_STORIES = 5
_FOLLOW_UP_WORD_RE = re.compile(r"[a-z]{6,}")


def _follow_up_words(record: Any) -> set[str]:
    raw = " ".join(
        str(get_value(record, name, "") or "")
        for name in ("title", "excerpt", "summary", "content_html", "body")
    )
    return set(_FOLLOW_UP_WORD_RE.findall(html.unescape(TAG_RE.sub(" ", raw)).lower()))


def _source_host(record: Any) -> str:
    url = str(get_value(record, "source_url", "") or "").strip()
    if not url:
        return ""
    return urlparse(url).netloc.lower().removeprefix("www.")


def story_word_counts(records: Iterable[Any]) -> dict[str, int]:
    """How many records use each word (the rarity measure for follow_up_twin)."""
    counts: dict[str, int] = {}
    for record in records:
        if _is_roundup_like(record):
            continue
        for word in _follow_up_words(record):
            counts[word] = counts.get(word, 0) + 1
    return counts


def follow_up_twin(editor: Any, automated: Any, word_counts: dict[str, int]) -> bool:
    """True when ``automated`` rewrites a later (or earlier) release on the editor's incident."""
    if not is_editor_record(editor) or is_editor_record(automated):
        return False
    if _is_roundup_like(editor) or _is_roundup_like(automated):
        return False
    if _parsed_datetime(editor) is None or _parsed_datetime(automated) is None:
        return False
    if hours_apart(editor, automated) > FOLLOW_UP_TWIN_DAYS * 24:
        return False
    host = _source_host(editor)
    if not host or host != _source_host(automated):
        return False
    places = (incident_locations(editor) & incident_locations(automated)) - {"rochdale"}
    if not places:
        return False
    headline_words = (
        set(_FOLLOW_UP_WORD_RE.findall(str(get_value(editor, "title", "") or "").lower()))
        | set(_FOLLOW_UP_WORD_RE.findall(str(get_value(automated, "title", "") or "").lower()))
    )
    shared = _follow_up_words(editor) & _follow_up_words(automated) & headline_words
    return any(0 < word_counts.get(word, 0) <= FOLLOW_UP_TWIN_MAX_STORIES for word in shared)


def follow_up_twin_of(automated: Any, records: Iterable[Any], word_counts: dict[str, int]) -> Any:
    for record in records:
        if follow_up_twin(record, automated, word_counts):
            return record
    return None


# Syndicated twins (editor, 10 Nov 2026: "a story must never appear twice").
#
# One press release, rewritten from three outlets on three days, ran as three
# live stories: the borough's Christmas Toy Appeal from the council's own page
# (10 Nov), the Rochdale Times (12 Nov, the editor's version) and InYourArea
# (13 Nov), two of them on the front page together. The pairs score 0.54-0.56,
# under both the general bar (0.72) and the editorial-twin bar (0.55 within 48
# hours), and neither bar can move: the same score band holds four different
# council contract awards (0.55-0.65), two different fixtures (0.57) and two
# different winding-up orders (0.53).
#
# What the copies share and those look-alikes do not is the release itself: the
# name of the thing in both headlines and the same hard fact in both texts.
# Measured 14 Nov 2026 over every pair of the 535 live non-event stories
# published within seven days of each other: three pairs score 0.50 or more,
# name the same multi-word entity in both headlines and share a date or a
# figure, and all three are the toy appeal. The nearest pairs that fail are a
# church's Remembrance service against its later notices (0.57, no shared
# fact) and an early Sleep Out report against the editor's later one (0.54, no
# shared fact). Two of the editor's own stories never pass through here.
SYNDICATED_TWIN_THRESHOLD = 0.50
SYNDICATED_TWIN_HOURS = 7 * 24.0
_FACT_MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december"
_FACT_DATE_RE = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_FACT_MONTHS})\b|\b({_FACT_MONTHS})\s+(\d{{1,2}})\b", re.I
)
_FACT_NUMBER_RE = re.compile(
    r"£\s?\d[\d,.]*\s?(?:million|m|k|bn)?|\b\d{1,3}(?:,\d{3})+\b|\b\d+(?:\.\d+)?%|\b\d{3,}\b"
)
_FACT_YEAR_RE = re.compile(r"(?:19|20)\d\d")


def story_facts(record: Any) -> set[str]:
    """Dates ("11 december") and figures ("10000", "£1.1million") a story states."""
    raw = " ".join(
        str(get_value(record, name, "") or "") for name in ("title", "content_html", "body")
    )
    text = html.unescape(TAG_RE.sub(" ", raw))
    facts: set[str] = set()
    for match in _FACT_DATE_RE.finditer(text):
        day, month = (match.group(1), match.group(2)) if match.group(1) else (match.group(4), match.group(3))
        facts.add(f"d:{int(day)} {month.lower()}")
    for match in _FACT_NUMBER_RE.finditer(text):
        value = re.sub(r"[\s,]", "", match.group(0).lower())
        if not _FACT_YEAR_RE.fullmatch(value):
            facts.add("n:" + value)
    return facts


def headline_entities(record: Any) -> set[str]:
    """Multi-word named entities that appear in the headline itself."""
    title = str(get_value(record, "title", "") or "").lower()
    return {entity for entity in named_entities(record) if " " in entity and entity in title}


# Same release, different filing (editor, 17 Nov 2026: the Seven Sisters
# demolition went out twice in the morning newsletter). Her College Bank story
# was filed under business and the pipeline's Place North West rewrite under
# community; categories_compatible() zeroes story_similarity() across those
# families before any evidence is weighed, so both twin rules scored the pair
# 0.0. Even category-blind it scores 0.457 - the headlines share almost no
# wording - yet both name "seven sisters" in the headline and state the same
# three figures (600 homes, 766, GBP 269m).
#
# A category is a filing label, not evidence that two stories differ. Two
# records that name the same multi-word subject in both headlines AND state
# at least two of the same hard figures (amounts, counts - not dates or years)
# within a week are one story. Measured 17 Nov 2026 over all 542 live
# non-event stories: exactly one pair shares a headline entity and even ONE
# figure, and it is this pair. Two of the editor's own stories never pass
# through here: she decides those.
SAME_RELEASE_MIN_FIGURES = 2
SAME_RELEASE_HOURS = 7 * 24.0


def shared_figures(left: Any, right: Any) -> set[str]:
    return {fact for fact in story_facts(left) & story_facts(right) if fact.startswith("n:")}


def same_release_figures(left: Any, right: Any) -> bool:
    if is_editor_record(left) and is_editor_record(right):
        return False
    if _is_roundup_like(left) or _is_roundup_like(right):
        return False
    if _parsed_datetime(left) is None or _parsed_datetime(right) is None:
        return False
    if hours_apart(left, right) > SAME_RELEASE_HOURS:
        return False
    if category_family(left) == "sport" or category_family(right) == "sport":
        # Fixtures repeat scores, ages and attendances across different matches.
        return False
    if not headline_entities(left) & headline_entities(right):
        return False
    return len(shared_figures(left, right)) >= SAME_RELEASE_MIN_FIGURES


def syndicated_twin(left: Any, right: Any) -> bool:
    """True when two records are the same release told twice (see above)."""
    if is_editor_record(left) and is_editor_record(right):
        return False
    if _is_roundup_like(left) or _is_roundup_like(right):
        return False
    if _parsed_datetime(left) is None or _parsed_datetime(right) is None:
        return False
    if same_release_figures(left, right):
        return True
    if hours_apart(left, right) > SYNDICATED_TWIN_HOURS:
        return False
    if category_family(left) == "sport" or category_family(right) == "sport":
        if date_key(left) != date_key(right):
            return False
    if not headline_entities(left) & headline_entities(right):
        return False
    if not story_facts(left) & story_facts(right):
        return False
    return story_similarity(left, right) >= SYNDICATED_TWIN_THRESHOLD


def authority_score(item: Any) -> float:
    title = strip_publisher_suffix(
        get_value(item, "source_title", "") or get_value(item, "title", "")
    ).lower()
    body_length = len(combined_text(item))
    score = min(body_length / 3000, 1.0)

    if any(word in title for word in AUTHORITATIVE_ACTION_WORDS):
        score += 0.7
    if any(word in title for word in FOLLOWUP_WORDS):
        score -= 0.35

    source = str(get_value(item, "source_name", "")).lower()
    if any(marker in source for marker in (
        "council", "police", "gmp", "fire", "nhs", "tfgm",
        "rochdale afc", "rochdale hornets", "environment agency",
    )):
        score += 0.35

    return score


def _date_bucket(item: Any) -> str:
    value = _parsed_datetime(item)
    if not value:
        return "undated"
    family = category_family(item)
    if family == "events":
        return value.date().isoformat()
    if family in HARD_NEWS_FAMILIES:
        iso_year, iso_week, _ = value.isocalendar()
        return f"{iso_year}-W{iso_week:02d}"
    return value.date().isoformat()


def _story_subject_parts(item: Any) -> list[str]:
    subjects = subject_tokens(item)
    strong = sorted(subjects & STRONG_SUBJECT_CONCEPTS)
    if strong:
        # Compound case identifiers should dominate volatile action wording.
        return strong[:3]

    entity = primary_entity(item)
    if entity:
        return [entity]

    ranked = sorted(subjects, key=lambda token: (-len(token), token))
    if ranked:
        return ranked[:4]

    fallback = sorted(title_tokens(item) - ACTION_CONCEPTS)
    return fallback[:4]


def build_story_key(item: Any) -> str:
    """Build a fresh semantic key.

    Legacy ``story_key`` values are intentionally ignored.  Recomputing them on
    every run is what allows an existing feed containing several old duplicate
    keys to heal itself after this module is deployed.
    """
    family = family_key(item)
    area = area_key(item)
    bucket = _date_bucket(item)
    subject_parts = _story_subject_parts(item)
    subject = "|".join(subject_parts) or canonicalise_url(
        get_value(item, "source_url", "")
    )
    if missing_person_report(item):
        # Generic appeal titles used to collide before pairwise comparison.
        subject = canonicalise_url(str(get_value(item, "source_url", ""))).removesuffix(".amp") or combined_text(item)
    raw = f"{STORY_KEY_VERSION}|{family}|{area}|{bucket}|{subject}".lower()
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]
    return f"{family}-{STORY_KEY_VERSION}-{digest}"


def source_pairs(item: Any) -> list[tuple[str, str]]:
    names = get_value(item, "source_names", []) or []
    urls = get_value(item, "source_urls", []) or []
    pairs: list[tuple[str, str]] = []

    primary_name = str(get_value(item, "source_name", "") or "")
    primary_url = str(get_value(item, "source_url", "") or "")
    if primary_url:
        pairs.append((primary_name, primary_url))

    if isinstance(urls, list):
        for index, url in enumerate(urls):
            if not url:
                continue
            name = names[index] if isinstance(names, list) and index < len(names) else ""
            pairs.append((str(name or ""), str(url)))

    seen: set[str] = set()
    unique: list[tuple[str, str]] = []
    for name, url in pairs:
        canonical = canonicalise_url(url)
        if not canonical or canonical in seen:
            continue
        seen.add(canonical)
        unique.append((name, url))
    return unique


def _record_datetime(item: dict[str, Any], *fields: str) -> datetime | None:
    for field in fields:
        raw = item.get(field)
        if not raw:
            continue
        try:
            value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc)
        except (TypeError, ValueError):
            continue
    return None


def _iso_or_empty(value: datetime | None) -> str:
    if value is None:
        return ""
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _choose_preferred_record(
    left: dict[str, Any], right: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    left_authority, right_authority = authority_score(left), authority_score(right)
    left_date = _record_datetime(left, "published_at", "source_published_at")
    right_date = _record_datetime(right, "published_at", "source_published_at")

    # Prefer a genuinely newer update unless it is substantially weaker than
    # the existing article.  This keeps the ongoing story current without
    # replacing a sourced full article with a thin aggregator fallback.
    if left_date and right_date:
        if right_date > left_date and right_authority >= left_authority - 0.35:
            return right, left
        if left_date > right_date and left_authority >= right_authority - 0.35:
            return left, right

    if right_authority > left_authority:
        return right, left
    return left, right


def _article_body_word_count(item: dict[str, Any]) -> int:
    body = re.sub(r"<[^>]+>", " ", str(item.get("content_html") or ""))
    if not body.strip():
        body = str(item.get("excerpt") or item.get("summary") or "")
    return len(re.findall(r"\b[\w’'-]+\b", body))


def merge_article_records(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    # An editorially locked record (hand-edited via articles.json) is always
    # preferred whole: its title, body and category survive any merge.
    if left.get("editorial_lock") and not right.get("editorial_lock"):
        preferred, other = left, right
    elif right.get("editorial_lock") and not left.get("editorial_lock"):
        preferred, other = right, left
    else:
        preferred, other = _choose_preferred_record(left, right)
    merged = dict(preferred)

    # Recency and authority decide the headline and update metadata, but they
    # must not replace a substantial grounded article with a thin update.
    body_source = preferred
    if (
        not preferred.get("editorial_lock")
        and _article_body_word_count(other) > _article_body_word_count(preferred)
    ):
        body_source = other
    for field in ("content_html", "excerpt", "summary"):
        if body_source.get(field):
            merged[field] = body_source[field]

    # Preserve the already-published canonical URL/id where possible, while
    # allowing the headline and body to be refreshed from a newer update.
    for field in ("id", "slug"):
        if left.get(field):
            merged[field] = left[field]

    if merged.get("title"):
        merged["title"] = strip_publisher_suffix(merged["title"])

    pairs = source_pairs(preferred) + source_pairs(other)
    seen: set[str] = set()
    unique_pairs: list[tuple[str, str]] = []
    for name, url in pairs:
        canonical = canonicalise_url(url)
        if not canonical or canonical in seen:
            continue
        seen.add(canonical)
        unique_pairs.append((name, url))

    merged["source_names"] = [name for name, _ in unique_pairs]
    merged["source_urls"] = [url for _, url in unique_pairs]
    merged["source_count"] = len(unique_pairs)

    preferred_url = str(preferred.get("source_url") or "")
    preferred_canonical = canonicalise_url(preferred_url)
    primary_pair = next(
        (
            pair for pair in unique_pairs
            if canonicalise_url(pair[1]) == preferred_canonical
        ),
        unique_pairs[0] if unique_pairs else ("", ""),
    )
    if primary_pair[1]:
        merged["source_name"], merged["source_url"] = primary_pair

    dates = [
        value for value in (
            _record_datetime(left, "first_published_at", "published_at"),
            _record_datetime(right, "first_published_at", "published_at"),
        )
        if value is not None
    ]
    latest_dates = [
        value for value in (
            _record_datetime(left, "published_at"),
            _record_datetime(right, "published_at"),
        )
        if value is not None
    ]
    update_dates = [
        value for value in (
            _record_datetime(left, "last_updated_at", "published_at"),
            _record_datetime(right, "last_updated_at", "published_at"),
        )
        if value is not None
    ]

    if dates:
        merged["first_published_at"] = _iso_or_empty(min(dates))
    # published_at is the permanent original publication timestamp.
    # Updates belong in last_updated_at and must never make an old story new.
    if dates:
        merged["published_at"] = _iso_or_empty(min(dates))
    if update_dates:
        merged["last_updated_at"] = _iso_or_empty(max(update_dates))

    is_ongoing = len(unique_pairs) > 1 or bool(
        left.get("is_ongoing") or right.get("is_ongoing")
    )
    merged["is_ongoing"] = is_ongoing
    merged["ongoing_label"] = "ONGOING" if is_ongoing else ""
    merged["update_count"] = max(
        len(unique_pairs),
        int(left.get("update_count") or 1),
        int(right.get("update_count") or 1),
    )

    # Category follows the preferred editorial record. A stale police_matter
    # flag or one incorrectly categorised duplicate must not turn a community,
    # health, sport or transport story into crime.
    preferred_category = str(preferred.get("category") or "news").lower()
    merged["category"] = preferred_category
    merged["types"] = [preferred_category]
    merged["police_matter"] = preferred_category == "crime"
    if preferred_category == "crime":
        merged["requires_approval"] = False

    # Recompute after category and preferred content have been settled.
    merged["story_key"] = build_story_key(merged)
    return merged


# Briefings and wrap-ups summarise many stories, so their text resembles each
# of them. Measured 4 Nov 2026: in one retention pass the Morning Briefings
# absorbed each other and the 4 Nov briefing absorbed "Israeli man threatened
# with death at Rochdale gym"; the briefing was then restored from its manual
# copy and the story it had swallowed vanished from the feed.
ROUNDUP_SLUG_RE = re.compile(r"^(?:morning-briefing|evening-wrap(?:-up)?|evening-briefing)-")


def _is_roundup(record: dict[str, Any]) -> bool:
    # daily_briefing.py ids every briefing "briefing-<slug>".
    return bool(ROUNDUP_SLUG_RE.match(str(record.get("slug") or ""))
                or str(record.get("id") or "").startswith("briefing-"))


def _is_event_record(record: dict[str, Any]) -> bool:
    # A ticketed listing (source_kind "event"), not any events-category news:
    # two outlets reporting the same new class are still one story.
    return str(record.get("source_kind") or "").strip().lower() == "event"


def _is_editor_record(record: dict[str, Any]) -> bool:
    return bool(record.get("manual_article") or record.get("editorial_lock"))


def _same_record(left: dict[str, Any], right: dict[str, Any]) -> bool:
    for field in ("id", "slug"):
        if left.get(field) and left.get(field) == right.get(field):
            return True
    return False


def _records_match(left: dict[str, Any], right: dict[str, Any]) -> bool:
    left_key, right_key = keyed_record_identity(left), keyed_record_identity(right)
    if left_key and right_key:
        return left_key == right_key
    # A roundup is only ever the same record as itself.
    if _is_roundup(left) or _is_roundup(right):
        return _same_record(left, right)
    # A ticketed event listing is only the same event as another listing with
    # the same event page. Same-venue listings share boilerplate, and without this the
    # push-race merge (merge_feeds.py -> dedupe_article_records) folded Brass
    # and Buble into Christmas at the Movies and Pure 80s into Oktoberfest
    # on 16 Nov 2026. frontpage_pipeline._mergeable already had this rule.
    if _is_event_record(left) or _is_event_record(right):
        if _same_record(left, right):
            return True
        if not (_is_event_record(left) and _is_event_record(right)):
            return False
        left_url = canonicalise_url(str(left.get("source_url") or ""))
        return bool(left_url) and left_url == canonicalise_url(str(right.get("source_url") or ""))
    # Two of the editor's own articles are separate stories by her decision
    # (measured: an appeal for a woman merged with a murder arrest and the
    # town-centre stabbing). A pipeline duplicate of her story may still fold
    # into hers - that is how her version wins.
    if _is_editor_record(left) and _is_editor_record(right):
        return _same_record(left, right)
    person_match = missing_person_match(left, right)
    if person_match is not None:
        return person_match
    return left["story_key"] == right["story_key"] or same_story(left, right)


def dedupe_article_records(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse records using complete-linkage clustering.

    A record only joins a cluster when it matches EVERY existing member of
    that cluster.  Transitive (union-find) clustering was removed because it
    let a single contaminated bridge record — one whose text mixes two
    unrelated stories, e.g. a farm fire headline over a deportation body —
    chain two otherwise-unrelated story groups into one merged article on
    every run.  Complete linkage contains such a record instead of letting it
    bridge, and it also stops rolling stories drifting into unrelated topics
    via weak chained matches. The two full-archive passes still compare O(n²)
    pairs. Extract text, locations and incident facts once per record in
    each pass, keeping the same matching rules and cluster order.
    """
    records = [dict(item) for item in items]
    for record in records:
        record["story_key"] = build_story_key(record)

    global _RECORD_MEMO
    clusters: list[list[dict[str, Any]]] = []
    outer_memo = _RECORD_MEMO
    _RECORD_MEMO = {id(record): (record, {}) for record in records}
    try:
        for record in records:
            best_cluster: list[dict[str, Any]] | None = None
            best_size = 0
            for cluster in clusters:
                if len(cluster) > best_size and all(
                    _records_match(record, member) for member in cluster
                ):
                    best_cluster = cluster
                    best_size = len(cluster)
            if best_cluster is None:
                clusters.append([record])
            else:
                best_cluster.append(record)
    finally:
        _RECORD_MEMO = outer_memo

    output: list[dict[str, Any]] = []
    for cluster in clusters:
        merged = cluster[0]
        for record in cluster[1:]:
            merged = merge_article_records(merged, record)
        merged["story_key"] = build_story_key(merged)
        output.append(merged)

    return output
