"""NHS stories show Rochdale Infirmary (editor, 29 Nov 2026).

"Make sure all NHS stories use Rochdale Infirmary." Any story whose HEADLINE
is about the NHS - the NHS itself, the Northern Care Alliance, Rochdale
Infirmary, Pennine Care, A&E, urgent treatment centres, hospital trusts, GPs -
carries the library photo of the Infirmary's main entrance, whatever image an
earlier tier picked.

Measured 29 Nov 2026 before building: 10 live health stories had an NHS term
in the headline, on six different images (a beige place card, a Geograph town
photo, a Commons photo of the Black Box office tower captioned as the
Infirmary, two medical_treatment.jpg, a stock "get together" photo).

Deliberately left alone:
  - the red Incident card (incident_rule.py) - the editor's blanket rule
    outranks every other image rule, and "taken to hospital" stories are
    incidents, not NHS stories;
  - crime, court and police stories (police photo rule);
  - business, sport, events, traffic and transport stories that only name a
    hospital as a landmark ("New Starbucks opens near Rochdale Infirmary");
  - job adverts;
  - the editor's own supplied photo of the actual story (*-supplied.* files).

Hooked in exactly where incident_rule is: frontpage_pipeline (live feed),
ensure_article_images / image_hierarchy (backfill lanes), generate_pages
(rendered page) and apply_nhs_image_rule (archive records and built pages).
"""
from __future__ import annotations

import html
import re
from typing import Any

INFIRMARY_PHOTO = "assets/img/cards/taken_to_hospital.jpg"
INFIRMARY_ALT = "File photo: the main entrance of Rochdale Infirmary"
INFIRMARY_STATUS = "nhs-infirmary-photo"

NHS_HEADLINE_RE = re.compile(
    r"\b(?:NHS|Northern Care Alliance|Rochdale Infirmary|Pennine Care|hospital trusts?|"
    r"urgent treatment centres?|GP practices?|GP surger(?:y|ies)|GPs?)\b|\bA&E\b|\bA and E\b",
    re.IGNORECASE,
)
NOT_NHS_CATEGORIES = {"crime", "courts", "business", "sport", "events", "traffic", "transport"}
# The hospital as a landmark, not the subject ("opens near Rochdale Infirmary").
LANDMARK_RE = re.compile(r"\bnear (?:the )?(?:Rochdale Infirmary|hospital)\b", re.IGNORECASE)
JOB_RE = re.compile(r"\b(?:jobs?|vacanc\w*|salaried|recruit\w*|hiring|jobs24)\b", re.IGNORECASE)


def _plain(value: Any) -> str:
    text = re.sub(r"<[^>]+>", " ", str(value or ""))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _has_supplied_photo(article: dict[str, Any]) -> bool:
    current = str(article.get("image_url") or article.get("img") or "")
    return "-supplied." in current.rsplit("/", 1)[-1]


def wants_infirmary_photo(article: Any) -> bool:
    if not isinstance(article, dict):
        return False
    title = _plain(article.get("title"))
    if not NHS_HEADLINE_RE.search(title) or JOB_RE.search(title) or LANDMARK_RE.search(title):
        return False
    category = str(article.get("category") or "").casefold()
    if category in NOT_NHS_CATEGORIES or (not category and article.get("police_matter")):
        return False
    import incident_rule
    if incident_rule.wants_incident_card(article):
        return False
    return not _has_supplied_photo(article)


def apply_infirmary_photo(article: dict[str, Any]) -> dict[str, Any]:
    """Point the story at the Infirmary photo. Idempotent."""
    article["image_url"] = INFIRMARY_PHOTO
    article["img"] = INFIRMARY_PHOTO
    article["image_alt"] = INFIRMARY_ALT
    article["image_credit"] = "Rochdale Daily"
    article["image_credit_url"] = "https://rochdaledaily.co.uk/"
    article["image_status"] = INFIRMARY_STATUS
    article["image_backfill_method"] = INFIRMARY_STATUS
    article["source_image_reuse_status"] = "cards-only"
    for key in ("image_match_title", "image_match_score", "commons_validated_for", "image_license_url",
                "source_image_candidate_url", "image_source_url", "image_width", "image_height",
                "image_placeholder_reason"):
        article.pop(key, None)
    return article


def apply_if_wanted(article: Any) -> Any:
    if wants_infirmary_photo(article):
        apply_infirmary_photo(article)
    return article
