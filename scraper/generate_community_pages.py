#!/usr/bin/env python3
"""Build /community/: the Community hub and its three reader features.

  /community/                          the hub, linking everything below
  /community/this-week-in-court        Monday court round-up: every edition
  /community/scaffolding-leaderboard   readers vote on the longest-standing scaffolding
  /community/new-businesses            first-day photos of new shops and businesses

Editor's brief (29 Nov 2026): add all three and make sure none is an orphan,
with Community as the hub. Every page here is linked from the hub, the hub is
in the main navigation, the footer and the XML sitemap, and each feature page
links back to the hub and to its siblings.

The court page lists every "This week in court" edition (slug prefix
this-week-in-court-) found in the live feed and the archive, so each edition
has a permanent static link from a page in the sitemap, not only from the
front page it scrolls off. The editions themselves are composed in
/court-desk and published through the ordinary newsdesk queue.

Scaffolding and new-business entries are reader submissions held in KV and
approved in /community-moderate; these pages render them client-side from
/api/scaffolding and /api/spotted, and each approved entry also has its own
shareable page served by a Pages Function.

Like the guides and the directory, these pages are never articles: they never
reach the front page, newsletter or RSS. They are rebuilt on every run.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from generate_category_pages import FOOTER, SITE, chrome_head, esc, load_css, parse_iso, read_json

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT / "community"
ARTICLES_PATH = ROOT / "articles.json"
ARCHIVE_INDEX_PATH = ROOT / "archive-index.json"
WARD_AREAS_PATH = ROOT / "ward_areas.json"
COURT_PREFIX = "this-week-in-court-"

PAGES = {
    "index": ("community/index.html", f"{SITE}/community/"),
    "court": ("community/this-week-in-court.html", f"{SITE}/community/this-week-in-court"),
    "scaffolding": ("community/scaffolding-leaderboard.html", f"{SITE}/community/scaffolding-leaderboard"),
    "businesses": ("community/new-businesses.html", f"{SITE}/community/new-businesses"),
}
OG_IMAGES = {
    "index": "/assets/img/og/community.jpg",
    "court": "/assets/img/og/community-court.jpg",
    "scaffolding": "/assets/img/og/community-scaffolding.jpg",
    "businesses": "/assets/img/og/community-new-businesses.jpg",
}

COMMUNITY_CSS = (
    ".cm-sub{display:flex;flex-wrap:wrap;gap:4px 18px;margin:0 0 22px;padding:0 0 10px;border-bottom:1px solid var(--line);list-style:none}"
    ".cm-sub a{display:inline-block;min-height:40px;line-height:40px;font-family:var(--font-ui);font-size:13px;font-weight:700;"
    "letter-spacing:.04em;text-transform:uppercase;color:var(--ink);text-decoration:none}"
    ".cm-sub a[aria-current]{color:var(--accent);box-shadow:inset 0 -3px 0 var(--accent)}"
    ".cm-features{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:0;border-top:3px solid var(--ink);margin:0 0 28px}"
    ".cm-feature{padding:18px 20px 20px;border-right:1px solid var(--line);display:flex;flex-direction:column;gap:8px}"
    ".cm-feature:first-child{padding-left:0}.cm-feature:last-child{border-right:0;padding-right:0}"
    ".cm-feature h2{margin:0;font-family:var(--font-display);font-size:24px;line-height:1.15}"
    ".cm-feature h2 a{color:var(--ink);text-decoration:none}.cm-feature h2 a:hover{text-decoration:underline;text-underline-offset:3px}"
    ".cm-feature p{margin:0;color:var(--muted);font-size:15px;line-height:1.5}"
    ".cm-when{font-family:var(--font-ui);font-size:11px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:var(--accent)}"
    ".cm-teaser{list-style:none;margin:6px 0 0;padding:0;font-size:15px}.cm-teaser li{border-top:1px solid var(--line);padding:8px 0}"
    ".cm-teaser a{color:var(--ink);font-weight:600}.cm-teaser span{display:block;color:var(--muted);font-size:13px}"
    ".cm-cta{margin-top:auto;padding-top:8px}.cm-cta a,.cm-btn{display:inline-flex;align-items:center;justify-content:center;min-height:44px;padding:0 16px;"
    "border:1px solid var(--ink);background:var(--ink);color:var(--paper,#fff);font-family:var(--font-ui);font-size:13px;font-weight:700;"
    "letter-spacing:.06em;text-transform:uppercase;text-decoration:none;cursor:pointer}"
    ".cm-btn.ghost{background:transparent;color:var(--ink)}.cm-btn:disabled{opacity:.5;cursor:not-allowed}"
    ".cm-more{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:8px 0 0;padding:0;list-style:none}"
    ".cm-more li{border-top:1px solid var(--line);padding:12px 0}.cm-more a{font-family:var(--font-display);font-size:18px;color:var(--ink);font-weight:700}"
    ".cm-more span{display:block;color:var(--muted);font-size:14px;margin-top:4px}"
    ".cm-note{border-left:4px solid var(--accent);padding:10px 14px;background:var(--card,#fff);margin:18px 0;font-size:15px}"
    ".cm-note p{margin:0 0 6px}.cm-note p:last-child{margin:0}"
    ".cm-board{list-style:none;margin:0;padding:0;counter-reset:rank}"
    ".cm-row{display:grid;grid-template-columns:56px 96px 1fr auto;gap:14px;align-items:center;border-top:1px solid var(--line);padding:14px 0}"
    ".cm-rank{font-family:var(--font-display);font-size:34px;font-weight:700;line-height:1;text-align:center}"
    ".cm-row:nth-child(1) .cm-rank{color:#8c3a25}"
    ".cm-thumb{width:96px;height:72px;object-fit:cover;background:var(--surface-2,#eceae4);display:block}"
    ".cm-thumb.empty{display:flex;align-items:center;justify-content:center;font-size:11px;color:var(--muted);text-align:center}"
    ".cm-row h3{margin:0;font-family:var(--font-display);font-size:20px;line-height:1.2}.cm-row h3 a{color:var(--ink);text-decoration:none}"
    ".cm-row .cm-facts{color:var(--muted);font-size:14px;margin-top:3px}.cm-days{font-weight:700;color:var(--ink)}"
    ".cm-vote{display:flex;flex-direction:column;align-items:flex-end;gap:6px}.cm-votes{font-family:var(--font-ui);font-size:13px;font-weight:700}"
    ".cm-row .cm-msg{grid-column:3/-1;margin:0;font-size:13px;font-weight:700;color:var(--accent)}.cm-row .cm-msg:empty{display:none}"
    ".cm-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:20px}"
    ".cm-biz{display:flex;flex-direction:column;border-top:3px solid var(--ink)}"
    ".cm-biz img{display:block;width:100%;aspect-ratio:4/3;object-fit:cover;background:var(--surface-2,#eceae4)}"
    ".cm-biz h3{margin:10px 0 2px;font-family:var(--font-display);font-size:20px;line-height:1.2}.cm-biz h3 a{color:var(--ink);text-decoration:none}"
    ".cm-biz p{margin:4px 0 0;font-size:15px;line-height:1.5}.cm-biz .cm-facts{color:var(--muted);font-size:13px}"
    ".cm-form{display:grid;gap:14px;max-width:760px;background:var(--card,#fff);border:1px solid var(--line);border-top:3px solid var(--ink);padding:20px;scroll-margin-top:80px}"
    ".cm-form h2{margin:0;font-family:var(--font-display);font-size:26px}.cm-form .cm-two{display:grid;grid-template-columns:1fr 1fr;gap:14px}"
    ".cm-form label>span{display:block;font-family:var(--font-ui);font-size:13px;font-weight:700;margin-bottom:5px}"
    ".cm-form input,.cm-form select,.cm-form textarea{width:100%;padding:11px;border:1px solid #a9a59c;background:#fff;font:inherit;border-radius:0}"
    ".cm-form textarea{min-height:120px;resize:vertical}.cm-form small{color:var(--muted);font-size:13px}"
    ".cm-check{display:flex;gap:10px;align-items:flex-start;font-size:14px}.cm-check input{width:auto;margin-top:4px}"
    ".cm-status{font-weight:700;margin:0}.cm-status.ok{color:#17723f}.cm-status.error{color:#a4161a}"
    ".cm-hp{position:absolute;left:-9999px;width:1px;height:1px;overflow:hidden}"
    ".cm-editions{list-style:none;margin:0;padding:0}.cm-editions li{border-top:1px solid var(--line);padding:12px 0}"
    ".cm-editions a{font-family:var(--font-display);font-size:19px;font-weight:700;color:var(--ink)}.cm-editions span{display:block;color:var(--muted);font-size:14px}"
    ".cm-lead{border-top:3px solid var(--ink);padding:16px 0;margin:0 0 20px}.cm-lead h2{margin:4px 0 6px;font-family:var(--font-display);font-size:28px;line-height:1.15}"
    ".cm-lead h2 a{color:var(--ink)}.cm-empty{color:var(--muted);font-size:15px;padding:12px 0;border-top:1px solid var(--line)}"
    "@media(max-width:900px){.cm-features{grid-template-columns:1fr}.cm-feature{padding:18px 0;border-right:0;border-bottom:1px solid var(--line)}"
    ".cm-more{grid-template-columns:1fr 1fr}}"
    "@media(max-width:600px){.cm-row{grid-template-columns:40px 1fr;gap:10px}.cm-thumb,.cm-thumb.empty{display:none}.cm-rank{font-size:26px}"
    ".cm-vote{grid-column:2;flex-direction:row;align-items:center;justify-content:space-between}.cm-row .cm-msg{grid-column:2}"
    ".cm-form .cm-two,.cm-more{grid-template-columns:1fr}.cm-form{padding:16px}}"
)

SUB_NAV = (
    ("index", "/community/", "Community"),
    ("court", "/community/this-week-in-court", "This week in court"),
    ("scaffolding", "/community/scaffolding-leaderboard", "Scaffolding Leaderboard"),
    ("businesses", "/community/new-businesses", "Spotted: new business"),
)

# Browser-side photo shrink, shared by both forms: the picture is redrawn on a
# canvas before it is sent, which keeps it small and strips its EXIF (so a
# phone's GPS position never leaves the reader's device). Same approach as
# Residents' Corner.
PHOTO_JS = r"""
function rdShrinkPhoto(file, done){
  var MAX_EDGE = 1400, QUALITY = 0.82;
  if (!file) { done(""); return; }
  if (!/^image\/(jpeg|png|webp)$/.test(file.type)) { done("", "Use a JPEG, PNG or WebP photo."); return; }
  var reader = new FileReader();
  reader.onload = function(){
    var img = new Image();
    img.onload = function(){
      var scale = Math.min(1, MAX_EDGE / Math.max(img.width, img.height));
      var canvas = document.createElement("canvas");
      canvas.width = Math.round(img.width * scale); canvas.height = Math.round(img.height * scale);
      canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
      var out = canvas.toDataURL("image/jpeg", QUALITY);
      if (out.length > 1800000) out = canvas.toDataURL("image/jpeg", 0.6);
      done(out);
    };
    img.onerror = function(){ done("", "That photo could not be opened."); };
    img.src = reader.result;
  };
  reader.readAsDataURL(file);
}
function rdEsc(s){ return String(s == null ? "" : s).replace(/[&<>"']/g, function(c){ return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]; }); }
function rdUkDate(iso, opts){ var d = new Date(String(iso).length === 10 ? iso + "T12:00:00Z" : iso); return isNaN(d) ? "" : d.toLocaleDateString("en-GB", Object.assign({timeZone:"Europe/London"}, opts || {day:"numeric",month:"long",year:"numeric"})); }
"""


def ward_names() -> list[str]:
    data = read_json(WARD_AREAS_PATH, {})
    wards = data.get("wards") if isinstance(data, dict) else None
    names = sorted(wards) if isinstance(wards, dict) else []
    return names or ["Rochdale", "Heywood", "Middleton", "Littleborough", "Milnrow and Newhey"]


def ward_options() -> str:
    return '<option value="">Choose a ward</option>' + "".join(
        f'<option>{esc(name)}</option>' for name in ward_names())


def court_editions(articles: list | None = None, archive: list | None = None) -> list[dict]:
    """Every published court edition, newest first, from the feed and the archive."""
    articles = read_json(ARTICLES_PATH, []) if articles is None else articles
    archive = read_json(ARCHIVE_INDEX_PATH, []) if archive is None else archive
    seen: dict[str, dict] = {}
    for row in list(articles or []) + list(archive or []):
        if not isinstance(row, dict):
            continue
        slug = str(row.get("slug") or "").strip()
        if not slug.startswith(COURT_PREFIX):
            continue
        status = str(row.get("status") or "published").lower()
        if status != "published" or slug in seen:
            continue
        when = row.get("first_published_at") or row.get("published_at") or ""
        if parse_iso(when) > datetime.now(timezone.utc):
            continue  # never link to an edition before it is out
        seen[slug] = {
            "slug": slug,
            "title": str(row.get("title") or slug),
            "excerpt": str(row.get("excerpt") or row.get("description") or ""),
            "published_at": when,
        }
    return sorted(seen.values(), key=lambda e: (parse_iso(e["published_at"]), e["slug"]), reverse=True)


def _date_label(value: str) -> str:
    when = parse_iso(value)
    if when.year <= 1:
        return ""
    from zoneinfo import ZoneInfo
    local = when.astimezone(ZoneInfo("Europe/London"))
    return f"{local.strftime('%A')} {local.day} {local.strftime('%B %Y')}"


def sub_nav(active: str) -> str:
    items = []
    for key, href, label in SUB_NAV:
        current = ' aria-current="page"' if key == active else ""
        items.append(f'<li><a href="{href}"{current}>{esc(label)}</a></li>')
    return '<nav aria-label="Community"><ul class="cm-sub">' + "".join(items) + "</ul></nav>"


def breadcrumb_ld(name: str, url: str, page_type: str = "WebPage", extra: dict | None = None) -> str:
    graph = [
        {"@type": page_type, "name": name, "url": url,
         "isPartOf": {"@type": "WebSite", "name": "Rochdale Daily", "url": SITE + "/"}, **(extra or {})},
        {"@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Rochdale Daily", "item": SITE + "/"},
            {"@type": "ListItem", "position": 2, "name": "Community", "item": f"{SITE}/community/"},
        ] + ([] if url.endswith("/community/") else [{"@type": "ListItem", "position": 3, "name": name, "item": url}])},
    ]
    return json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False).replace("</", "<\\/")


def head(key: str, title: str, description: str, json_ld: str) -> str:
    canonical = PAGES[key][1]
    html = chrome_head(title, description, canonical, load_css() + COMMUNITY_CSS, json_ld)
    og = OG_IMAGES[key]
    if (ROOT / og.lstrip("/")).exists():
        html = html.replace(
            f'<meta property="og:image" content="{SITE}/assets/img/logo.png">',
            f'<meta property="og:image" content="{SITE}{og}"><meta property="og:image:width" content="1200">'
            '<meta property="og:image:height" content="630">',
        ).replace('<meta name="twitter:card" content="summary">', '<meta name="twitter:card" content="summary_large_image">')
    return html


def foot(scripts: str = "") -> str:
    """Close the page: the shared footer (which loads the cookie script), the
    page's own script, and the advert loader every reader page carries."""
    return "</main>" + FOOTER + scripts + '<script defer src="/assets/ads.js"></script></body></html>'


def ad_slot() -> str:
    """The same booked leaderboard slot the article pages carry (ads.js fills it)."""
    return '<div class="ad-slot ad-slot-leaderboard" data-ad-slot="article-leaderboard" role="presentation" aria-hidden="true"></div>'


# --------------------------------------------------------------------- hub

def render_index(editions: list[dict]) -> str:
    latest = editions[0] if editions else None
    court_teaser = (
        f'<ul class="cm-teaser"><li><a href="/articles/{esc(latest["slug"])}">{esc(latest["title"])}</a>'
        f'<span>{esc(_date_label(latest["published_at"]))}</span></li></ul>'
        if latest else '<p>The first edition will appear here on a Monday morning.</p>'
    )
    body = [
        '<span class="rd-kicker">Community</span><h1>Community</h1>',
        '<p class="rd-lede">The borough in readers’ own words and pictures: who’s in court this week, '
        'the scaffolding that never comes down, and the new shops opening their doors.</p>',
        sub_nav("index"),
        ad_slot(),
        '<div class="cm-features">',
        '<section class="cm-feature" aria-labelledby="f-court"><span class="cm-when">Every Monday</span>'
        '<h2 id="f-court"><a href="/community/this-week-in-court">This week in court</a></h2>'
        '<p>Results from last week and cases due this week involving people from the Rochdale borough.</p>'
        f'{court_teaser}<p class="cm-cta"><a href="/community/this-week-in-court">Every edition</a></p></section>',
        '<section class="cm-feature" aria-labelledby="f-scaffold"><span class="cm-when">Readers vote</span>'
        '<h2 id="f-scaffold"><a href="/community/scaffolding-leaderboard">Scaffolding Leaderboard</a></h2>'
        '<p>Which building’s scaffolding has been up longest? Report it, then vote every time you walk past.</p>'
        '<ul class="cm-teaser" id="hub-scaffold"><li>Loading the leaderboard…</li></ul>'
        '<p class="cm-cta"><a href="/community/scaffolding-leaderboard">See the leaderboard</a></p></section>',
        '<section class="cm-feature" aria-labelledby="f-biz"><span class="cm-when">First-day photos</span>'
        '<h2 id="f-biz"><a href="/community/new-businesses">Spotted: new business</a></h2>'
        '<p>New shops, cafés and businesses on their first day. Opened one? Send us your photo.</p>'
        '<ul class="cm-teaser" id="hub-biz"><li>Loading new businesses…</li></ul>'
        '<p class="cm-cta"><a href="/community/new-businesses">See them all</a></p></section>',
        '</div>',
        '<h2 class="rd-h2">More ways to take part</h2>',
        '<ul class="cm-more">'
        '<li><a href="/residents-corner">Residents’ Corner</a><span>Your story, a celebration, a recipe or a missing pet.</span></li>'
        '<li><a href="/write-a-column">Write a column</a><span>Up to 700 words in your own name.</span></li>'
        '<li><a href="/groups/">Community directory</a><span>Free listings for clubs, churches and charities.</span></li>'
        '<li><a href="/notices/">Death notices</a><span>Notices and tributes from families.</span></li>'
        '</ul>',
        '<div class="cm-note"><p>Everything readers send in is checked by the newsdesk before it appears. '
        'Spotted a mistake? Email <a href="mailto:news@rochdaledaily.co.uk">news@rochdaledaily.co.uk</a> '
        'or see <a href="/corrections-and-complaints">corrections and complaints</a>.</p></div>',
    ]
    script = "<script>" + PHOTO_JS + r"""
(function(){
  fetch("/api/scaffolding").then(function(r){ return r.json(); }).then(function(d){
    var ul = document.getElementById("hub-scaffold"); var list = (d && d.entries) || [];
    ul.innerHTML = list.length ? list.slice(0,3).map(function(e, i){
      return '<li><a href="/community/scaffolding-leaderboard/' + rdEsc(e.id) + '">' + (i+1) + '. ' + rdEsc(e.building) + ', ' + rdEsc(e.street) + '</a><span>' + rdEsc(e.daysUp.toLocaleString("en-GB")) + ' days up · ' + rdEsc(e.votes) + ' votes</span></li>';
    }).join("") : '<li>Nothing on the board yet. <a href="/community/scaffolding-leaderboard#submit">Add the first one</a>.</li>';
  }).catch(function(){ document.getElementById("hub-scaffold").innerHTML = '<li><a href="/community/scaffolding-leaderboard">Open the leaderboard</a></li>'; });
  fetch("/api/spotted").then(function(r){ return r.json(); }).then(function(d){
    var ul = document.getElementById("hub-biz"); var list = (d && d.items) || [];
    ul.innerHTML = list.length ? list.slice(0,3).map(function(b){
      return '<li><a href="/community/new-businesses/' + rdEsc(b.id) + '">' + rdEsc(b.businessName) + '</a><span>' + rdEsc(b.street) + ', ' + rdEsc(b.area) + '</span></li>';
    }).join("") : '<li>None yet. <a href="/community/new-businesses#submit">Send the first one</a>.</li>';
  }).catch(function(){ document.getElementById("hub-biz").innerHTML = '<li><a href="/community/new-businesses">See new businesses</a></li>'; });
})();
</script>"""
    ld = breadcrumb_ld("Community", PAGES["index"][1], "CollectionPage", {
        "hasPart": [{"@type": "WebPage", "name": label, "url": SITE + href} for key, href, label in SUB_NAV if key != "index"],
    })
    return head("index", "Community: court, scaffolding and new businesses in Rochdale",
                "This week in court, the Scaffolding Leaderboard and new businesses spotted across the Rochdale borough. "
                "Readers' own reports, checked by the Rochdale Daily newsdesk.", ld) + "".join(body) + foot(script)


# ------------------------------------------------------------------- court

def render_court(editions: list[dict]) -> str:
    if editions:
        latest = editions[0]
        lead = (
            '<section class="cm-lead" aria-labelledby="court-latest"><span class="cm-when">Latest edition · '
            f'{esc(_date_label(latest["published_at"]))}</span>'
            f'<h2 id="court-latest"><a href="/articles/{esc(latest["slug"])}">{esc(latest["title"])}</a></h2>'
            f'<p>{esc(latest["excerpt"])}</p></section>'
        )
        older = editions[1:]
        archive = (
            '<h2 class="rd-h2">Earlier editions</h2><ul class="cm-editions">' + "".join(
                f'<li><a href="/articles/{esc(e["slug"])}">{esc(e["title"])}</a>'
                f'<span>{esc(_date_label(e["published_at"]))}</span></li>' for e in older) + "</ul>"
            if older else ""
        )
    else:
        lead = ('<section class="cm-lead"><span class="cm-when">Every Monday</span>'
                '<h2>The first edition is on its way</h2>'
                '<p>Editions publish on Monday mornings. The first one will appear here.</p></section>')
        archive = ""
    body = [
        '<span class="rd-kicker">Community · Every Monday</span><h1>This week in court</h1>',
        '<p class="rd-lede">Every Monday: last week’s results and this week’s hearings for people from the Rochdale borough, '
        'reported from the courts’ own lists and results.</p>',
        sub_nav("court"),
        lead,
        ad_slot(),
        archive,
        '<h2 class="rd-h2">How we report the courts</h2>',
        '<div class="cm-note">'
        '<p><strong>Where Rochdale’s cases are heard.</strong> Rochdale has had no magistrates’ court of its own since 2011. '
        'Cases from the borough are heard at Manchester and Salford Magistrates’ Court, and the most serious go on to '
        'Manchester Crown Court at Crown Square or Minshull Street.</p>'
        '<p><strong>Presumed innocent.</strong> A person listed as due in court has been charged, not convicted. '
        'Everyone is presumed innocent unless and until proven guilty. Hearings are often adjourned, and charges can change or be dropped.</p>'
        '<p><strong>What we never publish.</strong> We do not name anyone under 18, anything that could identify the complainant '
        'in a sexual offence case, or any case covered by a reporting restriction.</p>'
        '<p><strong>Anyone can watch.</strong> Most criminal hearings are open to the public. HMCTS publishes each court’s '
        'list for the next day on its <a href="https://www.court-tribunal-hearings.service.gov.uk/" rel="noopener">Court and tribunal hearings</a> service.</p>'
        '<p><strong>Something wrong?</strong> If a case was dropped, you were acquitted, or we have made a mistake, email '
        '<a href="mailto:news@rochdaledaily.co.uk?subject=This%20week%20in%20court">news@rochdaledaily.co.uk</a>. '
        'We correct the record promptly; see <a href="/corrections-and-complaints">corrections and complaints</a>.</p>'
        '</div>',
        '<p class="rd-links">More from Community: <a href="/community/scaffolding-leaderboard">Scaffolding Leaderboard</a> · '
        '<a href="/community/new-businesses">Spotted: new business</a> · <a href="/news/crime">Crime news</a></p>',
    ]
    ld = breadcrumb_ld("This week in court", PAGES["court"][1], "CollectionPage", {
        "mainEntity": {"@type": "ItemList", "numberOfItems": len(editions), "itemListElement": [
            {"@type": "ListItem", "position": i + 1, "name": e["title"], "url": f"{SITE}/articles/{e['slug']}"}
            for i, e in enumerate(editions[:30])]},
    })
    return head("court", "This week in court: Rochdale borough court cases",
                "Every Monday: results and upcoming hearings for people from the Rochdale borough at Manchester "
                "and Salford Magistrates' Court and Manchester Crown Court.", ld) + "".join(body) + foot()


# ------------------------------------------------------------- scaffolding

def render_scaffolding() -> str:
    body = [
        '<span class="rd-kicker">Community · Readers vote</span><h1>Scaffolding Leaderboard</h1>',
        '<p class="rd-lede">Which building’s scaffolding has been up longest? Readers report it, readers vote. '
        'Walk past and it’s still there? Vote again tomorrow.</p>',
        sub_nav("scaffolding"),
        '<p class="cm-status" id="board-status" role="status"></p>',
        '<ol class="cm-board" id="board"><li class="cm-empty">Loading the leaderboard…</li></ol>',
        ad_slot(),
        '<form class="cm-form" id="submit" novalidate>'
        '<h2>Add a building</h2>'
        '<p><small>Tell us where it is and roughly when it went up. The newsdesk checks every entry before it joins the board.</small></p>'
        '<div class="cm-two"><label><span>Building or business name</span><input name="building" maxlength="120" required placeholder="e.g. The old Co-op building"></label>'
        '<label><span>Street</span><input name="street" maxlength="120" required placeholder="e.g. Yorkshire Street"></label></div>'
        f'<div class="cm-two"><label><span>Ward</span><select name="area" required>{ward_options()}</select></label>'
        '<label><span>When did it go up?</span><input name="upSince" type="month" required></label></div>'
        '<label><span>Anything else? (optional)</span><textarea name="note" maxlength="400" placeholder="e.g. Went up for roof repairs, nobody seen working on it since the summer."></textarea>'
        '<small>Stick to what you have seen. Please don’t guess at reasons or name people.</small></label>'
        '<label><span>Photo (optional)</span><input type="file" id="scaffold-photo" accept="image/jpeg,image/png,image/webp">'
        '<small>Shrunk on your phone before it is sent; its location data is not.</small></label>'
        '<label class="cm-check" id="scaffold-photo-consent" hidden><input type="checkbox" name="photoConsent"><span>I took this photo and Rochdale Daily may publish it.</span></label>'
        '<div class="cm-two"><label><span>Your name</span><input name="name" maxlength="100" required autocomplete="name"></label>'
        '<label><span>Email or phone (never published)</span><input name="contact" maxlength="180" required></label></div>'
        '<label class="cm-hp" aria-hidden="true">Leave this empty<input name="website" tabindex="-1" autocomplete="off"></label>'
        '<label class="cm-check"><input type="checkbox" name="consent" required><span>The details are accurate to the best of my knowledge.</span></label>'
        '<p><button class="cm-btn" type="submit">Send it in</button></p><p class="cm-status" id="scaffold-status" role="status"></p>'
        '</form>',
        '<div class="cm-note"><p><strong>The rules.</strong> This is a bit of fun about how long scaffolding stays up. '
        'Entries name a building and a street, nothing more: no claims about why it is there and no names of owners or tenants. '
        'One vote per building per reader per day. If it has come down, press “It’s come down” and we will check and retire it.</p></div>',
        '<p class="rd-links">More from Community: <a href="/community/this-week-in-court">This week in court</a> · '
        '<a href="/community/new-businesses">Spotted: new business</a> · <a href="/community/">Community hub</a></p>',
    ]
    script = "<script>" + PHOTO_JS + r"""
(function(){
  var board = document.getElementById("board"), statusEl = document.getElementById("board-status");
  var votingOn = true;
  function row(e, i){
    var thumb = e.hasImage ? '<img class="cm-thumb" src="/api/scaffolding?image=' + encodeURIComponent(e.id) + '" alt="" loading="lazy">' : '<span class="cm-thumb empty">No photo yet</span>';
    var since = rdUkDate(e.upSince, {month:"long", year:"numeric"});
    var confirmed = e.lastConfirmed ? " · last confirmed up " + rdUkDate(e.lastConfirmed, {day:"numeric", month:"short"}) : "";
    return '<li class="cm-row" data-id="' + rdEsc(e.id) + '"><span class="cm-rank">' + (i+1) + '</span>' + thumb +
      '<div><h3><a href="/community/scaffolding-leaderboard/' + rdEsc(e.id) + '">' + rdEsc(e.building) + '</a></h3>' +
      '<div class="cm-facts">' + rdEsc(e.street) + ', ' + rdEsc(e.area) + '</div>' +
      '<div class="cm-facts"><span class="cm-days">' + rdEsc(Number(e.daysUp).toLocaleString("en-GB")) + ' days</span> · up since ' + rdEsc(since) + rdEsc(confirmed) + '</div></div>' +
      '<div class="cm-vote"><span class="cm-votes"><span data-votes>' + rdEsc(e.votes) + '</span> votes</span>' +
      '<button type="button" class="cm-btn" data-act="vote"' + (votingOn ? '' : ' disabled') + '>Still up</button>' +
      '<button type="button" class="cm-btn ghost" data-act="down">It’s come down</button></div>' +
      '<p class="cm-msg" role="status"></p></li>';
  }
  function load(){
    fetch("/api/scaffolding").then(function(r){ return r.json(); }).then(function(d){
      votingOn = d.votingOn !== false;
      statusEl.textContent = votingOn ? "" : "Voting is not switched on yet: you can still add a building.";
      var list = d.entries || [];
      board.innerHTML = list.length ? list.map(row).join("") : '<li class="cm-empty">Nothing on the board yet. <a href="#submit">Add the first building</a>.</li>';
    }).catch(function(){ board.innerHTML = '<li class="cm-empty">The leaderboard could not be loaded. Try again shortly.</li>'; });
  }
  board.addEventListener("click", function(ev){
    var btn = ev.target.closest("[data-act]"); if (!btn) return;
    var li = btn.closest("[data-id]"), msg = li.querySelector(".cm-msg");
    btn.disabled = true;
    fetch("/api/scaffolding", { method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify({ action: btn.dataset.act, id: li.dataset.id }) })
      .then(function(r){ return r.json(); })
      .then(function(d){ msg.textContent = d.message || d.error || ""; if (typeof d.votes === "number") li.querySelector("[data-votes]").textContent = d.votes; })
      .catch(function(){ msg.textContent = "Could not reach the newsdesk. Try again."; btn.disabled = false; });
  });
  load();

  var form = document.getElementById("submit"), out = document.getElementById("scaffold-status"), photo = "";
  var input = document.getElementById("scaffold-photo"), consent = document.getElementById("scaffold-photo-consent");
  var month = form.querySelector('[name="upSince"]');
  month.max = new Date().toISOString().slice(0,7);
  input.addEventListener("change", function(){
    rdShrinkPhoto(input.files[0], function(data, err){ photo = data; consent.hidden = !data; if (err) { out.textContent = err; out.className = "cm-status error"; } });
  });
  form.addEventListener("submit", function(ev){
    ev.preventDefault();
    if (!form.reportValidity()) return;
    var fd = new FormData(form), body = {};
    fd.forEach(function(v, k){ if (k !== "consent" && k !== "photoConsent") body[k] = v; });
    body.consent = fd.get("consent") === "on"; body.photoConsent = fd.get("photoConsent") === "on";
    if (photo) body.image = photo;
    out.textContent = "Sending…"; out.className = "cm-status";
    fetch("/api/scaffolding", { method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(body) })
      .then(function(r){ return r.json().then(function(d){ if (!r.ok) throw new Error(d.error || "Could not send it."); return d; }); })
      .then(function(d){ out.textContent = d.message; out.className = "cm-status ok"; form.reset(); photo = ""; consent.hidden = true; })
      .catch(function(e){ out.textContent = e.message; out.className = "cm-status error"; });
  });
})();
</script>"""
    ld = breadcrumb_ld("Scaffolding Leaderboard", PAGES["scaffolding"][1])
    return head("scaffolding", "Scaffolding Leaderboard: Rochdale's longest-standing scaffolding",
                "Which Rochdale building's scaffolding has been up longest? Report it and vote on the Rochdale Daily "
                "Scaffolding Leaderboard.", ld) + "".join(body) + foot(script)


# -------------------------------------------------------------- businesses

KIND_OPTIONS = (
    ("shop", "Shop"), ("food", "Food and takeaway"), ("cafe", "Café, bar or restaurant"),
    ("beauty", "Hair and beauty"), ("service", "Services"), ("trade", "Trades"),
    ("fitness", "Health and fitness"), ("other", "Something else"),
)


def render_businesses() -> str:
    kinds = '<option value="">Choose one</option>' + "".join(f'<option value="{k}">{esc(v)}</option>' for k, v in KIND_OPTIONS)
    body = [
        '<span class="rd-kicker">Community · First-day photos</span><h1>Spotted: new business</h1>',
        '<p class="rd-lede">New shops, cafés and businesses across the borough, pictured on their first day. '
        'Every one gets its own page to share.</p>',
        sub_nav("businesses"),
        '<div class="cm-grid" id="biz"><p class="cm-empty">Loading new businesses…</p></div>',
        ad_slot(),
        '<form class="cm-form" id="submit" novalidate>'
        '<h2>Opened a business? Send us your first day</h2>'
        '<p><small>Free. Owners, staff and customers can all send one in. We check every entry before it is published, '
        'usually within a day, and then you get a page to share.</small></p>'
        '<div class="cm-two"><label><span>Business name</span><input name="businessName" maxlength="100" required></label>'
        f'<label><span>What kind of business?</span><select name="kind" required>{kinds}</select></label></div>'
        '<div class="cm-two"><label><span>Street</span><input name="street" maxlength="120" required placeholder="e.g. Market Place"></label>'
        f'<label><span>Ward</span><select name="area" required>{ward_options()}</select></label></div>'
        '<div class="cm-two"><label><span>Opening day</span><input name="openedOn" type="date" required></label>'
        '<label><span>Website or social page (optional)</span><input name="link" maxlength="300" inputmode="url" placeholder="facebook.com/yourpage"></label></div>'
        '<label><span>A few lines about it</span><textarea name="writeUp" maxlength="700" required placeholder="What you sell or do, who runs it, and anything opening-week readers should know."></textarea>'
        '<small><span id="biz-count">0</span>/700 characters. We may tidy it before publishing.</small></label>'
        '<label><span>First-day photo</span><input type="file" id="biz-photo" accept="image/jpeg,image/png,image/webp" required>'
        '<small>Shrunk on your phone before it is sent; its location data is not.</small></label>'
        '<label><span>Photo credit (optional)</span><input name="photoCredit" maxlength="120" placeholder="Who took it?"></label>'
        '<label class="cm-check"><input type="checkbox" name="photoConsent" required><span>I have the right to share this photo, and anyone in it is happy for it to be published.</span></label>'
        '<div class="cm-two"><label><span>You are</span><select name="role" required><option value="">Choose one</option>'
        '<option value="owner">The owner</option><option value="staff">Staff</option><option value="customer">A customer</option></select></label>'
        '<label><span>Your name</span><input name="name" maxlength="100" required autocomplete="name"></label></div>'
        '<label><span>Email or phone (never published)</span><input name="contact" maxlength="180" required></label>'
        '<label class="cm-hp" aria-hidden="true">Leave this empty<input name="website" tabindex="-1" autocomplete="off"></label>'
        '<label class="cm-check"><input type="checkbox" name="consent" required><span>Rochdale Daily may check and edit this before publishing it.</span></label>'
        '<p><button class="cm-btn" type="submit">Send it in</button></p><p class="cm-status" id="biz-status" role="status"></p>'
        '</form>',
        '<div class="cm-note"><p>This is a free community feature, not advertising. Want to reach more readers? '
        'See <a href="/advertise">advertising with Rochdale Daily</a>. Something wrong with a listing? Email '
        '<a href="mailto:news@rochdaledaily.co.uk?subject=New%20business%20listing">news@rochdaledaily.co.uk</a>.</p></div>',
        '<p class="rd-links">More from Community: <a href="/community/this-week-in-court">This week in court</a> · '
        '<a href="/community/scaffolding-leaderboard">Scaffolding Leaderboard</a> · <a href="/news/business">Business news</a></p>',
    ]
    script = "<script>" + PHOTO_JS + r"""
(function(){
  var grid = document.getElementById("biz");
  fetch("/api/spotted").then(function(r){ return r.json(); }).then(function(d){
    var list = (d && d.items) || [];
    grid.innerHTML = list.length ? list.map(function(b){
      var page = "/community/new-businesses/" + encodeURIComponent(b.id);
      return '<article class="cm-biz"><a href="' + page + '" tabindex="-1" aria-hidden="true"><img src="/api/spotted?image=' + encodeURIComponent(b.id) + '" alt="" loading="lazy"></a>' +
        '<h3><a href="' + page + '">' + rdEsc(b.businessName) + '</a></h3>' +
        '<div class="cm-facts">' + rdEsc(b.street) + ', ' + rdEsc(b.area) + ' · opened ' + rdEsc(rdUkDate(b.openedOn, {day:"numeric", month:"long"})) + '</div>' +
        '<p>' + rdEsc(String(b.writeUp || "").slice(0, 160)) + (String(b.writeUp || "").length > 160 ? "…" : "") + '</p></article>';
    }).join("") : '<p class="cm-empty">No new businesses yet. <a href="#submit">Send the first one</a>.</p>';
  }).catch(function(){ grid.innerHTML = '<p class="cm-empty">New businesses could not be loaded. Try again shortly.</p>'; });

  var form = document.getElementById("submit"), out = document.getElementById("biz-status"), photo = "";
  var input = document.getElementById("biz-photo"), writeUp = form.querySelector('[name="writeUp"]');
  var opened = form.querySelector('[name="openedOn"]');
  var today = new Date(); var min = new Date(today.getTime() - 183*86400000), max = new Date(today.getTime() + 31*86400000);
  opened.min = min.toISOString().slice(0,10); opened.max = max.toISOString().slice(0,10);
  writeUp.addEventListener("input", function(){ document.getElementById("biz-count").textContent = writeUp.value.length; });
  input.addEventListener("change", function(){
    rdShrinkPhoto(input.files[0], function(data, err){ photo = data; if (err) { out.textContent = err; out.className = "cm-status error"; } });
  });
  form.addEventListener("submit", function(ev){
    ev.preventDefault();
    if (!form.reportValidity()) return;
    if (!photo) { out.textContent = "Add a first-day photo."; out.className = "cm-status error"; return; }
    var fd = new FormData(form), body = {};
    fd.forEach(function(v, k){ if (k !== "consent" && k !== "photoConsent") body[k] = v; });
    body.consent = fd.get("consent") === "on"; body.photoConsent = fd.get("photoConsent") === "on"; body.image = photo;
    out.textContent = "Sending…"; out.className = "cm-status";
    fetch("/api/spotted", { method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(body) })
      .then(function(r){ return r.json().then(function(d){ if (!r.ok) throw new Error(d.error || "Could not send it."); return d; }); })
      .then(function(d){ out.textContent = d.message; out.className = "cm-status ok"; form.reset(); photo = ""; document.getElementById("biz-count").textContent = "0"; })
      .catch(function(e){ out.textContent = e.message; out.className = "cm-status error"; });
  });
})();
</script>"""
    ld = breadcrumb_ld("Spotted: new business", PAGES["businesses"][1], "CollectionPage")
    return head("businesses", "New businesses in Rochdale: first-day photos",
                "New shops, cafés and businesses opening across the Rochdale borough, pictured on their first day. "
                "Opened one? Send Rochdale Daily your photo.", ld) + "".join(body) + foot(script)


def community_page_urls() -> list[str]:
    """Canonical URLs of the four pages, for the XML sitemap."""
    return [url for path, url in PAGES.values() if (ROOT / path).exists()]


def main() -> list[str]:
    OUTPUT_DIR.mkdir(exist_ok=True)
    editions = court_editions()
    rendered = {
        "index": render_index(editions),
        "court": render_court(editions),
        "scaffolding": render_scaffolding(),
        "businesses": render_businesses(),
    }
    written = []
    for key, text in rendered.items():
        path = ROOT / PAGES[key][0]
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
        written.append(PAGES[key][0])
    print(f"Community pages written: {len(written)} pages, {len(editions)} court edition(s) listed")
    return written


if __name__ == "__main__":
    main()
