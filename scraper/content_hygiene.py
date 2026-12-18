from __future__ import annotations

# This module is also the permanent publishing guard against visible model artefacts.
import argparse
import html
import json
import re
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Every string field here can be rendered as reader-facing article copy or
# metadata. Detection and cleaning deliberately share this exact field set so a
# --fix run cannot leave a visible emoji behind and then fail verification on it.
PUBLIC_TEXT_FIELDS = {
    "title", "body", "content", "content_html", "excerpt", "summary",
    "description", "social_context_note", "legal_disclaimer", "right_to_reply",
    "byline", "author", "kicker", "strapline",
    "image_credit", "image_alt", "image_caption", "image_label",
    "source_name", "source_label", "source_note",
}
URL_FIELDS = {
    "source_url", "image_credit_url", "image_url", "url",
}

CITATION_PATTERNS = [
    re.compile(r"\s*\[oai_citation:[^\]]+\]\([^)]*\)", re.I),
    re.compile(r"\s*\[oaicite[^\]]*\]\([^)]*\)", re.I),
    re.compile(r"\s*::contentReference\[[^\]]*\]", re.I),
    re.compile(r"\s*(?:cite|filecite|oaicite)[^]*", re.I),
    re.compile(r"\s*【[^】]*(?:turn\d+|source|citation)[^】]*】", re.I),
    re.compile(r"\s*\[(?:turn\d+\w*\d*|source\s*\d+|citation\s*\d+)\]", re.I),
]

EMOJI_RE = re.compile(
    "["
    "\U0001F1E6-\U0001F1FF"
    "\U0001F300-\U0001FAFF"
    "\u2600-\u27BF"
    "]",
    re.UNICODE,
)
EMOJI_COMPONENT_RE = re.compile(r"[\U0001F3FB-\U0001F3FF\uFE0F\u200D\u20E3]", re.UNICODE)

MODEL_LINK = re.compile(
    r"\s*\[[^\]]*\]\((https?://[^)]*(?:utm_source=chatgpt\.com|chatgpt\.com|openai\.com)[^)]*)\)",
    re.I,
)
MODEL_ANCHOR = re.compile(
    r"\s*<a\b[^>]*href=[\"'][^\"']*(?:utm_source=chatgpt\.com|chatgpt\.com|openai\.com)[^\"']*[\"'][^>]*>.*?</a>",
    re.I | re.S,
)

BAD_SENTENCES = re.compile(
    r"(?:^|(?<=[.!?]))\s*(?:"
    r"as an ai(?: language model)?\b(?!-)[^.!?]*[.!?]|"
    r"here (?:is|are) (?:the|your) (?:article|rewrite|json)[^.!?]*[.!?]|"
    r"the source item is titled[^.!?]*[.!?]|"
    r"the update was published by[^.!?]*[.!?]|"
    r"this automated brief[^.!?]*[.!?]|"
    r"readers can use the source link[^.!?]*[.!?]|"
    r"further confirmed information will be added[^.!?]*[.!?]|"
    r"the article remains open to correction[^.!?]*[.!?]|"
    r"this article was generated[^.!?]*[.!?]|"
    r"i (?:cannot|can't) (?:verify|confirm|access|browse)[^.!?]*[.!?]"
    r")",
    re.I,
)

DETECTORS = [
    re.compile(r"oai_citation|oaicite|contentReference|(?:cite|filecite)|utm_source=chatgpt\.com", re.I),
    # "as an AI-enabled attack" is reporting, not a model disclaimer (30 Nov 2026).
    re.compile(r"as an ai(?: language model)?\b(?!-)|this automated brief|the source item is titled|readers can use the source link", re.I),
    EMOJI_RE,
    EMOJI_COMPONENT_RE,
]


# A URL ends before trailing sentence punctuation ('...?id=3&utm_campaign=z.'
# keeps its full stop).
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s\"'<>()]+?(?=[.,;:!?]*(?:[\s\"'<>()]|$))", re.I)
_TRACKING_PARAM_RE = re.compile(r"utm_(?:source|medium|campaign|term|content)(?:=|$)", re.I)


def _strip_tracking_from_url(url: str) -> str:
    """Drop utm_* parameters from one URL and rebuild the query: the '?'
    stays while any parameter remains, the separators keep their written
    form ('&' or '&amp;' inside an HTML attribute), and every other
    parameter and the #fragment are left exactly as written. 8 Nov 2026
    review: removing 'utm_medium=email' with its leading '?' turned
    '/story?utm_medium=email&id=7' into '/story&id=7'."""
    if "?" not in url:
        return url
    base, rest = url.split("?", 1)
    query, hash_mark, fragment = rest.partition("#")
    pieces = re.split(r"(&amp;|&)", query)
    params, separators = pieces[0::2], pieces[1::2]
    kept: list[str] = []
    sep = separators[0] if separators else "&"
    for param in params:
        if param and not _TRACKING_PARAM_RE.match(param):
            kept.append(param)
    rebuilt = base + ("?" + sep.join(kept) if kept else "")
    return rebuilt + (hash_mark + fragment if hash_mark else "")


def strip_tracking_params(text: str) -> str:
    """Remove utm_* tracking parameters from every URL in text or markup."""
    return _URL_IN_TEXT_RE.sub(lambda m: _strip_tracking_from_url(m.group(0)), str(text or ""))


def clean_url(value: str) -> str:
    if not value.startswith(("http://", "https://")):
        return value
    try:
        parts = urlsplit(value)
        query = [
            (key, item)
            for key, item in parse_qsl(parts.query, keep_blank_values=True)
            if key.casefold() not in {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content"}
        ]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
    except ValueError:
        return value


def _clean_text_once(value: str) -> str:
    """Run one hygiene transformation pass without trimming the outer string.

    Some source material arrives HTML-encoded more than once (for example
    ``&amp;amp;`` or an encoded emoji entity). A single pass can therefore reveal
    something that only the *next* pass knows how to remove. Keeping the pass
    itself small lets :func:`clean_text` converge the whole transformation to a
    fixed point instead of making the publisher depend on running --fix twice.
    """
    text = html.unescape(value)
    text = MODEL_ANCHOR.sub("", text)
    text = MODEL_LINK.sub("", text)
    for pattern in CITATION_PATTERNS:
        text = pattern.sub("", text)
    text = BAD_SENTENCES.sub(" ", text)
    text = EMOJI_RE.sub("", text)
    text = EMOJI_COMPONENT_RE.sub("", text)
    text = strip_tracking_params(text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    text = re.sub(r"(?:<p>\s*</p>)+", "", text, flags=re.I)
    text = re.sub(r"\n[ \t]+", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text


def clean_text(value: str) -> str:
    """Return fully-normalised reader-facing text in one idempotent call.

    The cleaner deliberately converges instead of assuming source text has only
    one encoding layer. Eight passes is far beyond legitimate nested encoding
    seen in the archive, while still providing a hard bound for malformed
    input. A second call to ``clean_text`` must therefore be a no-op.
    """
    text = value
    for _ in range(8):
        cleaned = _clean_text_once(text)
        if cleaned == text:
            break
        text = cleaned
    return text.strip() if value.strip() else text


# Never cleaned: markup, and the blocks whose contents are code or drawing
# data rather than reader text. 7 Nov 2026: cleaning a whole page removed the
# space in '.401 0 .955' inside the Facebook icon's path data (and Bluesky's),
# so every share row showed broken icons; the same rule also reached CSS
# selectors and inline scripts.
_PROTECTED_HTML_RE = re.compile(
    r"<(script|style|svg|textarea|pre|code)\b[^>]*>.*?</\1\s*>|<!--.*?-->|<[^>]+>",
    re.I | re.S,
)


def _clean_markup(segment: str, *, prose: bool) -> str:
    """Remove what the verification pass rejects (DETECTORS) from markup,
    without the text rules that break syntax: no unescaping, no whitespace or
    punctuation changes. prose=True (tags, scripts such as JSON-LD) also drops
    AI boilerplate sentences from attribute values and strings; CSS and SVG
    drawing data get only the character-level removals."""
    out = EMOJI_RE.sub("", segment)
    out = EMOJI_COMPONENT_RE.sub("", out)
    out = strip_tracking_params(out)
    for pattern in CITATION_PATTERNS:
        out = pattern.sub("", out)
    if prose:
        out = BAD_SENTENCES.sub(" ", out)
    return out


def clean_html_text(document: str) -> str:
    """Clean an HTML page so the verification pass accepts it, without
    breaking its code.

    Reader text gets the full clean_text rules. Tags, scripts, styles, SVG and
    comments get only the removals the verification pass checks for (emoji,
    AI citation markers, utm tracking, AI boilerplate), never the text rules:
    7 Nov 2026, cleaning whole files removed the space in '.401 0 .955' inside
    the Facebook icon's path data. A link to a chat assistant is removed whole
    first, as before."""
    document = MODEL_ANCHOR.sub("", document)
    out, last = [], 0
    for match in _PROTECTED_HTML_RE.finditer(document):
        out.append(_clean_segment(document[last:match.start()]))
        block = match.group(0)
        tag = (match.group(1) or "").lower()
        out.append(_clean_markup(block, prose=tag not in {"style", "svg"}))
        last = match.end()
    out.append(_clean_segment(document[last:]))
    return "".join(out)


def _clean_segment(text: str) -> str:
    """clean_text on one text node, keeping the whitespace at its edges. The
    edges are measured after decoding entities: '&nbsp;' beside an inline
    element is a space between two words (7 Nov 2026 review:
    '<strong>bus</strong>&nbsp;services' must not become 'busservices')."""
    if not text.strip():
        return text
    decoded = html.unescape(text)
    lead = decoded[:len(decoded) - len(decoded.lstrip())]
    trail = decoded[len(decoded.rstrip()):]
    cleaned = clean_text(text).strip()
    # A text node that unescaped into markup characters is escaped back, so
    # cleaning never creates a tag.
    if "<" in cleaned or ">" in cleaned:
        cleaned = cleaned.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if not cleaned:
        return lead or trail
    return lead + cleaned + trail


def clean_json(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        return {item_key: clean_json(item, item_key) for item_key, item in value.items()}
    if isinstance(value, list):
        return [clean_json(item, key) for item in value]
    if isinstance(value, str):
        if key in URL_FIELDS:
            return clean_url(value)
        if key in PUBLIC_TEXT_FIELDS or key == "":
            return clean_text(value)
    return value


def public_text_findings(value: Any, key: str = "") -> list[str]:
    findings: set[str] = set()
    if isinstance(value, dict):
        for item_key, item in value.items():
            findings.update(public_text_findings(item, item_key))
    elif isinstance(value, list):
        for item in value:
            findings.update(public_text_findings(item, key))
    elif isinstance(value, str) and (key in PUBLIC_TEXT_FIELDS or key in URL_FIELDS or key == ""):
        for pattern in DETECTORS:
            if pattern.search(value):
                findings.add(pattern.pattern)
    return sorted(findings)


def has_public_text_violation(value: Any) -> bool:
    return bool(public_text_findings(value))


def public_paths(root: Path) -> list[Path]:
    paths: set[Path] = set()
    for name in ("manual_articles.json", "articles.json"):
        path = root / name
        if path.exists():
            paths.add(path)
    manual_dir = root / "manual_articles.d"
    if manual_dir.exists():
        paths.update(manual_dir.rglob("*.json"))
    article_dir = root / "articles"
    if article_dir.exists():
        paths.update(article_dir.rglob("*.json"))
        paths.update(article_dir.glob("*.html"))
    return sorted(paths)


def process(path: Path, fix: bool) -> tuple[bool, list[str]]:
    raw = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return False, ["invalid JSON"]
        findings = public_text_findings(payload)
        cleaned = json.dumps(clean_json(payload), ensure_ascii=False, indent=2) + "\n"
    else:
        findings = [pattern.pattern for pattern in DETECTORS if pattern.search(raw)]
        cleaned = clean_html_text(raw)
        if raw.endswith("\n") and not cleaned.endswith("\n"):
            cleaned += "\n"
    changed = cleaned != raw
    if changed and fix:
        path.write_text(cleaned, encoding="utf-8")
    return changed, findings


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fix", action="store_true")
    parser.add_argument("--root", default=".")
    args = parser.parse_args()
    root = Path(args.root)
    changed: list[str] = []
    flagged: list[str] = []
    for path in public_paths(root):
        was_changed, findings = process(path, args.fix)
        relative = str(path.relative_to(root))
        if was_changed:
            changed.append(relative)
        if findings:
            flagged.append(relative)
    # Banned links (gambling, betting, piracy, denied outlets): removed from
    # every public file on --fix, and a hard failure on the check. Imported
    # here so every lane that already runs content_hygiene enforces it.
    import link_ban
    banned = link_ban.sweep(root, fix=args.fix)
    if args.fix and banned:
        banned_left = link_ban.sweep(root, fix=False)
    else:
        banned_left = banned
    # Image credits for our own cards never link the homepage
    # (self_credit_links.py, 18 Dec 2026).
    import self_credit_links
    self_credits = self_credit_links.sweep(root, fix=args.fix)
    self_credits_left = self_credit_links.sweep(root, fix=False) if args.fix else self_credits
    print(json.dumps({"changed": changed, "flagged": flagged,
                      "banned_links_removed": sum(map(len, banned.values())) if args.fix else 0,
                      "banned_links": banned_left,
                      "self_credit_links_removed": sum(self_credits.values()) if args.fix else 0,
                      "self_credit_links": self_credits_left}, indent=2))
    if banned_left or self_credits_left:
        return 1
    if not args.fix and (changed or flagged):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
