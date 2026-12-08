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
