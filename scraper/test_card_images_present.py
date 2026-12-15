"""A card image still named by a served page must not be deleted (15 Dec 2026, PR #283)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_data_files as cdf  # noqa: E402


def _site(tmp: Path, keep_image: bool) -> Path:
    cards = tmp / "assets" / "img" / "cards"
    cards.mkdir(parents=True)
    (cards / "kept.jpg").write_bytes(b"x")
    if keep_image:
        (cards / "author-supplied.png").write_bytes(b"x")
    (tmp / "articles").mkdir()
    (tmp / "articles.json").write_text(
        '[{"image_url": "assets/img/cards/author-supplied.png"}]', encoding="utf-8")
    (tmp / "articles" / "other.html").write_text(
        '<img src="/assets/img/cards/author-supplied.png?v=2"><img src="https://rochdaledaily.co.uk/assets/img/cards/kept.jpg">',
        encoding="utf-8")
    return tmp


def test_deleted_image_still_served_is_reported(tmp_path):
    missing = cdf.missing_card_images(_site(tmp_path, keep_image=False))
    assert list(missing) == ["assets/img/cards/author-supplied.png"]
    assert sorted(missing["assets/img/cards/author-supplied.png"]) == ["articles.json", "articles/other.html"]


def test_present_images_pass(tmp_path):
    assert cdf.missing_card_images(_site(tmp_path, keep_image=True)) == {}


def test_url_encoded_names_resolve(tmp_path):
    cards = tmp_path / "assets" / "img" / "cards"
    cards.mkdir(parents=True)
    (cards / "town hall.jpg").write_bytes(b"x")
    (tmp_path / "rss.xml").write_text("<url>assets/img/cards/town%20hall.jpg</url>", encoding="utf-8")
    assert cdf.missing_card_images(tmp_path) == {}
