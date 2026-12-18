"""Image credits for our own cards never link our own homepage.

Run: python scraper/test_self_credit_links.py   (or pytest)
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import self_credit_links as scl  # noqa: E402


def test_own_site_url():
    for url in ("https://rochdaledaily.co.uk/", "https://rochdaledaily.co.uk",
                "http://www.rochdaledaily.co.uk/", "//rochdaledaily.co.uk/", "/"):
        assert scl.is_own_site_url(url), url
    for url in ("", None, "https://rochdaledaily.co.uk/articles/x",
                "https://www.geograph.org.uk/photo/1", "https://rochdaleafc.co.uk/",
                "https://rochdaledaily.co.uk.evil.com/", "https://rochdaledaily.co.uk/?q=1"):
        assert not scl.is_own_site_url(url), url


def test_live_form_removed():
    page = ('<figure><img src="a.jpg"><figcaption>Rochdale Daily '
            '<a href="https://rochdaledaily.co.uk/" rel="noopener noreferrer">Image source</a>'
            '</figcaption></figure>')
    out, n = scl.clean_html(page)
    assert n == 1
    assert "<figcaption>Rochdale Daily</figcaption>" in out


def test_named_link_unwrapped():
    page = ('<figcaption class="article-image-credit">Image: '
            '<a href="https://rochdaledaily.co.uk/" target="_blank">Rochdale Daily</a></figcaption>')
    out, n = scl.clean_html(page)
    assert n == 1
    assert out == '<figcaption class="article-image-credit">Image: Rochdale Daily</figcaption>'


def test_other_credits_and_links_untouched():
    page = ('<figcaption>Adrian Taylor / Geograph (CC BY-SA 2.0) '
            '<a href="https://www.geograph.org.uk/photo/7295510">Image source</a></figcaption>'
            '<nav><a href="https://rochdaledaily.co.uk/">News</a></nav>')
    out, n = scl.clean_html(page)
    assert n == 0 and out == page


def test_sweep_fix_and_check():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "articles").mkdir()
        f = root / "articles" / "x.html"
        f.write_text('<figcaption>Rochdale Daily <a href="/">Image source</a></figcaption>', encoding="utf-8")
        assert scl.sweep(root) == {"articles/x.html": 1}
        scl.sweep(root, fix=True)
        assert scl.sweep(root) == {}
        assert f.read_text(encoding="utf-8") == "<figcaption>Rochdale Daily</figcaption>"


def test_renderers_never_link_own_credit():
    import generate_pages
    html = generate_pages.hero_image_markup(
        {"title": "T", "image_credit": "Rochdale Daily", "image_credit_url": "https://rochdaledaily.co.uk/"},
        "/assets/img/og/police-card-1200x675.jpg")
    assert 'href="https://rochdaledaily.co.uk/"' not in html
    assert "Rochdale Daily" in html
    src = (HERE / "archive_quality.py").read_text(encoding="utf-8")
    assert "not is_own_site_url(row['image_credit_url'])" in src


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
