"""Red Incident card: strict editorial allowlist (15 Dec 2026).

Only actual crashes, road shutdowns, deaths, crime scenes, evacuations,
bomb threats, or school/nursery lockdowns qualify. General emergency wording
is never sufficient. Preserve the normal image hierarchy for other stories.
"""
from __future__ import annotations

import html
import re
from typing import Any

INCIDENT_CATEGORY = "community"
INCIDENT_CARD = "assets/img/cards/incident-card.jpg"
INCIDENT_STATUS = "incident-card"
INCIDENT_ALT = "Incident"


def _plain(value: Any) -> str:
    text = re.sub(r"<[^>]+>", " ", str(value or ""))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()



# An actual event, not a service, warning, policy, advice or historical feature.
# Match the event in the headline; only inspect the lead for headlines explicitly
# reporting a response/scene, never a guide that happens to mention a danger.
QUALIFYING_EVENT_RE = re.compile(
    r"\b(?:crash(?:es|ed)?|collisions?|collided|overturned|"
    r"hit by (?:a |an? )?(?:car|van|lorry|bus|vehicle|train|tram)|"
    r"run over|fatal(?:ity|ities)|found dead|pronounced dead|"
    r"(?:man|woman|boy|girl|child|person|teenager|driver|pedestrian|cyclist|resident|patient|people|passengers?)\s+"
    r"(?:(?:has|have|was|were)\s+)?(?:died|dies|killed)|"
    r"died|dies|death of|sudden death|tragic death|unexplained death|"
    r"crime scene|police cordon|cordoned off|"
    r"(?:death|died|dies|killed) (?:at|in|after|following|on|near)|"
    r"evacuat(?:ed|es|ion|ions)|bomb threats?|"
    r"(?:road|street|lane|motorway|carriageway|junction|M\d+|A\d+)\s+(?:\w+\s+){0,3}"
    r"(?:closed|shut(?: down)?|blocked|closure)|"
    r"(?:closed|shut|blocked|closes|closure of)\s+(?:the\s+)?(?:\w+\s+){0,3}"
    r"(?:road|street|lane|motorway|carriageway|junction|M\d+|A\d+))\b",
    re.I,
)
SCHOOL_RE = re.compile(r"\b(?:schools?|nurser(?:y|ies)|pupils|primary|secondary)\b", re.I)
LOCKDOWN_RE = re.compile(r"\b(?:lockdown|lock-down|locked down|lock down)\b", re.I)
RESPONSE_RE = re.compile(r"\b(?:emergency services|police|firefighters|fire service|incident|explosion|fire|ambulance)\b", re.I)
EMERGENCY_RE = re.compile(r"\bemergency services\b", re.I)
NON_EVENT_RE = re.compile(
    r"\b(?:guide|tips|advice|how to|what to do|where to get|where to find|"
    r"prepare for|preparedness|prevention|training|exercise|drill|"
    r"anniversary|roadworks|planned closure|scheduled closure|will (?:close|be closed)|"
    r"crash course|crash diet|market crash|caliber collision|"
    r"emergency dentists?|emergency dental|emergency contraception|emergency briefing|"
    r"death rates?|death toll statistics|death penalty|risk of death|"
    r"bomb threat hoax training|evacuation plan|no (?:bomb threat|crash|collision|deaths?|evacuation)|"
    r"avoids? (?:crash|collision|death)|near[- ]miss|"
    # Planned or political road closures are traffic notices, not incidents
    # (editor, 15 Dec 2026: only a road actually shut down by something happening).
    r"scheduled|temporary (?:road )?closure|closure trial|trial closure|resurfacing|"
    r"meeting|councillors?|vote[sd]?|consultation|traffic lights|"
    # Not a death now: near-deaths and decades-old deaths.
    r"nearly died|almost died|seeks answers|\d+ years (?:ago|on|later)|after \d+ years)\b",
    re.I,
)
COURT_RE = re.compile(r"\b(?:charged|convicted|sentenced|jailed|pleads? guilty|court|inquest)\b", re.I)
# These are image policy checks, not classification of the entire crime beat.
def _qualifying_event(text: str) -> bool:
    return bool(QUALIFYING_EVENT_RE.search(text) or
                (SCHOOL_RE.search(text) and LOCKDOWN_RE.search(text)))

def _eligible_title(text: str) -> bool:
    from aftermath import is_memorial_title
    return bool(text and not is_memorial_title(text) and not NON_EVENT_RE.search(text)
                and not COURT_RE.search(text))

def is_incident_title(title: Any) -> bool:
    """Retain Community routing only for genuine, qualifying emergency reports."""
    text = _plain(title)
    return bool(_eligible_title(text) and EMERGENCY_RE.search(text) and _qualifying_event(text))

def _event_qualifies(article: Any) -> bool:
    if not isinstance(article, dict):
        return False
    from aftermath import is_aftermath, _first_paragraph
    title = _plain(article.get("title"))
    if not _eligible_title(title) or is_aftermath(article):
        return False
    if _qualifying_event(title):
        return True
    if not RESPONSE_RE.search(title):
        return False
    lead = _plain(article.get("excerpt") or article.get("summary") or "") + " " + _first_paragraph(article)
    # The lead must state the qualifying event, not just imply one.
    return _qualifying_event(lead) and not NON_EVENT_RE.search(lead)

def is_crash_or_health_incident(article: Any) -> bool:
    """Compatibility entry point; medical emergencies alone no longer qualify."""
    return wants_incident_card(article)

def wants_incident_card(article: Any) -> bool:
    """Strict editorial allowlist. Manual flags cannot bypass eligibility."""
    if not _event_qualifies(article):
        return False
    if article.get("incident_card") is False:
        return False
    if article.get("editor_photo") is True or article.get("image_policy") == "editor-supplied-photo":
        return False
    if "-supplied." in str(article.get("image_url") or article.get("img") or ""):
        return False
    # A mere arrest or court follow-up should still use ordinary police imagery.
    if re.search(r"\barrest(?:ed|s)?\b", _plain(article.get("title")), re.I):
        return False
    return True

def is_incident(article: Any) -> bool:
    return bool(isinstance(article, dict) and is_incident_title(article.get("title"))
                and wants_incident_card(article))

def has_incident_card(article: dict[str, Any]) -> bool:
    return any(re.search(r"(?:^|/)incident-card(?:[-.]|$)", str(article.get(k) or ""), re.I)
               for k in ("image_url", "img", "og_image", "twitter_image")) or article.get("image_status") == INCIDENT_STATUS

def replace_stale_card(article: dict[str, Any], root=None) -> bool:
    """Remove old red cards from stories that fail the allowlist, without network calls."""
    if not has_incident_card(article) or wants_incident_card(article):
        return False
    from pathlib import Path
    import nhs_image_rule
    if nhs_image_rule.wants_infirmary_photo(article):
        nhs_image_rule.apply_infirmary_photo(article)
    else:
        from image_hierarchy import set_place_card
        set_place_card(article, root or Path(__file__).resolve().parents[1])
    for key in ("og_image", "twitter_image", "image_placeholder_reason", "image_width", "image_height",
                "image_license_url", "image_match_score", "image_match_title", "commons_validated_for"):
        article.pop(key, None)
    return True

def apply_incident_card(article: dict[str, Any]) -> dict[str, Any]:
    """Point the story at the red Incident card, only when eligible."""
    if not wants_incident_card(article):
        replace_stale_card(article)
        return article
    article["image_url"] = INCIDENT_CARD
    article["img"] = INCIDENT_CARD
    article["image_alt"] = INCIDENT_ALT
    article["image_credit"] = "Rochdale Daily"
    article["image_credit_url"] = "https://rochdaledaily.co.uk/"
    article["image_status"] = INCIDENT_STATUS
    article["image_backfill_method"] = INCIDENT_STATUS
    article["source_image_reuse_status"] = "cards-only"
    article["image_placeholder_reason"] = "Incident rule: Incident card"
    for key in ("image_match_title", "image_match_score", "commons_validated_for",
                "source_image_candidate_url", "image_source_url", "image_width", "image_height"):
        article.pop(key, None)
    return article


def apply_incident_category(article: dict[str, Any]) -> dict[str, Any]:
    article["category"] = INCIDENT_CATEGORY
    article["types"] = [INCIDENT_CATEGORY]
    return article


def enforce(article: dict[str, Any]) -> bool:
    """The "emergency" rule: Community and the card. Returns True when applied."""
    if not is_incident(article):
        return False
    apply_incident_category(article)
    apply_incident_card(article)
    return True


def apply_card_if_wanted(article: dict[str, Any]) -> dict[str, Any]:
    """Card only, section untouched. Call after the category is final."""
    if wants_incident_card(article):
        apply_incident_card(article)
    else:
        replace_stale_card(article)
    return article
