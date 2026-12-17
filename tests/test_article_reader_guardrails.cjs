'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const read = file => fs.readFileSync(file, 'utf8');

test('comments stay closed when another feed lacks the crime or police flag', async () => {
  const feeds = [
    [{ slug: 'case', category: 'news', title: 'Man injured after assault' },
     { slug: 'appeal', category: 'community', police_matter: true },
     { slug: 'court', category: 'courts' },
     { slug: 'hidden', category: 'news', requires_approval: true },
     { slug: 'sport', category: 'sport', title: 'Charity assault course' }],
    [{ slug: 'case', category: 'news' }, { slug: 'appeal', category: 'community' }]
  ];
  const records = new Map();
  const kv = {
    async get(key) { return records.get(key); },
    async put(key, value) { records.set(key, JSON.parse(value)); }
  };
  const context = {
    URL, Response,
    fetch: async () => ({ ok: true, json: async () => feeds.shift() })
  };
  vm.runInNewContext(read('functions/api/comments.js').replace(/export async function/g, 'async function'), context);
  const origin = 'https://rochdaledaily.co.uk';
  for (const slug of ['case', 'appeal', 'court', 'hidden', 'unknown', 'area:sport', 'constructor']) {
    assert.equal((await context.commentingAllowed(kv, origin, slug)).ok, false);
  }
  assert.equal((await context.commentingAllowed(kv, origin, 'sport')).ok, true);
  records.set('comments:case', [{ body: 'An old comment' }]);
  const request = { url: origin + '/api/comments?slug=case', headers: { get: () => null } };
  const reply = await context.onRequestGet({ request, env: { EVENTS_KV: kv } });
  const payload = await reply.json();
  assert.equal(payload.closed, true);
  assert.equal(payload.comments.length, 0);
  records.set('comments:counts', { case: 1, sport: 2 });
  const counts = await context.onRequestGet({
    request: { url: origin + '/api/comments?counts=1' }, env: { EVENTS_KV: kv }
  });
  assert.equal(JSON.stringify((await counts.json()).counts), '{"sport":2}');
});

test('a deferred newsletter prompt checks consent before counting and when showing', () => {
  const template = read('scraper/generate_pages.py').split('NEWSLETTER_MODAL = """')[1];
  const script = template.split('<script>')[1].split('</script>')[0];
  const events = {};
  const element = { hidden: true, style: {}, addEventListener() {}, focus() {} };
  let consent = false, reads = 0, writes = 0, timer;
  const listen = (name, handler) => { events[name] = handler; };
  const storage = {
    getItem(key) { reads++; return key === 'rd_visit_count' ? '1' : null; },
    setItem() { writes++; }
  };
  const window = {
    addEventListener: listen, rdPersonalisationConsent: () => consent,
    sessionStorage: storage, localStorage: storage
  };
  const document = {
    readyState: 'loading', body: { classList: { contains: () => true } },
    getElementById: () => element, addEventListener: listen, removeEventListener() {}
  };
  vm.runInNewContext(script, { window, document, setTimeout: callback => { timer = callback; } });
  events.DOMContentLoaded();
  assert.equal(reads + writes, 0);
  consent = true;
  events['rd:consent']();
  events['rd:consent']();
  assert.equal(writes, 1);
  const count = reads;
  consent = false;
  events['rd:consent']();
  timer();
  assert.equal(element.hidden, true);
  assert.equal(reads, count);
  assert.equal(writes, 1);
});

test('the early recommendation strip omits future, duplicated and crime stories', async () => {
  const paragraphs = [{ tagName: 'P', insertAdjacentElement: (_, box) => { inserted = box; } }];
  let inserted;
  const copy = { querySelector: () => null, children: paragraphs };
  const document = {
    querySelector: selector => selector === '.article-copy' ? copy :
      selector.includes('article:section') ? { content: 'News' } : null,
    createElement: () => ({ setAttribute() {} }), getElementById: () => null, head: { appendChild() {} }
  };
  const stamp = new Date(Date.now() - 1000).toISOString();
  const match = { slug: 'local', category: 'news', title: 'Local festival', published_at: stamp };
  const articles = [
    match, match, { ...match, slug: 'case', title: 'Man injured after assault' },
    { ...match, slug: 'sports', category: 'sport' },
    { ...match, slug: 'later', published_at: new Date(Date.now() + 3600000).toISOString() }
  ];
  const fetch = async () => ({ ok: true, json: async () => ({ articles }) });
  vm.runInNewContext(read('assets/js/read-next.js'), {
    window: { matchMedia: () => ({ matches: false }) }, document, fetch, location: { pathname: '/articles/here' }
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal((inserted.innerHTML.match(/href=/g) || []).length, 1);
  assert.match(inserted.innerHTML, /\/articles\/local"/);
});
