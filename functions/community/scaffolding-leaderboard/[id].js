// One Scaffolding Leaderboard entry, rendered at request time so a reader can
// share "vote for this one" with a proper preview (rank and days up in the
// title, the reader's photo as og:image when there is one). Votes go to
// functions/api/scaffolding.js; nothing here writes anything.

const SITE = 'https://rochdaledaily.co.uk';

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
function ukMonth(iso) {
  const parsed = Date.parse(`${iso}T12:00:00Z`);
  if (!Number.isFinite(parsed)) return '';
  return new Intl.DateTimeFormat('en-GB', { timeZone: 'Europe/London', month: 'long', year: 'numeric' }).format(new Date(parsed));
}
function ordinal(n) {
  const s = ['th', 'st', 'nd', 'rd'];
  const v = n % 100;
  return n + (s[(v - 20) % 10] || s[v] || s[0]);
}
function page({ title, description, canonical, image, body, status = 200 }) {
  const html = `<!DOCTYPE html><html lang="en-GB" data-rd-theme="newspaper"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,follow">
<title>${esc(title)} | Rochdale Daily</title><meta name="description" content="${esc(description)}">
<link rel="canonical" href="${esc(canonical)}">
<meta property="og:type" content="website"><meta property="og:site_name" content="Rochdale Daily">
<meta property="og:title" content="${esc(title)}"><meta property="og:description" content="${esc(description)}">
<meta property="og:url" content="${esc(canonical)}"><meta property="og:image" content="${esc(image)}">
<meta name="twitter:card" content="summary_large_image">
<link rel="stylesheet" href="/assets/css/rd-tokens.css?v=20261109-phone-menu"><link rel="stylesheet" href="/assets/css/site.css">
<link rel="stylesheet" href="/assets/css/editorial-theme.css">
<link rel="icon" href="/favicon.ico" sizes="48x48"><meta name="theme-color" content="#0d2137">
<style>.cm{max-width:760px;margin:0 auto;padding:24px 18px 60px}.cm-kicker{font:700 11px/1.2 var(--font-ui);letter-spacing:.14em;text-transform:uppercase;color:var(--accent)}.cm h1{font-family:var(--font-display);font-size:clamp(30px,5vw,46px);line-height:1.05;margin:6px 0 10px}.cm-meta{color:var(--muted);font-size:14px;margin:0 0 16px}.cm figure{margin:0 0 18px}.cm figure img{display:block;width:100%;height:auto;max-height:620px;object-fit:contain;background:var(--surface-2,#eceae4)}.cm figcaption{font-size:12px;color:var(--muted);margin-top:6px}.cm-stats{display:grid;grid-template-columns:repeat(3,1fr);gap:0;border-top:3px solid var(--ink);border-bottom:1px solid var(--line);margin:0 0 18px}.cm-stats div{padding:12px 10px;border-right:1px solid var(--line)}.cm-stats div:last-child{border-right:0}.cm-stats strong{display:block;font-family:var(--font-display);font-size:30px;line-height:1}.cm-stats span{font:700 11px var(--font-ui);letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}.cm-copy{font-size:18px;line-height:1.6}.cm-actions{display:flex;flex-wrap:wrap;gap:10px;margin:22px 0}.cm-actions a,.cm-actions button{display:inline-flex;align-items:center;min-height:46px;padding:0 16px;border:1px solid var(--ink);background:transparent;color:var(--ink);font:700 13px var(--font-ui);letter-spacing:.06em;text-transform:uppercase;text-decoration:none;cursor:pointer}.cm-actions .primary{background:var(--ink);color:var(--paper,#fff)}.cm-status{font-weight:700;min-height:1.4em}.cm-note{font-size:13px;color:var(--muted);border-top:1px solid var(--line);padding-top:14px;margin-top:26px}.cm-mast{border-bottom:1px solid var(--line);padding:12px 18px;display:flex;justify-content:space-between;align-items:center;gap:12px}.cm-mast img{width:clamp(170px,30vw,250px);height:auto;display:block}.cm-mast a.back{font:700 13px var(--font-ui);color:var(--accent);text-decoration:none}@media(max-width:480px){.cm-stats strong{font-size:24px}}</style>
</head><body>
<header class="cm-mast"><a href="/" aria-label="Rochdale Daily home"><img src="/assets/img/logo.png" width="1292" height="706" alt="Rochdale Daily — independent local news"></a><a class="back" href="/community/">Community</a></header>
<main class="cm">${body}</main>
<script defer src="/assets/js/cookie-consent.js"></script>
</body></html>`;
  return new Response(html, { status, headers: { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'public, max-age=60' } });
}

export async function onRequestGet({ params, request }) {
  const id = String(params.id || '').replace(/\.html$/i, '').toLowerCase();
  const board = `${SITE}/community/scaffolding-leaderboard`;
  const missing = () => page({
    title: 'Not on the board', description: 'This scaffolding is no longer on the Rochdale Daily leaderboard.',
    canonical: board, image: `${SITE}/assets/img/logo.png`, status: 404,
    body: '<p class="cm-kicker">Scaffolding Leaderboard</p><h1>Not on the board any more</h1><p class="cm-copy">It has probably come down. <a href="/community/scaffolding-leaderboard">See the current leaderboard</a>.</p>',
  });
  if (!/^scaffold-[a-z0-9-]{4,60}$/.test(id)) return missing();

  /* Read through the API so the rank and vote count match the board exactly. */
  let data;
  try {
    const response = await fetch(new URL(`/api/scaffolding?id=${encodeURIComponent(id)}`, request.url).toString());
    if (!response.ok) return missing();
    data = await response.json();
  } catch (_) {
    return missing();
  }
  const entry = data && data.entry;
  if (!entry) return missing();

  const canonical = `${board}/${id}`;
  const image = entry.hasImage ? `${SITE}/api/scaffolding?image=${encodeURIComponent(id)}` : `${SITE}/assets/img/logo.png`;
  const title = `${ordinal(data.rank)} on the Scaffolding Leaderboard: ${entry.building}, ${entry.street}`;
  const description = `Up since ${ukMonth(entry.upSince)} — ${entry.daysUp.toLocaleString('en-GB')} days and counting. Is it still up? Vote on the Rochdale Daily Scaffolding Leaderboard.`;
  const photo = entry.hasImage
    ? `<figure><img src="/api/scaffolding?image=${esc(encodeURIComponent(id))}" alt="Scaffolding at ${esc(entry.building)}, ${esc(entry.street)}" loading="eager"><figcaption>Photo: ${esc(entry.photoCredit || 'Rochdale Daily reader')}</figcaption></figure>`
    : '';
  const shareText = encodeURIComponent(`${entry.building} on ${entry.street} has had scaffolding up for ${entry.daysUp} days. Vote: ${canonical}`);
  const body = `<p class="cm-kicker">Scaffolding Leaderboard · ${esc(entry.area)}</p>
<h1>${esc(entry.building)}, ${esc(entry.street)}</h1>
<p class="cm-meta">Up since ${esc(ukMonth(entry.upSince))}${entry.lastConfirmed ? ` · Last confirmed still up ${esc(ukDate(entry.lastConfirmed))}` : ''}</p>
<div class="cm-stats"><div><strong>${esc(ordinal(data.rank))}</strong><span>of ${esc(data.total)}</span></div><div><strong>${esc(entry.daysUp.toLocaleString('en-GB'))}</strong><span>days up</span></div><div><strong id="vote-count">${esc(entry.votes)}</strong><span>votes</span></div></div>
${photo}
${entry.note ? `<p class="cm-copy">${esc(entry.note)}</p>` : ''}
<div class="cm-actions">
<button type="button" class="primary" id="vote"${data.votingOn ? '' : ' disabled'}>Still up — vote</button>
<a href="https://www.facebook.com/sharer/sharer.php?u=${encodeURIComponent(canonical)}" target="_blank" rel="noopener">Share on Facebook</a>
<a href="https://wa.me/?text=${shareText}" target="_blank" rel="noopener">Share on WhatsApp</a>
<button type="button" id="down">It’s come down</button>
</div>
<p class="cm-status" id="status" role="status">${data.votingOn ? '' : 'Voting is not switched on yet.'}</p>
<p><a href="/community/scaffolding-leaderboard">See the full leaderboard</a> · <a href="/community/scaffolding-leaderboard#submit">Add a building</a></p>
<p class="cm-note">Entries are sent in by readers and checked by the newsdesk. The leaderboard is a bit of fun about how long scaffolding stays up; it makes no claim about why, or about anyone responsible for the building. Something wrong? Email <a href="mailto:news@rochdaledaily.co.uk?subject=Scaffolding%20leaderboard%20${esc(encodeURIComponent(id))}">news@rochdaledaily.co.uk</a>.</p>
<script>(function(){var id=${JSON.stringify(id)},s=document.getElementById('status');function send(action,btn){btn.disabled=true;fetch('/api/scaffolding',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:action,id:id})}).then(function(r){return r.json();}).then(function(d){s.textContent=d.message||d.error||'';if(action==='vote'&&typeof d.votes==='number')document.getElementById('vote-count').textContent=d.votes;}).catch(function(){s.textContent='Could not reach the newsdesk. Try again.';btn.disabled=false;});}
document.getElementById('vote').addEventListener('click',function(){send('vote',this);});document.getElementById('down').addEventListener('click',function(){send('down',this);});})();</script>`;
  return page({ title, description, canonical, image, body });
}
