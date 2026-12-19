from __future__ import annotations

import scrub_personal_name as scrub


def main() -> int:
    # A stand-in name: the real one is only ever stored as a hash.
    scrub.PRIVATE_NAME_HASHES = {scrub._hash("jane testperson"), scrub._hash("jane q testperson")}
    payload = {
        "title": "A person named Jane Testperson attends a public meeting",
        "body": "Jane Testperson spoke at the meeting and is part of the reported facts.",
        "byline": "Jane Testperson",
        "nested": {
            "author_name": "By Jane Q Testperson, Newsdesk",
            "image_credit": "Jane Testperson Photography",
        },
    }
    cleaned, changes = scrub._clean_metadata(payload)
    assert changes == 2, changes
    assert cleaned["byline"] == "Rochdale Daily"
    assert cleaned["nested"]["author_name"] == "By Rochdale Daily, Newsdesk"
    # Journalism and unrelated credits are never silently rewritten.
    assert cleaned["title"] == payload["title"]
    assert cleaned["body"] == payload["body"]
    assert cleaned["nested"]["image_credit"] == payload["nested"]["image_credit"]
    assert not scrub._contains_private_metadata(cleaned)
    print("Scoped privacy scrub checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
