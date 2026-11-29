// One approved "Spotted: new business" entry, rendered at request time.
//
// This page exists so an owner can share their own listing: it carries the
// first-day photo as og:image, so a Facebook or WhatsApp post shows the shop,
// not the Rochdale Daily logo. Data comes from the same KV list the API serves
// (functions/api/spotted.js); only approved entries are ever rendered here.

const SITE = 'https://rochdaledaily.co.uk';
const LIVE_KEY = 'spotted:live';
const KIND_LABELS = {
  shop: 'Shop', food: 'Food and takeaway', cafe: 'Café, bar or restaurant', beauty: 'Hair and beauty',
  service: 'Services', trade: 'Trades', fitness: 'Health and fitness', other: 'New business',
};

function esc(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
function ukDate(iso) {
  const parsed = Date.parse(`${iso}T12:00:00Z`);
  if (!Number.isFinite(parsed)) return '';
  return new Intl.DateTimeFormat('en-GB', { timeZone: 'Europe/London', day: 'numeric', month: 'long', year: 'numeric' }).format(new Date(parsed));
}
function page({ title, description, canonical, image, robots, body, status = 200 }) {
  const html = `<!DOCTYPE html><html lang="en-GB" data-rd-theme="newspaper"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="${robots}">
<title>${esc(title)} | Rochdale Daily</title><meta name="description" content="${esc(description)}">
<link rel="canonical" href="${esc(canonical)}">
<meta property="og:type" content="article"><meta property="og:site_name" content="Rochdale Daily">
<meta property="og:title" content="${esc(title)}"><meta property="og:description" content="${esc(description)}">
<meta property="og:url" content="${esc(canonical)}"><meta property="og:image" content="${esc(image)}">
<meta name="twitter:card" content="summary_large_image">
<link rel="stylesheet" href="/assets/css/rd-tokens.css?v=20261109-phone-menu"><link rel="stylesheet" href="/assets/css/site.css">
<link rel="stylesheet" href="/assets/css/editorial-theme.css">
<link rel="icon" href="/favicon.ico" sizes="48x48"><meta name="theme-color" content="#0d2137">
<style>.cm{max-width:760px;margin:0 auto;padding:24px 18px 60px}.cm-kicker{font:700 11px/1.2 var(--font-ui);letter-spacing:.14em;text-transform:uppercase;color:var(--accent)}.cm h1{font-family:var(--font-display);font-size:clamp(30px,5vw,46px);line-height:1.05;margin:6px 0 10px}.cm-meta{color:var(--muted);font-size:14px;margin:0 0 16px}.cm figure{margin:0 0 18px}.cm figure img{display:block;width:100%;height:auto;max-height:620px;object-fit:contain;background:var(--surface-2,#eceae4)}.cm figcaption{font-size:12px;color:var(--muted);margin-top:6px}.cm-copy{font-size:18px;line-height:1.6}.cm-actions{display:flex;flex-wrap:wrap;gap:10px;margin:22px 0}.cm-actions a,.cm-actions button{display:inline-flex;align-items:center;min-height:46px;padding:0 16px;border:1px solid var(--ink);background:transparent;color:var(--ink);font:700 13px var(--font-ui);letter-spacing:.06em;text-transform:uppercase;text-decoration:none;cursor:pointer}.cm-actions .primary{background:var(--ink);color:var(--paper,#fff)}.cm-note{font-size:13px;color:var(--muted);border-top:1px solid var(--line);padding-top:14px;margin-top:26px}.cm-mast{border-bottom:1px solid var(--line);padding:12px 18px;display:flex;justify-content:space-between;align-items:center;gap:12px}.cm-mast img{width:clamp(170px,30vw,250px);height:auto;display:block}.cm-mast a.back{font:700 13px var(--font-ui);color:var(--accent);text-decoration:none}</style>
</head><body>
<header class="cm-mast"><a href="/" aria-label="Rochdale Daily home"><img src="/assets/img/logo.png" width="1292" height="706" alt="Rochdale Daily — independent local news"></a><a class="back" href="/community/">Community</a></header>
<main class="cm">${body}</main>
<script defer src="/assets/js/cookie-consent.js"></script>
</body></html>`;
  return new Response(html, { status, headers: { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'public, max-age=120' } });
}

export async function onRequestGet({ params, env }) {
  const id = String(params.id || '').replace(/\.html$/i, '').toLowerCase();
  const listUrl = `${SITE}/community/new-businesses`;
  const missing = () => page({
    title: 'Business not found', description: 'This listing is not on Rochdale Daily.',
    canonical: listUrl, image: `${SITE}/assets/img/logo.png`, robots: 'noindex,follow', status: 404,
    body: '<p class="cm-kicker">Spotted: new business</p><h1>We can’t find that business</h1><p class="cm-copy">It may have been removed. <a href="/community/new-businesses">See every new business we’ve spotted</a>.</p>',
  });
  if (!/^spotted-[a-z0-9-]{4,80}$/.test(id) || !env.EVENTS_KV) return missing();
  const live = await env.EVENTS_KV.get(LIVE_KEY, { type: 'json' });
  const item = Array.isArray(live) ? live.find(entry => entry.id === id) : null;
  if (!item) return missing();

  const canonical = `${SITE}/community/new-businesses/${id}`;
  const image = `${SITE}/api/spotted?image=${encodeURIComponent(id)}`;
  const title = `New in ${item.area}: ${item.businessName}`;
  const opened = ukDate(item.openedOn);
  const kind = KIND_LABELS[item.kind] || 'New business';
  const description = `${item.businessName}, ${item.street}, ${item.area}. ${item.writeUp}`.slice(0, 200);
  const link = item.link ? `<a href="${esc(item.link)}" rel="nofollow ugc noopener" target="_blank">Visit their page</a>` : '';
  const shareText = encodeURIComponent(`${item.businessName} has opened in ${item.area} — spotted by Rochdale Daily ${canonical}`);
  const body = `<p class="cm-kicker">Spotted: new business · ${esc(kind)}</p>
<h1>${esc(item.businessName)}</h1>
<p class="cm-meta">${esc(item.street)}, ${esc(item.area)}${opened ? ` · Opened ${esc(opened)}` : ''}</p>
<figure><img src="/api/spotted?image=${esc(encodeURIComponent(id))}" alt="${esc(item.businessName)} on its first day" loading="eager"><figcaption>Photo: ${esc(item.photoCredit || item.businessName)}</figcaption></figure>
<p class="cm-copy">${esc(item.writeUp)}</p>
<div class="cm-actions">
<a class="primary" href="https://www.facebook.com/sharer/sharer.php?u=${encodeURIComponent(canonical)}" target="_blank" rel="noopener">Share on Facebook</a>
<a href="https://wa.me/?text=${shareText}" target="_blank" rel="noopener">Share on WhatsApp</a>
<button type="button" id="copy-link">Copy link</button>
${link}
</div>
<p><a href="/community/new-businesses">See every new business we’ve spotted</a> · <a href="/community/new-businesses#submit">Opened a business? Send us your first-day photo</a></p>
<p class="cm-note">Sent in by the business or a reader and checked by the Rochdale Daily newsdesk before publication. This is a free community listing, not an advertisement. Something wrong? Email <a href="mailto:news@rochdaledaily.co.uk?subject=New%20business%20listing%20${esc(encodeURIComponent(id))}">news@rochdaledaily.co.uk</a> and we will correct or remove it.</p>
<script>document.getElementById('copy-link').addEventListener('click',function(){var b=this;try{navigator.clipboard.writeText(${JSON.stringify(canonical)}).then(function(){b.textContent='Link copied';});}catch(e){b.textContent=${JSON.stringify(canonical)};}});</script>`;
  return page({ title, description, canonical, image, robots: 'index,follow,max-image-preview:large', body });
}
