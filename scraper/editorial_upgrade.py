from __future__ import annotations

import html
import json
import threading
import os
import re
import time
from collections import Counter
from excerpt_clip import clip
from typing import Any

from house_style import HOUSE_STYLE_SYSTEM, STYLE_VERSION, style_issues
from reader_usefulness import reader_questions_for
from newsroom_source_policy import is_non_article_service_page
from reader_copy import strip_filler_openers, uk_dates, uk_dates_outside_quotes
from source_fidelity import fidelity_issues, omission_issues



# High-confidence editorial overrides. These run before keyword scoring so a
# stray word such as "police", "transport" or "workforce" cannot misfile the
# whole story.
CATEGORY_OVERRIDES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("community", re.compile(r"\b(?:rochdale|kirkholt)\s+tiktok\s+pool\b|\btiktok\s+pool\b", re.I)),
    ("community", re.compile(r"\brochdale boroughwide housing\b|\bRBH\b.{0,80}\bcommunity\b", re.I)),
    ("community", re.compile(r"\bimpact gym\b.{0,160}\b(?:access|transport|initiative)\b", re.I | re.S)),
    ("community", re.compile(r"\bbespoke clinical services\b.{0,160}\bworkforce strategy\b", re.I | re.S)),
)

CATEGORY_ORDER = (
    ("crime", re.compile(
        # Tokens must carry criminal CONTEXT. Bare "charge" classified a
        # children's Bookstart event as crime because its body said
        # "free of charge"; bare "court" matches street names and tennis
        # courts. Weak words are now bound to legal phrasing.
        r"\b(?:rape|rapist|sexual assault|sexual offence|sexual abuse|grooming|groomers?|"
        r"murder|manslaughter|burglary|robbery|theft|fraud|stabbing|"
        r"shooting|arrested?|convicted|sentenced?|jailed|"
        r"bail hostel|on bail|granted bail|released on bail|probation|"
        r"sex offenders?|offenders?|gang (?:leader|member)s?|"
        r"charged with|charges? (?:of|against)|faces? charges?|on charges?|"
        r"(?:weapons?|assault|drugs?|criminal|fraud) charges?|"
        r"pleads? (?:not )?guilty|"
        r"(?:crown|magistrates|county) court|court (?:hearing|case|appearance|proceedings)|"
        r"appeared? (?:at|in|before) (?:the )?court|"
        r"police|wanted person|appeal for witnesses|"
        # A police appeal for a wanted man was filed as health on one
        # "wellbeing" because crime scored only "police" (4 Nov 2026).
        r"wanted in connection with|non-molestation orders?|restraining orders?|"
        r"(?:police )?investigation (?:launched|underway|ongoing)|police investigation|"
        r"attacks? (?:on|against) (?:a |an )?\w+|child attacks?|"
        r"criminal behaviour order|drugs raid|cannabis farm|deportation|parole|"
        # Threats and hate offences. Measured 4 Nov 2026: "Israeli man
        # threatened with death at Rochdale gym after racist abuse" scored
        # zero for crime and was filed as health on "gym" and "leisure
        # centre". Phrases only - bare "abuse" or "threat" would catch
        # child-safeguarding and weather copy.
        r"death threats?|threats? to kill|threatened to kill|"
        r"threatened with (?:death|violence|a knife|a weapon)|"
        r"racist abuse|racially (?:aggravated|motivated|abused)|hate crimes?|hate incidents?|"
        r"threatening behaviour|public order offences?)\b",
        re.I,
    )),
    ("traffic", re.compile(
        r"\b(?:traffic|roadworks?|road works?|road closure|road closed|lane closure|"
        r"lane closed|collision|crash|motorway incident|congestion|diversion|"
        r"temporary traffic lights|potholes?|speeding|M62|A627(?:\(M\))?|"
        r"junction\s+(?:19|20|21)|carriageway)\b",
        re.I,
    )),
    ("transport", re.compile(
        r"\b(?:bus(?:es)?|train|railway|tram|metrolink|Bee Network|station|"
        r"timetable|public transport|Northern Rail|service disruption)\b",
        re.I,
    )),
    ("politics", re.compile(
        r"\b(?:councillor|council budget|council tax|election|cabinet|mayor|"
        r"parliament|MP\b|motion|manifesto|government policy|legislation)\b",
        re.I,
    )),
    ("education", re.compile(
        r"\b(?:school|academy|college|university|Ofsted|teacher|pupil|student|"
        r"GCSE|education|headteacher|"
        # The exam, not "a level of quality" or "a Level 1 force" (GMP's
        # performance tier scored education, 15 Dec 2026): capital A, and
        # never followed by a number.
        r"(?-i:A)[- ](?:L|l)evels?(?!\s*\d))\b",
        re.I,
    )),
    ("health", re.compile(
        r"\b(?:NHS|hospital|doctor|GP\b|clinic|health service|mental health|"
        r"patient|care service|pharmacy|vaccination|fitness|gym|exercise (?:class(?:es)?|session(?:s)?)|workout|body combat|zumba|cardiovascular|wellbeing)\b",
        re.I,
    )),
    ("community", re.compile(
        r"\b(?:community pantry|pantry|food bank|foodbank|charity|fundraiser|"
        r"fundraising|volunteer|donation|support group|community group|"
        r"family support|local families|neighbourhood project|hidden hero|"
        r"protests?|protesters?|demonstration|petition|campaigners?|"
        r"safe haven|drop[- ]in|warm space|community centres?|support services?|"
        # A leisure centre is a council facility: pool closures and opening
        # hours are community news, not health (4 Nov 2026).
        r"leisure centres?|homeless(?:ness)?|rough sleep(?:ers?|ing)|sleep out|"
        # A guided walk "starting at Rochdale Train Station" was filed as
        # transport: the meeting point scored, the walk itself did not. Filed
        # as community (editor's call, 4 Nov 2026). The rule that deleted
        # events stories from outside the box office, which first forced
        # this, was removed on 6 Nov 2026.
        r"guided walks?|audio walks?|heritage walks?|walking tours?|storytelling)\b",
        re.I,
    )),
    ("business", re.compile(
        # Bare "opening", "closure" and "development" were the three most
        # poisonous single words on the site. "opening" filed a Safe Haven
        # welfare launch as business; "development" filed a football club's
        # "player development" training story as business (live example:
        # Milnrow FC's new training schedule) and, because that lone token
        # gave the wrong label textual support, the low-evidence guard then
        # kept the misfile forever. All three now require commercial or
        # property context. Multiword phrases sit BEFORE their component
        # single words so the alternation matches the phrase first.
        r"\b(?:(?:shop|store|restaurant|business|pub|cafe|café|branch) "
        r"(?:opening|closure|opens|closes)|"
        r"(?:housing|retail|commercial|property|town centre|mixed[- ]use) development|"
        r"business(?:es)?|company|shop|restaurant|pub|takeaway|investment|"
        r"regeneration|commercial|retail|apartments?)\b",
        re.I,
    )),
    ("environment", re.compile(
        # Every stem carries its own inflections. The previous pattern closed
        # the whole alternation with a single \b, so "green spaces",
        # "nature reserves" and "flood warnings" all failed to match while
        # their singular forms matched: the trailing \b cannot sit between
        # "space" and "s". Because a lone term scores 1 and the classifier
        # needs 2 to override an incumbent label, a silently missed plural
        # was often the difference between environment and news.
        r"\b(?:"
        # --- flooding and weather ---
        r"flood(?:s|ing|water)?|flood (?:warning|alert)s?|weather warnings?|"
        r"heatwave|met office|weather forecasts?|sunny|sunshine|rainfall|showers|"
        # --- pollution and contamination ---
        r"pollut(?:ion|ants?|ing)|air quality|emissions?|carbon emissions|"
        r"sewage(?: discharge| spill)?|asbestos|contaminat(?:ed|ion)|"
        r"derelict|brownfield|factory sites?|"
        r"abandoned (?:site|factory|mill|works|land|building)s?|"
        # --- waste ---
        r"recycl(?:ing|ed|e)|litter(?: pick)?s?|fly.?tipping|"
        r"(?:waste|bin|refuse) collections?|household waste|landfill|"
        # --- green space and habitat ---
        r"green spaces?|nature reserves?|country parks?|local nature reserves?|"
        r"woodlands?|hedgerows?|wildflowers?|wildflower meadows?|allotments?|"
        r"tree (?:planting|felling)|trees? (?:planted|felled)|"
        r"biodiversity|conservation areas?|ecolog(?:y|ical)|habitats?|"
        r"green belt|greenbelt|"
        # --- water and moorland, named where a bare word would misfire ---
        r"reservoirs?|canals?|riverbanks?|riversides?|"
        r"river (?:roch|irk|beal|spodden)|"
        r"moorlands?|moor fires?|peat(?:land)?s?|"
        r"hollingworth lake|healey dell|watergrove|"
        # --- climate and energy ---
        r"climate|net zero|solar panels?|wind (?:farms?|turbines?)|"
        # --- planning: folded into environment, editorial decision 3 Sep 2026.
        # Planning previously had queries but no category, so its stories
        # misfiled into business via "housing development"/"apartments". The
        # phrases here are process language -- a planning story uses several of
        # them, and multiword phrases score double, so it outscores business's
        # single "housing development" hit. Bare "planning" is deliberately
        # absent: "planning a fundraiser" is not a planning story.
        r"planning (?:application|permission|committee|appeal|consent|"
        r"inspectorate|enforcement|breach|officer|portal)s?|"
        r"outline planning|planning (?:approved|refused|rejected|granted)|"
        r"(?:approved|refused|rejected|granted) planning|"
        r"change of use|listed building consents?|"
        r"demoli(?:tion|shed|sh)|HMOs?|houses? in multiple occupation|"
        r"section 106|"
        # --- general ---
        r"environmental|wildlife|in bloom"
        r")\b",
        re.I,
    )),
    ("sport", re.compile(
        # Club-administration language now scores as sport. A Milnrow FC
        # training-schedule announcement previously scored a single point
        # ("football"): "coaches" missed \bcoach\b, and "training schedule",
        # "training sessions" and "player development" scored nothing —
        # while "player development" handed business a point instead.
        # Phrases precede their component single words deliberately.
        r"\b(?:Rochdale AFC|Rochdale Hornets|football club|rugby club|cricket club|"
        r"training (?:session|schedule)s?|player development|pre[- ]season|"
        r"friendly (?:match|fixture)|matchday|kick[- ]off|squad|"
        r"football|rugby|cricket|boxing|"
        r"athletics|parkrun|netball|MMA|Muay Thai|fixture|match|league|cup tie|"
        r"goalkeeper|striker|coach(?:es|ing)?|tournament|sports? clubs?|tennis|badminton|pickleball|squash|basketball|paddle sport)\b",
        re.I,
    )),
    ("events", re.compile(
        r"\b(?:festival|concert|gig|exhibition|parade|fair|"
        # "performance" alone is also a league-table, inspection and match
        # word: "GMP retains top performance ranking" and "criticises Bees'
        # performance" were both filed as What's On (15 Dec 2026). Only the
        # plural or an arts-qualified singular is an event.
        r"performances|(?:live|stage|dance|musical|theatre|choir|choral|band|"
        r"orchestral|festive|christmas|comedy|drama|debut) performance|"
        r"ticketed event|what'?s on|open day|coffee morning|reform club event|"
        # 6 Nov 2026: events stories are no longer deleted for coming from
        # outside the box office, so What's On news can be filed here. These
        # were the words that left a panto, a bonfire and a comedy show
        # under community.
        r"pantos?|pantomimes?|comedy (?:show|night|club)s?|stand[- ]up|comedians?|"
        r"bonfire (?:night|display|event)s?|firework(?:s)? displays?|"
        r"ale trails?|beer festival|live music|tribute act|"
        r"christmas (?:market|lights switch[- ]on|fair)s?|lights switch[- ]on|"
        r"tickets (?:are )?(?:on sale|available)|box office|headline (?:act|event))\b",
        re.I,
    )),
)

DEFAULT_CATEGORY_MINIMUMS = {
    "crime": 4,
    "traffic": 4,
    "transport": 3,
    "politics": 2,
    "education": 2,
    "sport": 3,
    "events": 3,
    "business": 2,
    "community": 3,
    "health": 2,
    "environment": 2,
    "news": 2,
}

CRIME_INCIDENT_RE = re.compile(
    r"\b(?:investigation|investigating|arrest(?:ed|s)?|charged with|charges? (?:of|against|brought)|faces? charges|assault(?:ed)?|"
    r"attack(?:s|ed)?|offences?|offenders?|in court|court hearing|sentenc(?:ed|ing)|"
    r"groomers?|grooming|bail hostel|on bail|granted bail|released on bail|probation|"
    r"gang (?:leader|member)s?|convicted|jailed|deport(?:ed|ation)|"
    r"appeal for (?:information|witnesses)|witness appeal|robbery|burglar(?:y|ies)|"
    r"theft|stolen|stabbing|murder|manslaughter|rape|wanted (?:man|woman)|"
    r"missing (?:person|man|woman|teenager|child))\b",
    re.I,
)

GENERIC_COPY_RE = re.compile(
    r"\b(?:the update was published by|has been categorised as|"
    r"further confirmed information will be added|the source item is titled|"
    r"this automated brief|readers can use the source link|"
    r"the article remains open to correction)\b",
    re.I,
)

STOPWORDS = {
    "about", "after", "again", "against", "also", "among", "because", "before",
    "being", "between", "could", "from", "have", "into", "latest", "local",
    "more", "news", "over", "said", "says", "that", "their", "there", "these",
    "they", "this", "through", "today", "under", "update", "updates", "what",
    "when", "where", "which", "with", "would", "will", "rochdale", "greater",
    "manchester", "source", "report", "reports", "reported",
}

# ---------------------------------------------------------------------------
# Editorial gate: the systemic defence against non-news content.
#
# The open-web discovery channels (Google News queries, aggregators) are
# default-accept funnels, and pattern denylists are structurally reactive:
# every new SEO template needs a new regex after it has already reached the
# live site (a used-car listing, a Tes "no jobs found" search page, a
# service-directory page and an Idaho business roundup all proved this in a
# single week). The model already reads the full source records for every
# candidate, so it is asked two schema-enforced questions and the answers
# carry a deterministic veto:
#
#   content_class            — what IS this material? Anything other than
#                              news_report is a terminal rejection.
#   is_about_rochdale_borough — namesake geography (Middleton in Idaho,
#                              Wisconsin or Leeds; Healey, Wardle, Norden
#                              elsewhere). False is a terminal rejection.
#
# Terminal means terminal: the rejection short-circuits the repair loop, so
# the model is never pressured into relabelling material as news_report just
# to satisfy "correct every issue". Regex drop-patterns remain as cheap
# pre-filters that save API calls; they are no longer the defence.
# ---------------------------------------------------------------------------
NEWS_CONTENT_CLASS = "news_report"
GATE_REJECTION_PREFIX = "REJECTED_"
EDITORIAL_GATE_INSTRUCTIONS = {
    "content_class": (
        "Classify what the source material fundamentally IS, before any "
        "question of writing quality. news_report: a factual account of a "
        "development, incident, decision or event. advert_or_listing: an "
        "item offered for sale or rent (vehicles, property, goods), with or "
        "without a price. job_or_recruitment: a vacancy, recruitment page or "
        "application invitation. search_results_or_index_page: a search-"
        "results, category, tag or index page, INCLUDING 'no results found' "
        "templates. directory_or_services_page: a page whose purpose is to "
        "advertise that a business or service is available in an area. "
        "press_release_marketing: promotional copy with no reportable "
        "development. other_non_news: anything else that is not journalism. "
        "Classify honestly and never change this classification to satisfy "
        "a repair request; if the material is not a news report, that is "
        "the correct and final answer."
    ),
    "is_about_rochdale_borough": (
        "Default to FALSE. Answer true only when the SUPPLIED RECORDS "
        "themselves explicitly place the events in the Metropolitan Borough "
        "of Rochdale in Greater Manchester, England (Rochdale, Heywood, "
        "Middleton, Littleborough, Milnrow, Newhey, Wardle and their "
        "neighbourhoods, plus adjacent Whitworth). A borough town name "
        "ALONE is never sufficient: Middleton also exists in Nova Scotia, "
        "Idaho, Wisconsin, Leeds and elsewhere, and Healey, Norden, "
        "Bamford, Castleton, Wardle and Hopwood all have namesakes. "
        "Signals that the material is about somewhere else and the answer "
        "is false include: numbered highways (Highway 101, Interstate "
        "anything), counties (Montgomery County), US states, Canadian "
        "provinces, non-UK currencies or institutions, and venues that "
        "belong to neighbouring boroughs — The Rock shopping centre is in "
        "Bury, not the Rochdale borough. Never infer a Rochdale connection "
        "the records do not state, and never let the searched location or "
        "the publication's own identity substitute for evidence in the "
        "records."
    ),
}


# Set per worker thread while a must-cover story (the MEN MyRochdale
# newsletter, 3 Nov 2026) is being written: the editor has ruled those stories
# in, so the model's "not about the borough" answer must not spike them. Every
# other check - news-not-advert, grounding, verbatim copying, length - stands.
LOCALITY_VETO_WAIVER = threading.local()


def gate_rejection(draft: dict[str, Any]) -> list[str]:
    """Deterministic veto on the model's own classification answers.

    Only fires when the fields are present: the final re-check in
    rewrite_candidate validates a stripped-down draft without gate fields,
    and an absent field must never read as a rejection.
    """
    content_class = str(draft.get("content_class") or "")
    if content_class and content_class != NEWS_CONTENT_CLASS:
        return [
            f"{GATE_REJECTION_PREFIX}NON_NEWS: the model classified this "
            f"material as {content_class}, so it is never published."
        ]
    if draft.get("is_about_rochdale_borough") is False and not getattr(LOCALITY_VETO_WAIVER, "active", False):
        return [
            f"{GATE_REJECTION_PREFIX}NON_LOCAL: the model determined the "
            "material is not about the Rochdale borough."
        ]
    return []


# Month names as sources print them (capitalised), so "residents may 2..."
# is never read as a date.
_MONTHS = (
    "January|February|March|April|May|June|July|August|September|October|"
    "November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec"
)
_YEARLESS_DATE_RE = re.compile(
    rf"\b(?:\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{_MONTHS})\b(?!\.?,?\s*20\d{{2}})"
    rf"|(?:{_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?\b(?!,?\s*20\d{{2}}))"
)


def _source_has_yearless_date(text: str) -> bool:
    """True when the source names a day-and-month date without a year."""
    return bool(_YEARLESS_DATE_RE.search(text or ""))


def _borough_evidence_overrules_non_local(rejection: list[str], source_text: str) -> bool:
    """Let the deterministic locality rules overrule the model's NON_LOCAL veto.

    In the week to 19 Oct 2026 the model's own "not about the borough" answer
    was the largest single cause of lost stories (181 rejections), and it
    binned genuine borough reporting: a Heywood AODS visit, a Springhill
    Hospice clinic in Rochdale, Rochdale AFC match reports from away grounds.
    The veto now stands only when the source itself fails the same locality
    test every candidate already passed at collection, or names somewhere else
    (Massachusetts, Queensland, Leicester...). Bury, Oldham and other
    neighbouring stories with no borough place keep their rejection.
    """
    if not any("NON_LOCAL" in str(item) for item in rejection):
        return False
    try:
        from locality_rules import locality_evidence, rival_geography_evidence
    except ImportError:
        return False
    text = plain_text(source_text)
    if not text:
        return False
    # Any mention of rival geography keeps the model's verdict, not only a
    # mention as a place ("Queensland Police News: ... Rochdale South").
    if rival_geography_evidence(text, text):
        return False
    return bool(locality_evidence(text).get("local"))


def plain_text(value: Any) -> str:
    text = html.unescape(str(value or ""))
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------------------
# Editorial furniture: sentences the house style permits Rochdale Daily to
# add to a story. The model was appending the Crimestoppers service sentence
# (and the sympathy line) to EVERYTHING — TikTok clips, workforce strategies,
# a mosque-conversion story — and the single word "police" inside that
# self-injected sentence then outscored every genuine category signal,
# filing all of them as crime. Furniture is therefore (a) invisible to
# category scoring and (b) deterministically stripped from stories where the
# house style forbids it, instead of trusting the model to obey.
# ---------------------------------------------------------------------------
SERVICE_SENTENCE_RE = re.compile(
    r"anyone with information[^.!?]{0,160}crimestoppers[^.!?]*[.!?]?",
    re.IGNORECASE,
)
# The paper's own sympathy line. Not when it opens a quotation: those are
# someone else's words (editor, 7 Nov 2026: never in Rochdale Daily's voice).
SYMPATHY_SENTENCE_RE = re.compile(
    r"(?<![\"“‘'])\bour thoughts (?:are|remain) with[^.!?]*[.!?]?",
    re.IGNORECASE,
)
DEATH_MARKER_RE = re.compile(
    r"\b(?:died|dies|death|dead|killed|fatal(?:ly)?|inquest|funeral|"
    r"passed away|loss of life)\b",
    re.IGNORECASE,
)


def strip_category_furniture(text: str) -> str:
    """Remove editorial furniture before any category decision."""
    text = SERVICE_SENTENCE_RE.sub(" ", text)
    text = SYMPATHY_SENTENCE_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def strip_service_furniture(paragraphs: list[str], category: str) -> list[str]:
    """Deterministically remove misplaced furniture from finished copy.

    The Crimestoppers service sentence is only permitted in crime reports.
    The paper's own sympathy line is never permitted, death reports included
    (editor, 7 Nov 2026); a quoted person's words are kept. Paragraphs left
    empty by the removal are dropped.
    """
    from reader_copy import quote_open
    cleaned: list[str] = []
    before = ""  # everything already kept, so a quotation spanning paragraphs is known

    def outside_quotes(pattern: "re.Pattern[str]", text: str) -> str:
        """Remove pattern matches that are the paper's own words; a match
        inside a quotation opened earlier (in this paragraph or an earlier
        one) is someone else's speech and stays whole."""
        out, last = [], 0
        for match in pattern.finditer(text):
            if quote_open(before + " " + text[:match.start()]):
                continue
            out.append(text[last:match.start()])
            out.append(" ")
            last = match.end()
        out.append(text[last:])
        return "".join(out)

    for paragraph in paragraphs:
        if str(category).lower() != "crime":
            paragraph = outside_quotes(SERVICE_SENTENCE_RE, paragraph)
        paragraph = outside_quotes(SYMPATHY_SENTENCE_RE, paragraph)
        paragraph = re.sub(r"\s+", " ", paragraph).strip()
        if paragraph:
            cleaned.append(paragraph)
            before += " " + paragraph
    return cleaned


def _longest_alternative_first(pattern: "re.Pattern[str]") -> "re.Pattern[str]":
    """Reorder an alternation so longer alternatives are tried first.

    Python alternation is leftmost-FIRST, not leftmost-longest. When a bare
    word precedes a phrase starting with that word, the phrase is
    unreachable: in the environment pattern `flood(?:s|ing|water)?` sat before
    `flood (?:warning|alert)s?`, so "Flood warning issued for the borough"
    only ever matched "Flood". Multiword terms score two points and single
    words one, and a category needs two points to be assigned at all, so that
    headline scored 1 and fell back to "news".

    The same shadowing hid "police investigation" behind "police" and
    "wildflower meadows" behind "wildflowers". Normalising the order here
    fixes those and any term added in the wrong order later, rather than
    relying on whoever edits these lists to remember the rule.
    """
    body = re.match(r"\\b\(\?:(.*)\)\\b$", pattern.pattern, re.S)
    if not body:
        return pattern
    depth = 0
    current = ""
    parts: list[str] = []
    for char in body.group(1):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if char == "|" and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += char
    parts.append(current)
    if len(parts) < 2:
        return pattern
    # Multiword phrases first, then longest to shortest. sorted() is stable,
    # so terms of equal weight keep the order they were authored in.
    ordered = sorted(parts, key=lambda term: (" " not in term, -len(term)))
    if ordered == parts:
        return pattern
    return re.compile(r"\b(?:" + "|".join(ordered) + r")\b", pattern.flags)


CATEGORY_ORDER = tuple(
    (category, _longest_alternative_first(pattern))
    for category, pattern in CATEGORY_ORDER
)


AMBIGUOUS_CRIME_TERMS = frozenset({"police"})


def deterministic_category(value: Any, fallback: str = "news") -> str:
    # Editorial furniture (the Crimestoppers service sentence, the sympathy
    # line) is Rochdale Daily's own added text, not story evidence. It must
    # score nothing: the word "police" inside the service sentence filed a
    # TikTok pool video, a housing association's community update and a
    # mosque-conversion story all as crime.
    text = strip_category_furniture(plain_text(value))
    for override_category, override_pattern in CATEGORY_OVERRIDES:
        if override_pattern.search(text):
            return override_category
    if re.search(r"\b(?:kirkholt pantry|community pantry|food bank|foodbank|pantry)\b", text, re.I):
        return "community"
    # Score every category by DISTINCT matched terms and pick the strongest,
    # using the priority order only to break ties. First-match-wins misfiled
    # a live football report as traffic because one paragraph advised fans
    # about matchday congestion: 2 traffic tokens outranked 4 sport tokens
    # purely because traffic sits earlier in the list.
    best_category = ""
    best_score = 0
    scores: dict[str, int] = {}
    matched: dict[str, set[str]] = {}
    for category, pattern in CATEGORY_ORDER:
        # Multiword phrases ("safe haven", "food bank", "factory site") are
        # far less ambiguous than single words, so they count double.
        terms = {match.group(0).lower() for match in pattern.finditer(text)}
        score = sum(2 if " " in term else 1 for term in terms)
        scores[category] = score
        matched[category] = terms
        if score > best_score:
            best_category = category
            best_score = score
    # Crime carries the heaviest visual and legal weight on the site, so a
    # tie must never default to it: crime wins only when it OUTSCORES every
    # other category. On a tie, the strongest non-crime category takes it.
    if best_category == "crime" and any(
        score == best_score for cat, score in scores.items() if cat != "crime"
    ):
        best_category = next(
            cat for cat, _ in CATEGORY_ORDER
            if cat != "crime" and scores[cat] == best_score
        )
    # "police" alone, with no incident marker, is a police-as-institution
    # story, not a crime report: "GMP retains top performance ranking"
    # scored crime 1 on "police" and would have led the front page, where
    # crime is always #1 (editor, 15 Dec 2026). Only that ambiguous word is
    # discounted; an unambiguous single term (fraud, shooting) still counts.
    if (
        best_category == "crime"
        and matched.get("crime", set()) <= AMBIGUOUS_CRIME_TERMS
        and str(fallback or "").lower() != "crime"
        and not CRIME_INCIDENT_RE.search(text)
    ):
        best_category = ""
        best_score = 0
    # A story already filed as crime that describes a genuine incident or
    # police process must stay crime, whatever else its text mentions. A
    # child-attacks investigation was reclassified as community because
    # "local families" outweighed the single crime keyword "police".
    # Incidental police mentions (a welfare scheme the police support)
    # carry no incident marker, so those can still be re-filed.
    if str(fallback or "").lower() == "crime" and CRIME_INCIDENT_RE.search(text):
        return "crime"
    clean = str(fallback or "news").lower()
    known = {item[0] for item in CATEGORY_ORDER}
    if clean == "crime" and scores.get("crime", 0) == 0 and not CRIME_INCIDENT_RE.search(text):
        # The inverse of the incident-keep rule above: a crime label with
        # ZERO crime evidence and no incident marker is a mislabel, and
        # incumbency must not preserve it. Live example: the model's
        # furniture sentence injected "police" into community stories,
        # they were filed as crime, and once the furniture was stripped
        # they retained the crime label with nothing supporting it. Crime
        # carries the heaviest visual and legal weight on the site, so it
        # is the one category that must never survive on zero evidence.
        return best_category if best_score >= 2 else "news"
    # A single ambiguous word ("opening", "school", "police") must never
    # override a category the pipeline already assigned. One incidental
    # keyword filed an asbestos-factory story under education ("school
    # holidays") and a Safe Haven welfare launch under business ("opening").
    # Overriding an existing category requires at least two points of
    # evidence; a lone keyword only decides genuinely uncategorised text.
    if (
        best_score < 2
        and clean in known
        and best_category != clean
        and scores.get(clean, 0) > 0
    ):
        # Keep the assigned category only while it retains SOME textual
        # support. A pickleball participation story stayed "crime" because
        # nothing scored 2+, even though crime scored zero: a category with
        # no evidence at all must never beat a challenger that has some.
        return clean
    if best_score < 2 and clean not in known:
        # A lone keyword must never categorise an otherwise uncategorised
        # story. One incidental "traffic" filed a gym's community
        # transport-access initiative as a traffic story. "news" is the
        # honest label for text with under two points of evidence.
        return "news"
    if best_category:
        return best_category
    return clean if clean in known | {"news"} else "news"


def article_word_count(article: dict[str, Any]) -> int:
    body = plain_text(article.get("content_html") or article.get("excerpt") or article.get("summary"))
    return len(re.findall(r"\b[\w’'-]+\b", body))


def extract_json_object(content: str) -> str:
    """Pull the JSON object out of a model response.

    OpenAI's strict json_schema mode returns bare JSON, but weaker providers in
    json_object or free-form mode (Cloudflare Workers AI / Llama especially)
    sometimes wrap it in a ```json fence or a line of preamble. Strip the fence
    and take the outermost {...}. If nothing object-like is found, return the
    original so the caller's json.loads fails and the attempt retries, exactly
    as before.
    """
    text = str(content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start:end + 1]
    return text


def _int_env(name: str, default: int) -> int:
    """Positive integer from the environment, or the default."""
    try:
        value = int(str(os.getenv(name, "")).strip())
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _looks_like_json(text: str) -> bool:
    candidate = extract_json_object(text)
    return candidate.startswith("{") and candidate.endswith("}")


def rate_limit_delay(exc: Exception) -> float | None:
    """Seconds the provider asks us to wait, or None if this is not a rate limit.

    Free tiers meter tokens per minute and say exactly how long to wait
    ("Please try again in 8.4375s"). Honouring that is the difference between
    pacing the paper and losing the story.
    """
    status = getattr(exc, "status_code", None) or getattr(
        getattr(exc, "response", None), "status_code", None
    )
    text = str(exc)
    lowered = text.lower()
    if status != 429 and "rate_limit" not in lowered and "rate limit" not in lowered:
        return None
    match = re.search(r"try again in\s*([0-9]*\.?[0-9]+)\s*(ms|s)\b", text, re.I)
    if match:
        value = float(match.group(1))
        seconds = value / 1000.0 if match.group(2).lower() == "ms" else value
        return max(seconds, 0.1)
    return 5.0



def describe_api_error(exc):
    """Name an API failure precisely enough to act on.

    OpenAI raises RateLimitError for BOTH "out of credit" (code
    insufficient_quota) and genuine throttling (rate_limit_exceeded), so the
    class name alone cannot tell billing from pacing. Append the HTTP status
    and the provider's own error code when the exception carries them.
    """
    name = type(exc).__name__
    details = []
    status = getattr(exc, "status_code", None)
    if status:
        details.append(str(status))
    code = getattr(exc, "code", None)
    if not code:
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            err = body.get("error") if isinstance(body.get("error"), dict) else body
            code = err.get("code") or err.get("type")
    if code:
        details.append(str(code))
    return f"{name}: {' '.join(details)}" if details else name

# ---------------------------------------------------------------------------
# AI provider switch.
#
# LLM_PROVIDER=anthropic sends the same rewrite requests -- same prompts, same
# schema, same quality gates, same publishing rules -- to Claude through
# Anthropic's OpenAI-compatible endpoint instead of to OpenAI. Unset or
# "openai" keeps everything exactly as before.
#
# Claude's endpoint differs from OpenAI's in three ways this adapter absorbs:
#   * it rejects `temperature` below 1 on current models, so it is omitted;
#   * strict json_schema is its only accepted response_format, and its
#     structured outputs do not accept item/length/number limits (maxItems,
#     minItems above 1, minLength, minimum...). Those limits are moved into the
#     field's description so the model still sees them; the quality gates
#     already enforce the counts that matter (paragraphs, local-impact points);
#   * workspace-less keys need an anthropic-workspace-id header.
# ---------------------------------------------------------------------------
ANTHROPIC_OPENAI_BASE_URL = "https://api.anthropic.com/v1/"
DEFAULT_ANTHROPIC_MODEL = "claude-haiku-5-5"
_CLAUDE_LIMIT_WORDS = {
    "minItems": "at least {} items",
    "maxItems": "at most {} items",
    "minLength": "at least {} characters",
    "maxLength": "at most {} characters",
    "minimum": "minimum {}",
    "maximum": "maximum {}",
    "exclusiveMinimum": "greater than {}",
    "exclusiveMaximum": "less than {}",
    "multipleOf": "a multiple of {}",
}


def llm_provider() -> str:
    value = os.getenv("LLM_PROVIDER", "").strip().lower()
    return value or "openai"


def llm_provider_label() -> str:
    return "Claude" if llm_provider() == "anthropic" else "OpenAI"


def provider_client_options() -> dict[str, Any]:
    """Client settings that replace the OpenAI defaults for the chosen provider."""
    if llm_provider() != "anthropic":
        return {}
    key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if not key:
        raise RuntimeError("LLM_PROVIDER=anthropic but ANTHROPIC_API_KEY is not set")
    options: dict[str, Any] = {
        "api_key": key,
        "base_url": os.getenv("ANTHROPIC_OPENAI_BASE_URL", "").strip() or ANTHROPIC_OPENAI_BASE_URL,
    }
    workspace = os.getenv("ANTHROPIC_WORKSPACE_ID", "").strip()
    if workspace:
        options["default_headers"] = {"anthropic-workspace-id": workspace}
    return options


def claude_schema(node: Any) -> Any:
    """Copy of a JSON schema with limits Claude cannot enforce moved into descriptions."""
    if isinstance(node, list):
        return [claude_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    notes: list[str] = []
    for key, value in node.items():
        if key == "properties" and isinstance(value, dict):
            # Property NAMES are data, not keywords: recurse into each value only.
            out[key] = {name: claude_schema(sub) for name, sub in value.items()}
        elif key == "minItems" and isinstance(value, int) and value <= 1:
            out[key] = value
        elif key in _CLAUDE_LIMIT_WORDS:
            notes.append(_CLAUDE_LIMIT_WORDS[key].format(value))
        else:
            out[key] = claude_schema(value)
    if notes:
        existing = str(out.get("description") or "").strip()
        extra = "Must be " + ", ".join(notes) + "."
        out["description"] = f"{existing} {extra}".strip()
    return out


def adapt_request_for_provider(request_kwargs: dict[str, Any]) -> dict[str, Any]:
    if llm_provider() != "anthropic":
        return request_kwargs
    adapted = dict(request_kwargs)
    adapted["model"] = os.getenv("ANTHROPIC_MODEL", "").strip() or DEFAULT_ANTHROPIC_MODEL
    adapted.pop("temperature", None)
    # Current Claude models think before answering unless told not to, and the
    # thinking is charged against max_tokens: on 23 Nov 2026 it consumed the
    # 2,000-token budget and left empty or cut-off articles. The rewrite is a
    # structured writing task that never had thinking with gpt-4o-mini, so
    # switch it off (as model_bridge.py already does for the native API).
    extra_body = dict(adapted.get("extra_body") or {})
    extra_body.setdefault("thinking", {"type": "disabled"})
    adapted["extra_body"] = extra_body
    response_format = adapted.get("response_format")
    if isinstance(response_format, dict) and response_format.get("type") == "json_schema":
        json_schema = dict(response_format.get("json_schema") or {})
        json_schema["strict"] = True
        json_schema["schema"] = claude_schema(json_schema.get("schema") or {})
        adapted["response_format"] = {"type": "json_schema", "json_schema": json_schema}
    elif response_format is not None:
        # json_object and text are a 400 on Claude's endpoint; the reply is
        # still parsed and gated exactly as in "none" mode.
        adapted.pop("response_format", None)
    return adapted


def create_with_rate_limit_retry(
    client: Any, request_kwargs: dict[str, Any], logger: Any = None
) -> Any:
    """Call the model, waiting out rate limits without spending an attempt.

    A tokens-per-minute limit is a pacing signal, not a rewrite failure. Burning
    one of the four editorial attempts on it means a perfectly good story is
    dropped because the paper was briefly talking too fast. Sleep the advised
    time instead, and keep the attempts for genuine quality problems.
    """
    request_kwargs = adapt_request_for_provider(request_kwargs)
    waits = 0
    max_waits = _int_env("LLM_RATE_LIMIT_RETRIES", 6)
    while True:
        try:
            return client.chat.completions.create(**request_kwargs)
        except Exception as exc:  # noqa: BLE001 - provider exception types vary
            delay = rate_limit_delay(exc)
            if delay is None or waits >= max_waits:
                raise
            waits += 1
            if logger is not None:
                logger.info(
                    "Rate limited by the model provider; waiting %.1fs then retrying (%d/%d).",
                    delay,
                    waits,
                    max_waits,
                )
            time.sleep(min(delay + 0.25, 30.0))


def normalise_draft(draft: Any) -> dict[str, Any]:
    if not isinstance(draft, dict):
        return {}
    clean = dict(draft)
    clean["title"] = plain_text(clean.get("title"))[:160]
    paragraphs: list[str] = []
    seen: set[str] = set()
    for raw in clean.get("paragraphs") or []:
        # Sentence-opening filler ("Fortunately, ...") is removed here, before
        # the gate, so no repair call is spent on a word the code can drop.
        paragraph = uk_dates_outside_quotes(strip_filler_openers(plain_text(raw)))
        key = paragraph.casefold()
        if not paragraph or key in seen:
            continue
        seen.add(key)
        paragraphs.append(paragraph)
        if len(paragraphs) >= 12:
            break
    clean["paragraphs"] = paragraphs
    if clean.get("title"):
        clean["title"] = uk_dates_outside_quotes(plain_text(clean.get("title")))
    excerpt = clip(uk_dates_outside_quotes(plain_text(clean.get("excerpt"))))
    if len(excerpt.split()) < 18 and paragraphs:
        excerpt = clip(plain_text(" ".join(paragraphs[:2])))
    clean["excerpt"] = excerpt
    if "social_headline" in clean:
        clean["social_headline"] = plain_text(clean.get("social_headline"))[:160]
    return clean


def draft_word_count(draft: dict[str, Any]) -> int:
    return len(re.findall(
        r"\b[\w’'-]+\b",
        " ".join(str(item or "") for item in draft.get("paragraphs") or []),
    ))


def source_word_count(source_text: str) -> int:
    return len(re.findall(r"\b[\w’'-]+\b", plain_text(source_text)))


# Detail a reader can act on or check: a named road, a route number, a time, a
# figure, a named official, a named body. A report containing none of these is
# not reporting - it is a headline restated at length.
CONCRETE_DETAIL_RE = re.compile(
    r"\b[A-Z][a-z]+(?:\s[A-Z][a-z]+)*\s"
    r"(?:Road|Street|Lane|Way|Avenue|Drive|Close|Park|Hall|Centre|Bridge|"
    r"Station|Reserve|Moor|Lake|Estate|Roundabout|Junction)\b"
    r"|\b[AM]\d{1,4}\b"
    r"|\b\d{1,2}(?::\d{2})?\s?(?:am|pm)\b"
    r"|£\s?\d"
    r"|\b\d{2,}\b"
    r"|\b(?:Councillor|Cllr|Sergeant|Inspector|Superintendent|Chief Executive|Mayor)\s[A-Z]"
    r"|\b(?:Rochdale Borough Council|Greater Manchester Police|Transport for Greater Manchester|"
    r"National Highways|Environment Agency)\b",
)

# Phrasing used to fill space when there is nothing to report. "A major route in
# Rochdale" is what a road name becomes when the road name is not known.
EVASIVE_RE = re.compile(
    r"\b(?:a major route|the major route|a major road|in the area|in the vicinity|"
    r"local authorities are|the relevant authorities|emergency services attended the scene|"
    r"further updates will be provided|as more information becomes available|"
    r"is likely to impact|residents are advised to|motorists are advised to seek alternative)\b",
    re.I,
)


def has_concrete_detail(text: str) -> bool:
    return bool(CONCRETE_DETAIL_RE.search(str(text or "")))


# A source rich enough to support a full-length report.
RICH_SOURCE_WORDS = 320


def length_budget(source_text: str, source_kind: str = "") -> tuple[int, int]:
    """Return (minimum, maximum) body words supported by the source material.

    The previous fixed 200-word floor forced fabrication: given a 40-word
    police snippet and the instruction "expand to at least 200 body words",
    the model's only way to comply was to invent residents' concerns, trends
    and calls for action — which is exactly what reached the live site. The
    budget now scales with the evidence: a rich source keeps the original
    200-word floor and 900-word ceiling; a thin source gets a short-brief
    budget, and the CEILING becomes the enforcement point, so padding a thin
    story is a quality failure rather than a quality requirement.

    Live-page sources (source_kind == "live": weather forecasts, travel
    alerts, service-update pages) are a separate case. Their raw scraped
    text is often bulky — navigation, multiple day tabs, a long list of
    disruptions — without a proportional amount of actual narrative
    substance, so word-count-derived scaling overestimates how much
    genuine report a live snippet can support and produces an
    unsatisfiable floor. These get a small fixed budget instead of one
    scaled from their word count.
    """
    if source_kind == "live":
        return 40, 260
    words = source_word_count(source_text)
    if words >= RICH_SOURCE_WORDS:
        return 200, 900
    floor = max(50, int(words * 0.6))
    cap = min(900, max(floor + 60, int(words * 1.5)))
    return floor, cap


def contains_long_verbatim_phrase(output: str, source: str, words: int = 20) -> bool:
    out_words = re.findall(r"[a-z0-9]+", plain_text(output).lower())
    src_words = re.findall(r"[a-z0-9]+", plain_text(source).lower())
    if len(out_words) < words or len(src_words) < words:
        return False
    source_runs = {
        tuple(src_words[index:index + words])
        for index in range(len(src_words) - words + 1)
    }
    return any(
        tuple(out_words[index:index + words]) in source_runs
        for index in range(len(out_words) - words + 1)
    )


# Which failures are worth spiking a story for.
#
# Measured on 30 August 2026: 34% of Rochdale Daily's OWN published articles
# fail this checker, and 25 of 27 rewrites a run were being binned. The gate had
# become stricter than the paper's own editorial judgement, so it was throwing
# away true, well-sourced reporting over a colon in a headline.
#
# The split below is the fix. An issue that bears on whether the story is TRUE
# -- grounded in the sources, not invented, not plagiarised, not an advert --
# still blocks publication absolutely. An issue that only bears on how well the
# story is WRITTEN is recorded and published anyway. A house-style slip on a
# real story is a smaller failure than not covering the story at all.
INTEGRITY_ISSUE_MARKERS = (
    "did not return an article object",
    "marked the story unpublishable",
    "Ground the report more clearly",       # not grounded in the sources
    "long verbatim source passage",         # copyright
    # "Carry the specific detail through" (the draft left out a road, time,
    # figure or organisation the source names) is deliberately NOT here. Editor,
    # 16 Nov 2026: publish regardless and use what is available at the time. An
    # omission makes a story thinner, never untrue; it was the single biggest
    # story-killer (103 of the weekend's binned rewrites, 14-16 Nov 2026,
    # including a named flat-fire death and attacks on a hospice). It is still
    # asked for on each repair, and logged in style_issues if it remains.
    "unsupported calendar year",            # model invented a date/year not in evidence
    "Source fidelity:",                     # figure, quotation or attributed statement not in the sources
    GATE_REJECTION_PREFIX,                  # advert, listing, out-of-borough
    "Preview date precedes publication",
    "Weekday does not match date",          # e.g. "Saturday, 10 September" on a Thursday (date_check.py)
)


# ---------------------------------------------------------------------------
# Strip, don't bin (editor, 24 Nov 2026: "stop turning things down unless they
# aren't Rochdale"). Measured 17-24 Nov: 89 published, 69 rejected, only 5 of
# them for being outside the borough; 24 for a "name not in source" (mostly
# false alarms such as "AFC", "Town", "Metropolitan"), 6 for a date or year and
# 3 for a figure. When a draft's ONLY remaining integrity problems are an
# unsupported name, date, year, figure or weekday, the sentences carrying them
# are removed and the story is published. Invented quotations, statements
# attributed to someone the source does not quote, a changed legal status,
# copied source text, an ungrounded draft and the advert/out-of-borough gate
# still stop publication: those are the legal and copyright risks.
# ---------------------------------------------------------------------------
STRIPPABLE_ISSUE_PREFIXES = (
    "Source fidelity: the name(s) ",
    "Source fidelity: the date(s) ",
    "Source fidelity: the figure(s) ",
    "Remove unsupported calendar year(s) ",
    "Weekday does not match date",
)
STRIP_MIN_BODY_WORDS = 50
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[\"'‘“A-Z0-9])")


def strippable(issue: str) -> bool:
    return issue.startswith(STRIPPABLE_ISSUE_PREFIXES)


def _strip_terms(issue: str) -> list[str]:
    """The exact words an issue objects to."""
    if issue.startswith("Weekday does not match date"):
        return [m for m in re.findall(r'"([^"]+)"', issue) if m]
    if issue.startswith("Remove unsupported calendar year(s) "):
        body = issue[len("Remove unsupported calendar year(s) "):].split(";", 1)[0]
        return [t.strip() for t in body.split(",") if t.strip()]
    for prefix in STRIPPABLE_ISSUE_PREFIXES[:3]:
        if issue.startswith(prefix):
            body = issue[len(prefix):]
            body = re.split(r"\s+(?:do not appear|are neither)\b", body, maxsplit=1)[0]
            return [t.strip() for t in body.split(",") if t.strip()]
    return []


def _contains_term(sentence: str, term: str) -> bool:
    return re.search(r"(?<![\w])" + re.escape(term) + r"(?![\w])", sentence) is not None


def strip_unsupported_details(draft: dict[str, Any], issues: list[str]) -> dict[str, Any] | None:
    """Remove the sentences carrying unsupported names/dates/figures, or None.

    None means the story cannot be saved this way: a blocking issue remains, or
    too little survives the cut to stand as a report.
    """
    if not issues or not all(strippable(issue) for issue in issues):
        return None
    terms = [term for issue in issues for term in _strip_terms(issue)]
    if not terms:
        return None

    def keep(sentence: str) -> bool:
        return not any(_contains_term(sentence, term) for term in terms)

    stripped = dict(draft)
    paragraphs: list[str] = []
    removed: list[str] = []
    for paragraph in draft.get("paragraphs") or []:
        sentences = _SENTENCE_SPLIT.split(str(paragraph or "").strip())
        kept = [s for s in sentences if keep(s)]
        removed.extend(s for s in sentences if not keep(s))
        if kept:
            paragraphs.append(" ".join(kept))
    excerpt_sentences = _SENTENCE_SPLIT.split(str(draft.get("excerpt") or "").strip())
    excerpt = " ".join(s for s in excerpt_sentences if keep(s)) or (paragraphs[0] if paragraphs else "")
    stripped["paragraphs"] = paragraphs
    stripped["excerpt"] = excerpt
    if len(paragraphs) < 2 or draft_word_count(stripped) < STRIP_MIN_BODY_WORDS:
        return None
    stripped["stripped_unsupported_sentences"] = removed
    return stripped


def integrity_issues(issues: list[str]) -> list[str]:
    """Return only the failures that must stop publication."""
    return [
        issue for issue in issues
        if any(marker in issue for marker in INTEGRITY_ISSUE_MARKERS)
    ]


def style_only(issues: list[str]) -> bool:
    """True when a draft is publishable but imperfectly written."""
    return bool(issues) and not integrity_issues(issues)


def quality_issues(draft: Any, source_text: str, source_kind: str = "") -> list[str]:
    clean = normalise_draft(draft)
    if not clean:
        # Always terminal: an empty result is nothing to publish, not an opinion.
        return ["The model did not return an article object."]

    # The model's THREE self-classification vetoes -- publishable, content_class,
    # is_about_rochdale_borough -- are the model grading its own homework. They
    # were reliable with GPT-4o-mini; Llama vetoes genuine local news out of
    # self-doubt, killing real stories ("Future of Middleton...", the hospital
    # strikes). These are only a SECOND layer: the deterministic Python gates
    # (careers/listing filter in rewrite_candidate, locality and denied-source
    # checks during collection) already vetted this candidate before the model
    # ever saw it, and the objective checks below (grounding, verbatim, length,
    # headline) still run. So when the model is weak, we stop trusting its
    # self-veto and let those independent gates decide. Set
    # TRUST_MODEL_SELF_CLASSIFICATION=false for Cloudflare/Llama.
    trust_self = os.getenv("TRUST_MODEL_SELF_CLASSIFICATION", "true").strip().lower() not in {"0", "false", "no", "off"}
    # The bare `publishable` boolean has no written definition anywhere in the
    # prompt or editorial gate, unlike content_class and is_about_rochdale_borough
    # which carry explicit rules. GPT-4o-mini always set it true; Claude sets it
    # false on genuine local news (all 18 of its first run's candidates,
    # 23 Nov 2026, including a manager sacking and a house-fire rescue).
    # TRUST_MODEL_PUBLISHABLE_FLAG=false ignores only that undefined flag; the
    # advert/listing/out-of-borough gate and every integrity, legal and style
    # check below still run unchanged.
    trust_flag = os.getenv("TRUST_MODEL_PUBLISHABLE_FLAG", "true").strip().lower() not in {"0", "false", "no", "off"}
    if trust_self:
        if trust_flag and not bool(clean.get("publishable")):
            return ["The model marked the story unpublishable."]
        rejection = gate_rejection(clean)
        if rejection and _borough_evidence_overrules_non_local(rejection, source_text):
            rejection = []
        if rejection:
            return rejection

    title = clean.get("title") or ""
    excerpt = clean.get("excerpt") or ""
    paragraphs = clean.get("paragraphs") or []
    combined = plain_text(" ".join([title, excerpt, *paragraphs]))
    issues: list[str] = []

    if len(title.split()) < 4 or len(title.split()) > 26:
        issues.append("Write a specific complete headline of 4-26 words.")
    if len(excerpt.split()) < 15:
        issues.append("Write a useful standfirst.")
    # The paragraph floor scales with the evidence. A fixed four forced the
    # model to keep writing after the facts ran out, and four paragraphs built
    # on a headline is four paragraphs of "emergency services attended" and
    # "further updates will be provided". A two-paragraph brief that says what
    # is known is a better piece of journalism than a padded one.
    source_has_detail = has_concrete_detail(source_text)
    min_paragraphs = 4 if source_word_count(source_text) >= RICH_SOURCE_WORDS else 2
    if len(paragraphs) < min_paragraphs:
        issues.append(
            f"Use at least {min_paragraphs} substantive paragraphs."
        )
    words = draft_word_count(clean)
    floor, cap = length_budget(source_text, source_kind)
    if words < floor:
        issues.append(
            f"Write at least {floor} body words using only facts already "
            f"present in the sources; the draft currently has {words}."
        )
    if words > cap:
        issues.append(
            f"Tighten the report to fewer than {cap} body words. The source "
            "material only supports a short report; cut every sentence that "
            "is not directly supported by the supplied evidence."
        )
    if GENERIC_COPY_RE.search(combined):
        issues.append("Remove publishing-process language and report the story itself.")

    # Publication/index timestamps are metadata, not event dates. A recurring
    # failure mode was the model turning a fresh aggregator timestamp into a
    # claim that an old event happened this year. Any calendar year introduced
    # by the draft must therefore be present in the actual source prose.
    source_years = set(re.findall(r"\b20\d{2}\b", plain_text(source_text)))
    output_years = set(re.findall(r"\b20\d{2}\b", combined))
    # A current, dated source ("on Saturday 17 October") is about this year;
    # writing "17 October 2026" adds no claim. This alone killed 20 stories in
    # the week to 19 Oct 2026 ("New bid for extra trains from Rochdale to
    # London is refused"). Only the current year is allowed, and only when the
    # source states a month-dated event without a year of its own; any other
    # year still has to appear in the source prose.
    if _source_has_yearless_date(plain_text(source_text)):
        source_years.add(str(time.gmtime().tm_year))
    unsupported_years = sorted(output_years - source_years)
    if unsupported_years:
        issues.append(
            "Remove unsupported calendar year(s) "
            + ", ".join(unsupported_years)
            + "; source publication timestamps are not event dates."
        )

    # A weekday the calendar contradicts is a wrong core fact (12 Nov 2026:
    # 31 pages, mostly fixture previews where the model filled in a day).
    from date_check import issue_text as _weekday_issue, weekday_errors as _weekday_errors
    from date_check import outdated_preview, PAST_PREVIEW_MARKER
    if outdated_preview(title):
        issues.append(f"{PAST_PREVIEW_MARKER}. Check the source and tense. Never infer another year.")
    weekday_problems = _weekday_errors(" . ".join([title, excerpt, *paragraphs]), time.strftime("%Y-%m-%d"))
    if weekday_problems:
        issues.append(_weekday_issue(weekday_problems))

    body_only = plain_text(" ".join(paragraphs))
    if EVASIVE_RE.search(body_only):
        issues.append(
            "Remove filler phrasing such as \"a major route\", \"in the area\" and "
            "\"further updates will be provided\". Name the road, the place and the "
            "body involved, or leave the detail out entirely."
        )

    # Only ask for detail the source actually contains. Demanding specifics from
    # a source that has none is an instruction to invent them, which is the
    # failure this gate exists to prevent.
    if source_has_detail and not has_concrete_detail(body_only):
        issues.append(
            "The source names a road, time, figure or organisation and the draft "
            "does not. Carry the specific detail through."
        )

    # A preposition running straight into punctuation means the model left a
    # date, time or place blank ("the first session set to take place on .").
    if re.search(r"\b(?:on|at|from|until|between|by)\s*[.,;:]", combined):
        issues.append(
            "Complete or remove the sentence with a missing date, time or "
            "place; never leave a preposition hanging before punctuation."
        )

    # The headline must describe the same story as the body. A published
    # example: headline about indoor five-a-side football sessions on a body
    # entirely about back-care yoga at the same venue.
    title_tokens = {
        token for token in re.findall(r"[a-z0-9-]+", title.lower())
        if len(token) >= 4 and token not in STOPWORDS
    }
    body_tokens = set(re.findall(r"[a-z0-9-]+", " ".join([excerpt, *paragraphs]).lower()))
    if len(title_tokens) >= 4:
        present = len(title_tokens & body_tokens)
        if present / len(title_tokens) < 0.6:
            issues.append(
                "Align the headline with the report: most of its key words "
                "never appear in the body, so the headline and body describe "
                "different stories."
            )

    source_tokens = {
        token for token in re.findall(r"[a-z0-9]+", source_text.lower())
        if len(token) >= 4 and token not in STOPWORDS
    }
    output_tokens = {
        token for token in re.findall(r"[a-z0-9]+", combined.lower())
        if len(token) >= 4 and token not in STOPWORDS
    }
    if len(source_tokens) >= 4 and len(source_tokens & output_tokens) < 3:
        issues.append("Ground the report more clearly in the supplied facts.")
    if contains_long_verbatim_phrase(combined, source_text, 20):
        issues.append("Rewrite the long verbatim source passage.")
    # Every figure, quotation and "X said" sentence must come from the sources.
    # Added 12 Nov 2026: four live stories carried statements their only source
    # never made (an invented GMP line on the Armistice Day imitation-firearm
    # arrest; invented council, RBH and GMP quotes on three others). The checks
    # above only asked whether the draft shared some words with the source.
    issues.extend(fidelity_issues(
        ". ".join(part.strip().rstrip(".") for part in [title, excerpt, *paragraphs] if part.strip()),
        source_text,
    ))
    # A named defendant or a charge the draft dropped (10 Dec 2026). Blocking:
    # "suspect named" with no name, and "expected to face proceedings" for a
    # man already charged and remanded, misstate the record.
    issues.extend(omission_issues(
        ". ".join(part.strip().rstrip(".") for part in [title, excerpt, *paragraphs] if part.strip()),
        source_text,
    ))
    # v12: the sources quote someone, the draft quotes no one. Measured
    # 7 Nov 2026: only 18 of the last 150 rewrites carried a direct quote.
    if source_has_quote(source_text) and not draft_has_quote(combined):
        issues.append("The sources quote a named person: use the most telling words as an exact, attributed quotation by the third to fifth paragraph.")
    issues.extend(style_issues(clean, source_kind))
    return issues


# Double or single quotation marks, straight or curly. A single quote, straight
# or curly, with a letter on both sides is an apostrophe (we're, park's), never
# the end of the quotation (7 Nov 2026 review: ‘We’re working...’ was missed).
_QUOTE_RE = re.compile(
    r"[\"“]([^\"“”]{25,}?)[\"”]"
    r"|‘((?:[^‘’]|(?<=[A-Za-z])’(?=[A-Za-z])){25,}?)’(?![A-Za-z])"
    r"|(?<![A-Za-z])'((?:[^']|(?<=[A-Za-z])'(?=[A-Za-z])){25,}?)'(?![A-Za-z])"
)
_DRAFT_QUOTE_RE = re.compile(
    r"[\"“]([^\"“”]{8,}?)[\"”]"
    r"|‘((?:[^‘’]|(?<=[A-Za-z])’(?=[A-Za-z])){8,}?)’(?![A-Za-z])"
    r"|(?<![A-Za-z])'((?:[^']|(?<=[A-Za-z])'(?=[A-Za-z])){8,}?)'(?![A-Za-z])"
)


def _quoted(match: re.Match[str]) -> str:
    return next((g for g in match.groups() if g), "")
_SPEECH_RE = re.compile(r"\b(?:said|says|added|told|explained|commented|stated)\b", re.I)


def source_has_quote(text: str) -> bool:
    """A direct quotation of at least five words, with a speech verb within
    120 characters of it: someone was quoted, not a title or a slogan."""
    text = str(text or "")
    for match in _QUOTE_RE.finditer(text):
        if len(_quoted(match).split()) < 5:
            continue
        window = text[max(0, match.start() - 120):match.end() + 120]
        if _SPEECH_RE.search(window):
            return True
    return False


def draft_has_quote(text: str) -> bool:
    return any(len(_quoted(m).split()) >= 3 for m in _DRAFT_QUOTE_RE.finditer(str(text or "")))


# Sites whose pages help a reader act on a story: fundraisers, petitions and
# public bodies. A news publisher's page is never a "useful link".
_RESOURCE_HOST_RE = re.compile(
    r"(?:^|\.)(?:gofundme\.com|justgiving\.com|crowdfunder\.co\.uk|change\.org|"
    r"petition\.parliament\.uk|gov\.uk|nhs\.uk|police\.uk|org\.uk|ac\.uk|sch\.uk)$",
    re.I,
)


def _local_impact_instruction() -> str:
    """The writer's brief for the 'What it means for <place>' box; the box
    itself is built and policed in local_impact.py."""
    from local_impact import WRITER_INSTRUCTION
    return WRITER_INSTRUCTION


def verified_useful_links(links: Any, source_text: str, limit: int = 4) -> list[dict[str, str]]:
    """Links the rewrite offered, kept only when the exact address appears in
    the supplied sources and the site is a fundraiser, petition or public body
    (editor, 7 Nov 2026: a story concludes with how readers can act)."""
    from urllib.parse import urlparse
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    text = str(source_text or "")
    for item in links if isinstance(links, list) else []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip().rstrip(".,;)")
        label = plain_text(item.get("label"))[:80]
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or not label:
            continue
        host = parsed.netloc.lower().removeprefix("www.")
        if not _RESOURCE_HOST_RE.search(host) or url in seen:
            continue
        if url not in text and url.rstrip("/") not in text:
            continue
        seen.add(url)
        out.append({"label": label, "url": url})
        if len(out) >= limit:
            break
    return out


def useful_links_html(links: list[dict[str, str]]) -> str:
    import html as _html
    return "".join(
        f'<p class="rd-useful-link">{_html.escape(link["label"])}: '
        f'<a href="{_html.escape(link["url"], quote=True)}" target="_blank" rel="noopener nofollow">'
        f'{_html.escape(link["url"].split("//", 1)[-1].rstrip("/"))}</a></p>'
        for link in links
    )


def enrich_records(
    records: list[dict[str, Any]],
    fetch_metadata,
    canonicalise_url,
    source_is_denied,
    logger,
) -> list[dict[str, Any]]:
    enriched: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in records[:12]:
        record = dict(raw)
        url = canonicalise_url(str(record.get("url") or ""))
        key = url or plain_text(record.get("title")).casefold()
        if not key or key in seen:
            continue
        seen.add(key)

        current_body = plain_text(record.get("body_excerpt"))
        current_summary = plain_text(record.get("summary"))
        if url and len(current_body) < 700 and not source_is_denied(str(record.get("name") or ""), url):
            try:
                metadata = fetch_metadata(url)
                richer_body = plain_text(metadata.get("body_excerpt"))
                richer_summary = plain_text(metadata.get("description"))
                richer_title = plain_text(metadata.get("title"))
                if richer_title and len(richer_title) > len(str(record.get("title") or "")):
                    record["title"] = richer_title
                if len(richer_summary) > len(current_summary):
                    record["summary"] = richer_summary
                if len(richer_body) > len(current_body):
                    record["body_excerpt"] = richer_body
                resolved = canonicalise_url(str(metadata.get("url") or url))
                if resolved:
                    record["url"] = resolved
            except Exception as exc:
                logger.debug("Source enrichment unavailable for %s: %s", url, exc)
        enriched.append(record)
    return enriched


def compact_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    compacted: list[dict[str, Any]] = []
    total = 0
    for raw in records[:12]:
        record = dict(raw)
        record["title"] = plain_text(record.get("title"))[:300]
        record["summary"] = plain_text(record.get("summary"))[:2200]
        record["body_excerpt"] = plain_text(record.get("body_excerpt"))[:5200]
        size = len(json.dumps(record, ensure_ascii=False))
        if compacted and total + size > 32000:
            break
        compacted.append(record)
        total += size
    return compacted



FACT_NOTES_SCHEMA = {
    "name": "source_fact_notes",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "facts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "fact": {"type": "string"},
                        "evidence": {"type": "string"},
                    },
                    "required": ["fact", "evidence"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["facts"],
        "additionalProperties": False,
    },
}


def extract_fact_notes(client, model: str, source_text: str, logger) -> list[str]:
    """One bounded extraction call; only evidenced, independently worded notes survive.

    Evidence is checked against the original prose here and then withheld from
    the article writer. The final article still faces the original quality gate.
    """
    instructions = (
        "Extract atomic fact notes for a local reporter. Return JSON with a facts "
        "array of objects containing fact and evidence. Each fact must be at most "
        "24 words, independently phrased, and supported entirely by its evidence. "
        "Evidence must be an exact passage from the supplied source text. "
        "Keep names, figures, dates, locations, attribution, uncertainty and legal "
        "status exact. Do not infer event dates from publication metadata. "
        "Do not include direct quotations in fact notes or invent context. "
        "Do not repeat 12 consecutive source words. Cover the material facts, "
        "up to 24 notes; omit anything the evidence cannot establish."
    )
    kwargs = {
        "model": model,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": source_text},
        ],
        "temperature": 0.18,
        "max_tokens": _int_env("LLM_MAX_TOKENS", 2000),
    }
    mode = os.getenv("LLM_RESPONSE_FORMAT", "json_schema").strip().lower()
    if mode == "json_schema":
        kwargs["response_format"] = {"type": "json_schema", "json_schema": FACT_NOTES_SCHEMA}
    elif mode == "json_object":
        kwargs["response_format"] = {"type": "json_object"}
    try:
        response = create_with_rate_limit_retry(client, kwargs, logger)
        message = response.choices[0].message
        content = (getattr(message, "content", "") or "").strip()
        if not _looks_like_json(content):
            reasoning = (getattr(message, "reasoning", "") or "").strip()
            if _looks_like_json(reasoning):
                content = reasoning
        payload = json.loads(extract_json_object(content) or "{}")
        facts = payload.get("facts", []) if isinstance(payload, dict) else []
        source = plain_text(source_text)
        notes = []
        for item in facts[:24] if isinstance(facts, list) else []:
            if not isinstance(item, dict):
                continue
            fact = plain_text(item.get("fact"))
            evidence = plain_text(item.get("evidence"))
            if not fact or not evidence or evidence not in source:
                continue
            if len(fact.split()) > 24 or contains_long_verbatim_phrase(fact, source_text, 12):
                continue
            # A note cannot introduce a number absent from its supporting passage.
            if set(re.findall(r"\b\d+(?:[.,]\d+)*\b", fact)) - set(re.findall(r"\b\d+(?:[.,]\d+)*\b", evidence)):
                continue
            if fact not in notes:
                notes.append(fact)
        return notes
    except Exception as exc:
        logger.warning("Fact-note extraction failed: %s", type(exc).__name__)
        return []


# A publisher headline can be repeated in an RSS summary or Google wrapper.
# Require detail about this story before spending a model call on a rewrite.
MIN_SOURCE_WORDS_BEYOND_HEADLINE = 20
HEADLINE_GATED_KINDS = {"article", "publisher_rss", "aggregator_discovered_article"}


def source_words_beyond_headlines(candidate, source_records) -> int:
    """Count distinct words in primary and same-incident evidence only."""
    def words(value):
        text = re.sub(r"https?://\S+", " ", plain_text(value), flags=re.I)
        return set(re.findall(r"[^\W_]+", text.casefold()))

    known = words(getattr(candidate, "source_title", "")) | words(getattr(candidate, "source_name", ""))
    detail = set()
    for record in source_records or []:
        if not isinstance(record, dict):
            continue
        # Ordinary source records in the story cluster predate context tags.
        # Context research must identify the same incident, never background.
        if record.get("context_is_same_incident", True) is not True:
            continue
        if record.get("context_role") not in (None, "", "primary", "same_incident"):
            continue
        if record.get("source_kind") == "official_social" and not record.get("context_is_same_incident"):
            continue
        for field in ("name", "source_name", "title"):
            known.update(words(record.get(field)))
        for field in ("summary", "body_excerpt"):
            detail.update(words(record.get(field)))
    if not source_records:
        detail.update(words(getattr(candidate, "source_summary", "")))
        detail.update(words(getattr(candidate, "source_body_excerpt", "")))
    return len(detail - known)


def request_article(
    *,
    client,
    model: str,
    schema: dict[str, Any],
    candidate,
    source_records: list[dict[str, Any]],
    social_context: list[dict[str, Any]],
    source_text: str,
    sensitive: bool,
    right_to_reply_email: str,
    logger,
    on_skip=None,
) -> dict[str, Any] | None:
    """Return a publishable draft, or None with the terminal reason reported.

    Every None is reported once through ``on_skip(reason)`` so the run status can
    distinguish an OpenAI outage from a correct editorial-gate rejection from a
    quality gate that the model could not satisfy. Before this, all three were
    logged as one "no coherent grounded rewrite" bucket and were indistinguishable
    in scraper_status.json.
    """

    def skip(reason: str) -> None:
        if on_skip is not None:
            try:
                on_skip(reason)
            except Exception:  # never let bookkeeping break a rewrite
                pass

    if is_non_article_service_page(getattr(candidate, "source_url", "")):
        skip("editorial gate: REJECTED_NON_NEWS")
        return None

    # The structured feeds, live alerts and GMP press releases have their
    # own evidence format. Keep them and public-body sources on their own path.
    kind = str(getattr(candidate, "source_kind", "") or "article").strip().casefold()
    if kind in HEADLINE_GATED_KINDS:
        from outlet_credibility import verdict_without_page
        source = verdict_without_page(getattr(candidate, "source_url", "")) or {}
        if not source.get("official"):
            count = source_words_beyond_headlines(candidate, source_records)
            if count < MIN_SOURCE_WORDS_BEYOND_HEADLINE:
                skip(f"waiting for source text: {count} distinct words beyond the headlines "
                     f"(needs {MIN_SOURCE_WORDS_BEYOND_HEADLINE})")
                return None

    system_message = HOUSE_STYLE_SYSTEM
    source_kind = str(getattr(candidate, "source_kind", "") or "")
    floor, cap = length_budget(source_text, source_kind)

    base_payload = {
        "primary_source": getattr(candidate, "source_name", ""),
        "primary_url": getattr(candidate, "source_url", ""),
        "source_published_at": getattr(candidate, "source_published_at", ""),
        "detected_area": getattr(candidate, "area", ""),
        "detected_category": getattr(candidate, "category", ""),
        "source_records": source_records,
        "social_context": social_context,
        "sensitive_story": sensitive,
        "editorial_gate": EDITORIAL_GATE_INSTRUCTIONS,
        "editorial_requirements": {
            "minimum_body_words": floor,
            "maximum_body_words": cap,
            "target_body_words": f"{floor}-{cap}",
            "length_policy": (
                "This budget reflects how much verified source material "
                "exists. A thin source gets a short accurate brief of four "
                "tight paragraphs. Never pad towards a word count with "
                "unsupported reaction, trends, background or speculation; "
                "a short true report always beats a long invented one."
            ),
            "paragraphs": "4-10",
            "story_order": [
                "why Rochdale readers are invested (with the news, in the opening)",
                "what happened",
                "quotes and comments",
                "background",
                "conclusion: decisions, next developments, how readers can act, or one closing fact",
            ],
            "useful_links": (
                "Up to 4 objects {label, url} for petitions, fundraisers (GoFundMe, JustGiving, Crowdfunder) "
                "and official resources (council, NHS, police, charity pages) that help readers act. "
                "Copy each url exactly from source_records; never write a url that is not there. Empty list when none."
            ),
            "local_impact": _local_impact_instruction(),
            "seo": "Natural descriptive headline; no keyword stuffing or clickbait.",
            "headline_style": (
                "British newspaper sentence case: capitalise only the first word and "
                "proper nouns (people, places, organisations, named events). Never "
                "Title Case. Lead with the person or place and the key fact; aim for 70 "
                "characters or fewer, and name the central person when the sources do. Example: 'Rochdale AFC draw 2-2 with Grimsby "
                "Town after late equaliser', not 'Rochdale AFC Draw 2-2 With Grimsby "
                "Town After Late Equaliser'."
            ),
            "temporal_accuracy": (
                "source_published_at is publication/index metadata only. Never infer "
                "that the reported event happened on that date. State an event date "
                "only when the source prose explicitly supports it; retrospective "
                "material must never be rewritten as a current event."
            ),
            "house_style": STYLE_VERSION,
            "retain_local_impact_context": True,
            "social_headline": (
                "The line a Facebook reader sees above the photo: lead with the "
                "person and the human stake, plain words, 30-110 characters, "
                "sentence case, different wording from the headline, only "
                "verified facts, no question on crime, court or police stories."
            ),
            "paragraph_style": (
                "One or two sentences per paragraph, 45 words at most. The "
                "standfirst adds a fact the headline and paragraph 1 lack; "
                "paragraph 2 never restates paragraph 1."
            ),
            "reader_first_questions": reader_questions_for(
                getattr(candidate, "category", ""), source_kind
            ),
            "five_ws": (
                "The first two paragraphs answer who, what, where and when, as far as "
                "the sources establish them: named people and organisations with their "
                "roles, the street or place and town in the borough, and the day and "
                "date. Then explain how and why, and what it means for people in the "
                "borough: who is affected, what changes for them and what happens next. "
                "Leave out any of these the sources do not establish; never guess one."
            ),
            "reader_first_rule": (
                "Answer only questions that the supplied evidence actually supports. "
                "Make the result readable, not a stock question-and-answer template. "
                "Never invent hours, costs, routes, results, quotations or official actions."
            ),
        },
        "right_to_reply": (
            "Anyone directly affected may request a correction or right of reply by emailing "
            + right_to_reply_email
            + "."
        ),
    }

    previous = None
    feedback: list[str] = []
    last_feedback: list[str] = []
    api_failures = 0
    last_api_error = ""
    fact_notes = None
    fact_notes_attempted = False
    for attempt in range(4):
        payload = dict(base_payload)
        if fact_notes:
            # Remove both anchors that caused the copying loop. Source evidence
            # remains available to the independent validator, never this writer.
            payload["source_records"] = []
            payload["social_context"] = []
            payload["verified_fact_notes"] = fact_notes
            payload["composition_instruction"] = (
                "Write a new article from these fact notes in your own structure. "
                "Use only these facts; preserve attribution and legal status. "
                "Do not recreate the source wording or invent quotations."
            )
        if attempt:
            if not fact_notes:
                payload["previous_draft"] = previous
            payload["repair_required"] = feedback
            payload["repair_instruction"] = (
                "Correct every issue while preserving all supported facts. "
                "Do not pad with generic prose, and never add reaction, "
                "trends or consequences that the sources do not state."
            )
        finish_reason = None
        try:
            # OpenAI supports strict json_schema output; most other
            # OpenAI-compatible providers (Cloudflare Workers AI / Llama, Groq,
            # Gemini's compat layer) do not, and reject that response_format
            # outright -- which would turn a provider switch into a total
            # rewrite outage. LLM_RESPONSE_FORMAT lets the caller pick the mode
            # the endpoint actually accepts: "json_schema" (OpenAI, default),
            # "json_object" (Cloudflare et al -- the schema still steers the
            # model via the system prompt, and normalise_draft + the quality
            # gate validate the result), or "none" for the most permissive
            # endpoints. Whatever comes back is JSON-parsed and gated exactly
            # the same way, so a weaker output mode costs quality, never safety.
            mode = os.getenv("LLM_RESPONSE_FORMAT", "json_schema").strip().lower()
            request_kwargs = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system_message},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ],
                "temperature": 0.18,
                # Providers meter a request as input tokens PLUS this reservation,
                # so an oversized cap spends a free tier's tokens-per-minute budget
                # on output that is never written. Articles run to a few hundred
                # words; LLM_MAX_TOKENS raises it again if a model needs room.
                "max_tokens": _int_env("LLM_MAX_TOKENS", 2000),
            }
            if mode == "json_schema":
                request_kwargs["response_format"] = {"type": "json_schema", "json_schema": schema}
            elif mode == "json_object":
                request_kwargs["response_format"] = {"type": "json_object"}
            # mode == "none": send no response_format at all.
            response = create_with_rate_limit_retry(client, request_kwargs, logger)
            finish_reason = getattr(response.choices[0], "finish_reason", None)
            message = response.choices[0].message
            content = (getattr(message, "content", "") or "").strip()
            # Reasoning models (Groq's gpt-oss especially) sometimes return an
            # empty `content` and leave the answer in `reasoning`. Read it rather
            # than losing a good story to an empty reply.
            if not _looks_like_json(content):
                reasoning = (getattr(message, "reasoning", "") or "").strip()
                if _looks_like_json(reasoning):
                    content = reasoning
            draft = normalise_draft(json.loads(extract_json_object(content) or "{}"))
        except Exception as exc:
            api_failures += 1
            last_api_error = describe_api_error(exc)
            logger.warning(
                "%s journalism attempt %d failed for %s: %s%s",
                llm_provider_label(),
                attempt + 1,
                getattr(candidate, "source_url", ""),
                exc,
                f" [finish_reason={finish_reason}]" if finish_reason else "",
            )
            continue

        feedback = quality_issues(draft, source_text, source_kind)
        if not feedback:
            return draft
        if any(issue.startswith(GATE_REJECTION_PREFIX) for issue in feedback):
            # Terminal: adverts, listings, job/search templates, directory
            # pages and out-of-borough material are never repaired into
            # publication, and re-prompting would only pressure the model
            # to relabel them.
            logger.info(
                "Editorial gate rejected %s: %s",
                getattr(candidate, "source_url", ""),
                "; ".join(feedback),
            )
            gate = next(issue for issue in feedback if issue.startswith(GATE_REJECTION_PREFIX))
            skip("editorial gate: " + gate.split(":", 1)[0].strip()[:60])
            return None
        previous = draft
        last_feedback = feedback
        if (
            attempt < 3
            and not fact_notes_attempted
            and any("long verbatim source passage" in issue for issue in feedback)
        ):
            fact_notes_attempted = True
            fact_notes = extract_fact_notes(client, model, source_text, logger)
            if not fact_notes:
                # Do not spend the remaining calls repairing the same copied
                # prose when a grounded fact pack could not be produced.
                skip("quality gate: fact-note rebuild unavailable after source overlap")
                return None
        veto_detail = ""
        if isinstance(draft, dict) and (
            any("unpublishable" in issue or "not about" in issue.lower() for issue in feedback)
            or not str(draft.get("title") or "").strip()
        ):
            # Record the model's own explanation for a self-veto, so a run log
            # shows WHY a story was refused rather than only that it was.
            veto_detail = " [model said: finish=%s, publishable=%s, content_class=%s, rochdale=%s, reason=%s]" % (
                finish_reason,
                draft.get("publishable"),
                draft.get("content_class"),
                draft.get("is_about_rochdale_borough"),
                str(draft.get("reason") or "")[:300],
            )
        logger.warning(
            "Journalism repair requested after attempt %d for %s: %s%s",
            attempt + 1,
            getattr(candidate, "source_url", ""),
            "; ".join(feedback),
            veto_detail,
        )

    # Four attempts spent. The old behaviour discarded the best draft and
    # published nothing, which is how 25 of 27 stories a run were lost. If what
    # remains is only house style, run the story: it is true, it is grounded in
    # the sources, and a reader is better served by imperfect prose about a real
    # event than by silence. Anything touching the integrity of the piece still
    # returns None.
    if previous and last_feedback and style_only(last_feedback):
        previous = dict(previous)
        previous["style_issues"] = list(last_feedback)
        logger.warning(
            "Publishing after %d repair attempts with house-style issues "
            "outstanding for %s: %s",
            4,
            getattr(candidate, "source_url", ""),
            "; ".join(last_feedback),
        )
        return previous
    if previous and last_feedback:
        integrity_left = integrity_issues(last_feedback)
        rescued = strip_unsupported_details(previous, integrity_left) if integrity_left else None
        if rescued is not None:
            rescued["style_issues"] = [i for i in last_feedback if i not in integrity_left]
            logger.warning(
                "Publishing %s after removing %d sentence(s) with unsupported details: %s",
                getattr(candidate, "source_url", ""),
                len(rescued.get("stripped_unsupported_sentences") or []),
                "; ".join(integrity_left),
            )
            return rescued
    if previous is None:
        # No draft ever came back: every attempt raised inside the API call.
        skip(f"{llm_provider_label()}: all {api_failures} attempts failed ({last_api_error or 'unknown error'})")
    else:
        # A draft exists but still fails an integrity (non-style) check after
        # four repairs. Name the first such check so a gate that is too strict
        # shows up as a pattern rather than as silence.
        integrity = [issue for issue in last_feedback if not style_only([issue])]
        first = (integrity or last_feedback or ["unspecified"])[0]
        skip("quality gate after 4 repairs: " + first[:90])
    return None


def enforce_category_minimums(
    selected: list[dict[str, Any]],
    pool: list[dict[str, Any]],
    target: int,
    category_getter,
    minimums: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    floors = minimums or DEFAULT_CATEGORY_MINIMUMS
    output = list(selected[:target])
    counts = Counter(category_getter(item) for item in output)

    for category, minimum in floors.items():
        available = [item for item in pool if category_getter(item) == category]
        required = min(minimum, len(available))
        while counts[category] < required:
            addition = next((item for item in available if item not in output), None)
            if addition is None:
                break
            if len(output) < target:
                output.append(addition)
                counts[category] += 1
                continue

            removable_index = None
            for index in range(len(output) - 1, -1, -1):
                other = category_getter(output[index])
                other_available = sum(1 for item in pool if category_getter(item) == other)
                other_floor = min(floors.get(other, 1), other_available)
                if other != category and counts[other] > other_floor:
                    removable_index = index
                    break
            if removable_index is None:
                break
            removed = output.pop(removable_index)
            counts[category_getter(removed)] -= 1
            output.append(addition)
            counts[category] += 1
    return output[:target]
