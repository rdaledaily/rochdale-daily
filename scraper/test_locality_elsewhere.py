"""Stories from other towns are not Rochdale news because they say "Rochdale".

19 Dec 2026: fourteen stories were live that happened elsewhere. The word
"Rochdale" got them through as a street name (the Marble Arch pub on
Rochdale Road, Manchester; roadworks on Rochdale Road in Royton; a crash on
Rochdale Road in Ripponden), as the canal's name (Todmorden; Lock 80 in
Manchester), or as one district in a list ("launched across Bury, Bolton
and Rochdale"). Three more came in as MEN MyRochdale newsletter stories
headlined in Bolton, Trafford and Hyde with no borough angle at all.

Each case below is the live story's own headline and wording. The stories
that must keep passing are live borough stories that look similar.

Run: PYTHONPATH=scraper python scraper/test_locality_elsewhere.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import scraper as core  # noqa: E402
from locality_rules import headline_places_story_elsewhere, is_local  # noqa: E402

FAILURES = []


def check(condition, message):
    if not condition:
        FAILURES.append(message)


def story(title, body, source_name="BBC Manchester", source_url="https://www.bbc.co.uk/news/articles/x", **extra):
    article = {
        "title": title,
        "excerpt": body.split(". ")[0],
        "content_html": f"<p>{body}</p>",
        "source_name": source_name,
        "source_url": source_url,
        "area": "rochdale",
        "category": "news",
    }
    article.update(extra)
    return article


MUST_FAIL = {
    "Marble Arch, Rochdale Road, Manchester": story(
        "Historic Marble Arch pub faces uncertainty as 17-storey tower approved next door",
        "Plans for a 17-storey tower block next to the Grade II-listed Marble Arch pub in Manchester have been approved. "
        "The future of the historic Marble Arch pub on Rochdale Road is in jeopardy.",
        locality_evidence=["Rochdale"],
    ),
    "Roadworks on Rochdale Road in Royton": story(
        "Transport for Greater Manchester apologises for prolonged roadworks in Royton",
        "Transport for Greater Manchester (TfGM) has apologised for ongoing roadworks on Rochdale Road in Royton, Oldham, "
        "which have been in place since May 2026.",
        locality_evidence=["Rochdale"],
    ),
    "Crash on Rochdale Road in Ripponden": story(
        "18-year-old Amelia Khan dies after serious crash in Ripponden",
        "Amelia Khan, 18, died three weeks after suffering life-threatening injuries in a crash on Rochdale Road in "
        "Ripponden, Calderdale. West Yorkshire Police are investigating.",
        source_name="Facebook", source_url="https://www.facebook.com/x", locality_evidence=["Rochdale"],
    ),
    "Rochdale Canal at Todmorden": story(
        "Photographer captures tranquil views of the Rochdale Canal at Todmorden",
        "A photographer has captured still winter views along the Rochdale Canal at Todmorden.",
        source_name="ePHOTOzine", source_url="https://www.ephotozine.com/x", locality_evidence=["Rochdale"],
    ),
    "Lock 80 on the Rochdale Canal in Manchester": story(
        "New handmade lock gates installed at Rochdale Canal in Manchester",
        "New handmade oak gates have been craned into place at Lock 80 on the Rochdale Canal.",
    ),
    "Bus stop on Rochdale Road": story(
        "Route 114 bus loses Rochdale Road stop until further notice",
        "Transport for Greater Manchester (TfGM) has announced that the 114 bus route will not serve the Rochdale Road "
        "stop until further notice due to building works near Chapel Street.",
        source_name="Secret Manchester", source_url="https://secretmanchester.com/x",
    ),
    "HSOCU raid in Bolton, Rochdale only in a district list": story(
        "High Street Organised Crime Unit conducts operation in Bolton",
        "The High Street Organised Crime Unit (HSOCU) conducted a significant operation on Belmont Road in Bolton, "
        "targeting organised crime linked to cash-intensive businesses.",
        source_name="Greater Manchester Police", source_url="https://gmp-newsroom.prgloo.com/news/x",
        locality_evidence=["Rochdale"],
    ),
    "Newsletter story: Trafford countryside": story(
        "2,500-home development proposed for Trafford countryside",
        "Plans for 2,500 homes on green belt land in Trafford have been put forward.",
        source_name="Manchester Evening News", source_url="https://www.manchestereveningnews.co.uk/x",
        must_cover_source="MEN MyRochdale newsletter",
    ),
    "Newsletter story: loan shark in Bolton": story(
        "Loan shark arrested in Bolton during police operation",
        "A suspected loan shark was arrested in Bolton during a police operation.",
        source_name="Manchester Evening News", source_url="https://www.manchestereveningnews.co.uk/x",
        must_cover_source="MEN MyRochdale newsletter",
    ),
    "Newsletter story: panto at the Trafford Centre": story(
        "Jason Manford and Ben Nickless to return for 2027 panto at Trafford Centre",
        "Jason Manford and Ben Nickless will return for next year's pantomime at the Trafford Centre.",
        source_name="Manchester Evening News", source_url="https://www.manchestereveningnews.co.uk/x",
        must_cover_source="MEN MyRochdale newsletter", locality_evidence=["Rochdale"],
    ),
    "Newsletter story: care home in Hyde": story(
        "Charnley House care home in Hyde faces CQC scrutiny after resident's death",
        "The CQC's review revealed that residents at Charnley House did not always receive safe care.",
        source_name="Manchester Evening News", source_url="https://www.manchestereveningnews.co.uk/x",
        must_cover_source="MEN MyRochdale newsletter",
    ),
    "Octagon Theatre in Bolton": story(
        "New production of Romeo and Juliet to open at Octagon Theatre in Bolton",
        "A new production of Romeo and Juliet will open at the Octagon Theatre next month.",
        source_name="InYourArea", source_url="https://www.inyourarea.co.uk/x", locality_evidence=["Rochdale"],
    ),
}

MUST_PASS = {
    "Edgar Wood house on Rochdale Road, Middleton": story(
        "Historic house on Rochdale Road to be split into two homes after renovations",
        "A historic home on Rochdale Road, designed by architect Edgar Wood, will be split into two separate residences.",
        source_name="Rochdale Times", source_url="https://www.rochdaletimes.co.uk/decision-on-plan-to-split-historic-house-in-two/",
        locality_evidence=["Rochdale", "Middleton"],
    ),
    "Body in the Rochdale canal near the town centre": story(
        "Body discovered in Rochdale canal prompts police investigation",
        "A man's body was discovered in the Rochdale canal. The body was located near the town centre.",
        source_name="About Manchester", source_url="https://aboutmanchester.co.uk/x", locality_evidence=["Rochdale"],
    ),
    "Greater Manchester mayoral election (district list)": story(
        "Could Greater Manchester elect its first woman mayor?",
        "The mayor is responsible for decisions that affect millions of residents across Rochdale, Manchester, "
        "Salford, Bolton, Bury, Oldham, Stockport, Tameside, Trafford and Wigan.",
        source_name="Greater Manchester Combined Authority", source_url="https://www.greatermanchester-ca.gov.uk/x",
    ),
    "Rochdale person in another town": story(
        "Rochdale man jailed after Bolton burglary",
        "A Rochdale man has been jailed for a burglary in Bolton.",
        source_name="Manchester Evening News", source_url="https://www.manchestereveningnews.co.uk/x",
    ),
    "Dale away at Bolton": story(
        "Dale held to a draw at Bolton",
        "Rochdale AFC were held to a 1-1 draw at Bolton Wanderers on Saturday.",
        source_name="Manchester Evening News", source_url="https://www.manchestereveningnews.co.uk/x",
    ),
    "Heywood road address": story(
        "Lorry fire closes road in Heywood",
        "Firefighters were called to a lorry fire on Rochdale Road, Heywood.",
        source_name="Manchester Evening News", source_url="https://www.manchestereveningnews.co.uk/x",
    ),
    "Greater Manchester-wide newsletter story": story(
        "More than 280 arrested for drink and drug driving in Greater Manchester",
        "Police across Greater Manchester arrested more than 280 people during the campaign.",
        source_name="Manchester Evening News", source_url="https://www.manchestereveningnews.co.uk/x",
        must_cover_source="MEN MyRochdale newsletter",
    ),
}

for name, article in MUST_FAIL.items():
    check(not core.article_passes_locality(article), f"should be rejected as not Rochdale: {name}")
for name, article in MUST_PASS.items():
    check(core.article_passes_locality(article), f"should stay as a borough story: {name}")

check(headline_places_story_elsewhere("Loan shark arrested in Bolton during police operation") == "bolton", "Bolton headline")
check(headline_places_story_elsewhere("Rochdale man jailed after Bolton burglary") == "", "borough headline")
check(headline_places_story_elsewhere("More than 280 arrested in Greater Manchester") == "", "Greater Manchester is not elsewhere")

# Early stages: a Rochdale Road or district-list mention alone is not local.
check(not is_local("Roadworks on Rochdale Road in Royton, Oldham.", "BBC Manchester"), "Rochdale Road alone")
check(is_local("A crash on Rochdale Road, Middleton.", "Manchester Evening News",
               "https://www.manchestereveningnews.co.uk/x"), "Rochdale Road, Middleton")

# Source evidence never records "Rochdale" from a road name or district list.
from types import SimpleNamespace  # noqa: E402
hsocu = SimpleNamespace(
    source_title="High Street Organised Crime Unit sees its second day of action in Bolton",
    source_summary="", event_location="",
    source_body_excerpt="The unit was recently launched across three Greater Manchester districts - Bury, Bolton and "
                        "Rochdale - to crack down on criminality. Officers visited premises on Rochdale Road.",
)
check("Rochdale" not in core.source_locality_evidence(hsocu), "HSOCU source evidence")

if FAILURES:
    print("FAILED:")
    for failure in FAILURES:
        print(" -", failure)
    sys.exit(1)
print(f"Elsewhere-story locality tests passed ({len(MUST_FAIL)} rejected, {len(MUST_PASS)} kept).")
