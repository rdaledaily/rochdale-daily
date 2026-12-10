"""8 Dec 2026: a rewrite of a sentencing story said the offender's "name has not
been disclosed due to legal reasons" when every source named him (Lewis White,
19), and invented a police appeal for information. The core-fact check passed
it. These tests pin both claims as source-fidelity failures."""
from source_fidelity import fidelity_issues, unsupported_appeal, unsupported_withheld_identity

SOURCE = (
    "Lewis White, 19, of no fixed address, was sentenced to a total of 56 months "
    "detention for assault occasioning actual bodily harm. Inspector Chris Eardley said: "
    "\"I'd like to thank the victim for their courage.\""
)
BAD = (
    "A teenager has been sentenced. The teenager, whose name has not been disclosed "
    "due to legal reasons, also admitted driving offences. The police have encouraged "
    "anyone with information about similar incidents to come forward."
)


def test_invented_anonymity_fails():
    assert unsupported_withheld_identity(BAD, SOURCE)
    assert any("withheld or legally protected" in i for i in fidelity_issues(BAD, SOURCE))


def test_invented_appeal_fails():
    assert unsupported_appeal(BAD, SOURCE)
    assert any("appeal for information" in i for i in fidelity_issues(BAD, SOURCE))


def test_real_restriction_in_source_is_allowed():
    src = "A 16-year-old boy, who cannot be named for legal reasons, was sentenced."
    draft = "A 16-year-old boy, who cannot be named for legal reasons, was sentenced."
    assert not unsupported_withheld_identity(draft, src)


def test_real_appeal_in_source_is_allowed():
    src = "Police are appealing for witnesses. Anyone with information should call 101."
    draft = "Police are appealing for witnesses to come forward."
    assert not unsupported_appeal(draft, src)


def test_service_line_is_not_an_appeal():
    draft = ("Lewis White was jailed. Anyone with information can find Greater Manchester "
             "Police and Crimestoppers contact details at the end of this article.")
    assert not unsupported_appeal(draft, SOURCE)

# 10 Dec 2026: "Suspect named after burglary at elderly woman's home in Rochdale"
# published without the name. The source named John Hyland, 31, of Moor Street,
# Heywood, charged with two counts of burglary and remanded. The rewrite said he
# "has not been publicly identified". Editor: keep officially named suspects in.
from source_fidelity import named_defendants, omission_issues
from core_fact_backstop import check

HYLAND_SOURCE = (
    "A man has been charged in connection with a burglary at an elderly woman's home "
    "in Rochdale. The 91-year-old was asleep when two suspects broke in and stole "
    "almost £900 in cash and jewellery. John Hyland, of Moor Street, Heywood, has "
    "since been charged. The 31-year-old has been charged with two counts of burglary "
    "of a dwelling. He has been remanded into custody."
)
HYLAND_BAD = (
    "Suspect named after burglary at elderly woman's home in Rochdale. A suspect has "
    "been named following a burglary. The suspect, who has not been publicly "
    "identified, is accused of entering the victim's home. The suspect is expected "
    "to face legal proceedings in the coming days."
)
HYLAND_GOOD = (
    "Heywood man charged after burglary at 91-year-old's Rochdale home. John Hyland, "
    "31, of Moor Street, Heywood, has been charged with two counts of burglary of a "
    "dwelling and remanded in custody."
)


def test_invented_not_identified_fails():
    assert unsupported_withheld_identity(HYLAND_BAD, HYLAND_SOURCE)
    assert any("withheld or legally protected" in i for i in fidelity_issues(HYLAND_BAD, HYLAND_SOURCE))


def test_dropped_name_and_charge_flagged():
    assert named_defendants(HYLAND_SOURCE) == ["John Hyland"]
    issues = omission_issues(HYLAND_BAD, HYLAND_SOURCE)
    assert any("John Hyland" in i for i in issues)
    assert any("has been charged" in i for i in issues)


def test_named_draft_passes():
    assert not omission_issues(HYLAND_GOOD, HYLAND_SOURCE)
    assert not unsupported_withheld_identity(HYLAND_GOOD, HYLAND_SOURCE)


def test_youth_or_restriction_never_forces_a_name():
    src = "A 16-year-old boy, who cannot be named for legal reasons, was charged with burglary."
    assert named_defendants(src) == []
    src2 = "Tom Smith, 15, of Rochdale, was charged with theft."
    assert named_defendants(src2) == []


def test_officer_and_place_are_not_defendants():
    src = ("Detective Inspector Jane Moss, of Rochdale CID, said the man was charged. "
           "Greater Manchester Police, of Rochdale, confirmed it.")
    assert "Greater Manchester Police" not in named_defendants(src)
    assert not any(n.startswith("Detective") for n in named_defendants(src))


def test_quoted_officer_is_not_a_defendant():
    src = ("Haider Ali was jailed for 10 years. PC Joe Cooke, of GMP's Rochdale "
           "Challenger Unit, said the gang caused misery.")
    assert named_defendants(src) == []


def test_backstop_ignores_unresolvable_google_wrapper():
    gn = "https://news.google.com/rss/articles/abc"
    men = "https://www.manchestereveningnews.co.uk/news/x-1"
    row = {"title": "Man charged after burglary at elderly woman's home in Rochdale",
           "source_url": men, "source_urls": [men, gn], "content_html": "<p>" + HYLAND_GOOD + "</p>"}
    verdict = check(row, {men: HYLAND_SOURCE}, {gn: "capture failed"})
    assert verdict["status"] == "passed", verdict


if __name__ == "__main__":
    failures = []
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok   {name}")
            except AssertionError as exc:
                failures.append(name)
                print(f"FAIL {name}: {exc}")
    if failures:
        raise SystemExit(f"{len(failures)} withheld-identity/appeal test(s) failed")
    print("withheld-identity and invented-appeal checks passed")
