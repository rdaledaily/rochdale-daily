"""Validator checks for section/ward advert targeting (1 Dec 2026).

A misspelt section or ward never errors in the browser: the advert just never
appears, so the advertiser pays for nothing. These must fail CI instead.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_data_files as cdf  # noqa: E402


def run(placements):
    cdf.problems.clear()
    cdf.check_advert_targeting("adverts.json", placements)
    return list(cdf.problems)


BASE = {"image": "/a.png", "url": "https://x.example", "start": "2027-01-01", "end": "2027-01-31"}


def ad(**kw):
    return {**BASE, **kw}


def test_valid_targets_pass():
    assert run([
        ad(id="sport", slot="article-leaderboard", sections=["sport"], label="Sport sponsored by Acme"),
        ad(id="heywood", slot="article-ward", wards=["North Heywood"]),
        ad(id="ros", slot="article-leaderboard"),
    ]) == []


def test_unknown_section_fails():
    assert any("unknown section" in p for p in run([ad(id="a", slot="article-mrec", sections=["footy"])]))


def test_unknown_ward_fails():
    assert any("unknown ward" in p for p in run([ad(id="a", slot="article-ward", wards=["Heywood North"])]))


def test_ward_slot_needs_wards():
    assert any("only appears for a ward advert" in p for p in run([ad(id="a", slot="article-ward")]))


def test_homepage_slot_cannot_be_targeted():
    assert any("cannot be targeted" in p for p in run([ad(id="a", slot="home-billboard", sections=["sport"])]))


def test_exclusive_double_booking_fails():
    problems = run([
        ad(id="a", slot="article-leaderboard", sections=["sport"], exclusive=True),
        ad(id="b", slot="article-leaderboard", sections=["sport"], start="2027-01-15", end="2027-02-14"),
    ])
    assert any("double booking" in p for p in problems)


def test_exclusive_back_to_back_months_pass():
    assert run([
        ad(id="a", slot="article-leaderboard", sections=["sport"], exclusive=True),
        ad(id="b", slot="article-leaderboard", sections=["sport"], exclusive=True, start="2027-02-01", end="2027-02-28"),
    ]) == []


def test_long_label_fails():
    assert any('"label"' in p for p in run([ad(id="a", slot="article-mrec", sections=["sport"], label="x" * 61)]))
