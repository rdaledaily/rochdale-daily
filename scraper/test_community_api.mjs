// node --test scraper/test_community_api.mjs
// Community hub APIs: Scaffolding Leaderboard (functions/api/scaffolding.js),
// Spotted: new business (functions/api/spotted.js), their share pages, and
// the newsdesk's scheduled release used by This week in court.
// KV is an in-memory Map; D1 is a real SQLite database (node:sqlite) behind
// the same prepare/bind/run/first/all/batch surface Cloudflare exposes.
import test from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import * as scaffolding from '../functions/api/scaffolding.js';
import * as spotted from '../functions/api/spotted.js';
import * as newsdesk from '../functions/api/newsdesk.js';
import { onRequestGet as bizPage } from '../functions/community/new-businesses/[id].js';
import { onRequestGet as scaffoldPage } from '../functions/community/scaffolding-leaderboard/[id].js';

function fakeD1() {
  const db = new DatabaseSync(':memory:');
  const statement = (sql, args = []) => ({
    bind: (...values) => statement(sql, values),
    run: async () => { const info = db.prepare(sql).run(...args); return { meta: { changes: Number(info.changes) } }; },
    first: async () => db.prepare(sql).get(...args) || null,
    all: async () => ({ results: db.prepare(sql).all(...args) }),
    _sql: sql, _args: args,
  });
  return {
    prepare: (sql) => statement(sql),
    batch: async (list) => list.map((s) => (/^\s*select/i.test(s._sql)
      ? { results: db.prepare(s._sql).all(...s._args) }
      : (db.prepare(s._sql).run(...s._args), { results: [] }))),
  };
}
function fakeKV() {
  const store = new Map();
  return {
    store,
    get: async (key, opts) => (store.has(key) ? (opts && opts.type === 'json' ? JSON.parse(store.get(key)) : store.get(key)) : null),
    put: async (key, value) => { store.set(key, String(value)); },
    delete: async (key) => { store.delete(key); },
  };
}
const TOKEN = 'desk-key-123';
function makeEnv({ d1 = true } = {}) {
  return { EVENTS_KV: fakeKV(), EVENTS_ADMIN_TOKEN: TOKEN, EVENTS_IP_SALT: 'salt', ...(d1 ? { STORY_VIEWS_DB: fakeD1() } : {}) };
}
const base = 'https://rochdaledaily.co.uk';
function req(path, { body, admin = false, ip = '203.0.113.7', method } = {}) {
  const headers = { 'content-type': 'application/json', 'cf-connecting-ip': ip };
  if (admin) headers['x-admin-token'] = TOKEN;
  return new Request(base + path, { method: method || (body ? 'POST' : 'GET'), headers, body: body ? JSON.stringify(body) : undefined });
}
const jpeg = 'data:image/jpeg;base64,' + Buffer.from([0xff, 0xd8, 0xff, 0xe0, 1, 2, 3, 0xff, 0xd9]).toString('base64');
const thisMonth = new Date().toISOString().slice(0, 7);
const today = new Date().toISOString().slice(0, 10);

/* ------------------------------------------------------------ scaffolding */

const scaffold = {
  building: 'The old Co-op building', street: 'Yorkshire Street', area: 'Central Rochdale',
  upSince: '2024-03', note: 'Up for roof repairs.', name: 'Jo', contact: 'jo@example.com', consent: true,
};

test('scaffolding: a submission is held, private, and never public until approved', async () => {
  const env = makeEnv();
  const r = await scaffolding.onRequestPost({ env, request: req('/api/scaffolding', { body: scaffold }) });
  assert.equal(r.status, 201);
  const pub = await (await scaffolding.onRequestGet({ env, request: req('/api/scaffolding') })).json();
  assert.deepEqual(pub.entries, []);
  assert.equal((await scaffolding.onRequestGet({ env, request: req('/api/scaffolding?queue=pending') })).status, 401);
  const q = await (await scaffolding.onRequestGet({ env, request: req('/api/scaffolding?queue=pending', { admin: true }) })).json();
  assert.equal(q.pending.length, 1);
  assert.equal(q.pending[0].upSince, '2024-03-01');
  assert.equal(q.pending[0].contact, 'jo@example.com');
});

test('scaffolding: validation refuses missing fields, future dates, bad photos and unconsented photos', async () => {
  const env = makeEnv();
  const post = (b, ip) => scaffolding.onRequestPost({ env, request: req('/api/scaffolding', { body: b, ip }) });
  assert.equal((await post({ ...scaffold, street: '' }, '1.1.1.1')).status, 400);
  assert.equal((await post({ ...scaffold, upSince: '2099-01' }, '1.1.1.2')).status, 400);
  assert.equal((await post({ ...scaffold, upSince: 'last year' }, '1.1.1.3')).status, 400);
  assert.equal((await post({ ...scaffold, consent: false }, '1.1.1.4')).status, 400);
  assert.equal((await post({ ...scaffold, image: 'data:text/html;base64,PHNjcmlwdD4=' }, '1.1.1.5')).status, 400);
  assert.equal((await post({ ...scaffold, image: jpeg }, '1.1.1.6')).status, 400); // no photoConsent
  assert.equal((await post({ ...scaffold, upSince: thisMonth }, '1.1.1.7')).status, 201);
});

test('scaffolding: three submissions an hour per connection, honeypot swallowed silently', async () => {
  const env = makeEnv();
  const post = (b) => scaffolding.onRequestPost({ env, request: req('/api/scaffolding', { body: b, ip: '9.9.9.9' }) });
  for (let i = 0; i < 3; i += 1) assert.equal((await post({ ...scaffold, street: `Street ${i}` })).status, 201);
  assert.equal((await post({ ...scaffold, street: 'Street 4' })).status, 429);
  const env2 = makeEnv();
  const r = await scaffolding.onRequestPost({ env: env2, request: req('/api/scaffolding', { body: { ...scaffold, website: 'http://spam' } }) });
  assert.equal(r.status, 201);
  assert.equal(env2.EVENTS_KV.store.has('scaffold:pending'), false);
});

async function liveEntry(env, extra = {}) {
  await scaffolding.onRequestPost({ env, request: req('/api/scaffolding', { body: { ...scaffold, ...extra }, ip: String(Math.random()) }) });
  const q = await (await scaffolding.onRequestGet({ env, request: req('/api/scaffolding?queue=pending', { admin: true }) })).json();
  const id = q.pending[0].id;
  const a = await scaffolding.onRequestPost({ env, request: req('/api/scaffolding', { body: { action: 'approve', id, upSince: extra.approveSince || '' }, admin: true }) });
  assert.equal(a.status, 200);
  return id;
}

test('scaffolding: approval publishes without the contact details; the editor can correct the date', async () => {
  const env = makeEnv();
  const id = await liveEntry(env, { approveSince: '2023-11-14' });
  const pub = await (await scaffolding.onRequestGet({ env, request: req('/api/scaffolding') })).json();
  assert.equal(pub.entries.length, 1);
  const e = pub.entries[0];
  assert.equal(e.id, id);
  assert.equal(e.upSince, '2023-11-14');
  assert.ok(e.daysUp > 365);
  for (const secret of ['contact', 'name']) assert.equal(secret in e, false, `${secret} leaked`);
  assert.equal(pub.votingOn, true);
});

test('scaffolding: one vote per reader per building per day; votes rank the board', async () => {
  const env = makeEnv();
  const older = await liveEntry(env, { building: 'Older', approveSince: '2020-01-01' });
  const newer = await liveEntry(env, { building: 'Newer', approveSince: '2025-01-01' });
  // With no votes, longest-standing ranks first.
  let pub = await (await scaffolding.onRequestGet({ env, request: req('/api/scaffolding') })).json();
  assert.deepEqual(pub.entries.map((e) => e.building), ['Older', 'Newer']);
  const vote = (id, ip) => scaffolding.onRequestPost({ env, request: req('/api/scaffolding', { body: { action: 'vote', id }, ip }) }).then((r) => r.json());
  const first = await vote(newer, '10.0.0.1');
  assert.equal(first.counted, true);
  assert.equal(first.votes, 1);
  const again = await vote(newer, '10.0.0.1');
  assert.equal(again.counted, false);
  assert.equal(again.votes, 1);
  await vote(newer, '10.0.0.2');
  await vote(older, '10.0.0.3');
  pub = await (await scaffolding.onRequestGet({ env, request: req('/api/scaffolding') })).json();
  assert.deepEqual(pub.entries.map((e) => [e.building, e.votes]), [['Newer', 2], ['Older', 1]]);
  assert.equal(pub.entries[0].lastConfirmed.length, 10);
  // A vote for something not on the board is refused.
  const ghost = await scaffolding.onRequestPost({ env, request: req('/api/scaffolding', { body: { action: 'vote', id: 'scaffold-nope-1234' } }) });
  assert.equal(ghost.status, 404);
});

test('scaffolding: without the D1 binding voting says so plainly; the board still loads', async () => {
  const env = makeEnv({ d1: false });
  const id = await liveEntry(env);
  const r = await scaffolding.onRequestPost({ env, request: req('/api/scaffolding', { body: { action: 'vote', id } }) });
  assert.equal(r.status, 503);
  assert.match((await r.json()).error, /not switched on/);
  const pub = await (await scaffolding.onRequestGet({ env, request: req('/api/scaffolding') })).json();
  assert.equal(pub.votingOn, false);
  assert.equal(pub.entries.length, 1);
});

test('scaffolding: come-down reports reach the editor only; retire removes the entry and its photo', async () => {
  const env = makeEnv();
  const id = await liveEntry(env, { image: jpeg, photoConsent: true });
  assert.ok(env.EVENTS_KV.store.has('scaffold:image:' + id));
  const img = await scaffolding.onRequestGet({ env, request: req('/api/scaffolding?image=' + id) });
  assert.equal(img.status, 200);
  assert.equal(img.headers.get('content-type'), 'image/jpeg');
  await scaffolding.onRequestPost({ env, request: req('/api/scaffolding', { body: { action: 'down', id }, ip: '7.7.7.7' }) });
  await scaffolding.onRequestPost({ env, request: req('/api/scaffolding', { body: { action: 'down', id }, ip: '7.7.7.7' }) });
  const pub = await (await scaffolding.onRequestGet({ env, request: req('/api/scaffolding') })).json();
  assert.equal('comeDownReports' in pub.entries[0], false);
  const adm = await (await scaffolding.onRequestGet({ env, request: req('/api/scaffolding', { admin: true }) })).json();
  assert.equal(adm.entries[0].comeDownReports, 1);
  // Not the editor: the moderation actions are not available.
  const sneaky = await scaffolding.onRequestPost({ env, request: req('/api/scaffolding', { body: { action: 'retire', id } }) });
  assert.notEqual(sneaky.status, 200);
  assert.equal((await scaffolding.onRequestGet({ env, request: req('/api/scaffolding') }).then((r) => r.json())).entries.length, 1);
  await scaffolding.onRequestPost({ env, request: req('/api/scaffolding', { body: { action: 'retire', id }, admin: true }) });
  assert.equal((await scaffolding.onRequestGet({ env, request: req('/api/scaffolding') }).then((r) => r.json())).entries.length, 0);
  assert.equal(env.EVENTS_KV.store.has('scaffold:image:' + id), false);
});

test('scaffolding: an unapproved photo is not reachable by the public', async () => {
  const env = makeEnv();
  await scaffolding.onRequestPost({ env, request: req('/api/scaffolding', { body: { ...scaffold, image: jpeg, photoConsent: true } }) });
  const id = [...env.EVENTS_KV.store.keys()].find((k) => k.startsWith('scaffold:image:')).slice('scaffold:image:'.length);
  assert.equal((await scaffolding.onRequestGet({ env, request: req('/api/scaffolding?image=' + id) })).status, 404);
  const adm = await scaffolding.onRequestGet({ env, request: req('/api/scaffolding?image=' + id, { admin: true }) });
  assert.equal(adm.status, 200);
  assert.equal(adm.headers.get('cache-control'), 'no-store');
});

/* --------------------------------------------------------- new businesses */

const biz = {
  businessName: "Maria's Bakery", street: 'Drake Street', area: 'Central Rochdale', kind: 'food',
  openedOn: today, writeUp: 'A family bakery selling bread, cakes and Portuguese custard tarts, open six days a week.',
  link: 'facebook.com/mariasbakery', role: 'owner', name: 'Maria', contact: '07700 900000',
  image: jpeg, photoConsent: true, consent: true,
};

test('spotted: a photo, an opening date and a proper write-up are required', async () => {
  const env = makeEnv();
  const post = (b, ip) => spotted.onRequestPost({ env, request: req('/api/spotted', { body: b, ip }) });
  assert.equal((await post({ ...biz, image: '' }, 'a')).status, 400);
  assert.equal((await post({ ...biz, photoConsent: false }, 'b')).status, 400);
  assert.equal((await post({ ...biz, openedOn: '2019-01-01' }, 'c')).status, 400);
  assert.equal((await post({ ...biz, writeUp: 'Nice shop.' }, 'd')).status, 400);
  assert.equal((await post({ ...biz, kind: 'casino' }, 'e')).status, 400);
  assert.equal((await post({ ...biz, role: 'landlord' }, 'f')).status, 400);
  assert.equal((await post(biz, 'g')).status, 201);
  assert.equal((await post(biz, 'h')).status, 409); // same business already waiting
});

test('spotted: links are normalised to https and javascript: links are dropped', async () => {
  const env = makeEnv();
  await spotted.onRequestPost({ env, request: req('/api/spotted', { body: { ...biz, link: 'javascript:alert(1)' }, ip: 'x1' }) });
  await spotted.onRequestPost({ env, request: req('/api/spotted', { body: { ...biz, businessName: 'Second', link: 'http://example.co.uk/page' }, ip: 'x2' }) });
  const q = await (await spotted.onRequestGet({ env, request: req('/api/spotted?queue=pending', { admin: true }) })).json();
  const byName = Object.fromEntries(q.pending.map((p) => [p.businessName, p.link]));
  assert.equal(byName["Maria's Bakery"], '');
  assert.equal(byName.Second, 'https://example.co.uk/page');
});

test('spotted: approval publishes the editor-tidied write-up and hides private details', async () => {
  const env = makeEnv();
  await spotted.onRequestPost({ env, request: req('/api/spotted', { body: biz }) });
  assert.equal((await (await spotted.onRequestGet({ env, request: req('/api/spotted') })).json()).items.length, 0);
  const q = await (await spotted.onRequestGet({ env, request: req('/api/spotted?queue=pending', { admin: true }) })).json();
  const id = q.pending[0].id;
  assert.match(id, /^spotted-marias-bakery-[a-z0-9]{6}$/);
  // A reader cannot moderate.
  assert.equal((await spotted.onRequestPost({ env, request: req('/api/spotted', { body: { action: 'approve', id } }) })).status, 401);
  await spotted.onRequestPost({ env, request: req('/api/spotted', { body: { action: 'approve', id, writeUp: 'Tidied by the editor.' }, admin: true }) });
  const items = (await (await spotted.onRequestGet({ env, request: req('/api/spotted') })).json()).items;
  assert.equal(items.length, 1);
  assert.equal(items[0].writeUp, 'Tidied by the editor.');
  for (const secret of ['contact', 'submitterName']) assert.equal(secret in items[0], false, `${secret} leaked`);
  const img = await spotted.onRequestGet({ env, request: req('/api/spotted?image=' + id) });
  assert.equal(img.status, 200);
  assert.deepEqual([...new Uint8Array(await img.arrayBuffer())].slice(0, 3), [0xff, 0xd8, 0xff]);
});

test('spotted share page: og:image is the shop photo, text is escaped, unknown ids 404', async () => {
  const env = makeEnv();
  await spotted.onRequestPost({ env, request: req('/api/spotted', { body: { ...biz, businessName: 'Tom & <b>Jerry</b>' } }) });
  const q = await (await spotted.onRequestGet({ env, request: req('/api/spotted?queue=pending', { admin: true }) })).json();
  const id = q.pending[0].id;
  await spotted.onRequestPost({ env, request: req('/api/spotted', { body: { action: 'approve', id }, admin: true }) });
  const page = await bizPage({ params: { id }, env });
  assert.equal(page.status, 200);
  const html = await page.text();
  assert.match(html, new RegExp(`og:image" content="https://rochdaledaily.co.uk/api/spotted\\?image=${id}"`));
  assert.ok(html.includes('Tom &amp; &lt;b&gt;Jerry&lt;/b&gt;'));
  assert.ok(!html.includes('<b>Jerry</b>'));
  assert.ok(!html.includes('07700'));
  assert.equal((await bizPage({ params: { id: 'spotted-nothing-here' }, env })).status, 404);
  assert.equal((await bizPage({ params: { id: '../../etc' }, env })).status, 404);
});

test('scaffolding share page: rank, days and vote count come from the API', async () => {
  const env = makeEnv();
  const id = await liveEntry(env, { approveSince: '2022-06-01' });
  globalThis.fetch = async (url) => scaffolding.onRequestGet({ env, request: new Request(url) });
  const page = await scaffoldPage({ params: { id }, request: req('/community/scaffolding-leaderboard/' + id) });
  assert.equal(page.status, 200);
  const html = await page.text();
  assert.match(html, /1st on the Scaffolding Leaderboard: The old Co-op building, Yorkshire Street/);
  assert.match(html, /noindex,follow/);
  assert.ok(!html.includes('jo@example.com'));
  const gone = await scaffoldPage({ params: { id: 'scaffold-gone-1234' }, request: req('/x') });
  assert.equal(gone.status, 404);
});

/* --------------------------------------------- newsdesk scheduled release */

const edition = {
  title: 'This week in court: Rochdale borough cases, week beginning 7 December 2026',
  slug: 'this-week-in-court-2026-12-07', excerpt: '2 cases due this week involving people from the Rochdale borough.',
  body: 'Intro.\n\nDue in court this week\n\nA person, 30, of Rochdale, is due before Manchester and Salford Magistrates\' Court.',
  category: 'crime', area: 'rochdale', image_url: 'assets/img/cards/this-week-in-court.jpg',
  series: 'this-week-in-court', tags: ['court', 'this-week-in-court'],
};

test('newsdesk: a scheduled item stays out of the drain until due, and carries its release time', async () => {
  const env = makeEnv();
  const releaseAt = new Date(Date.now() + 3 * 86400000).toISOString();
  const r = await newsdesk.onRequestPost({ env, request: req('/api/newsdesk', { body: { ...edition, release_at: releaseAt }, admin: true }) });
  assert.equal(r.status, 201);
  const drain = await (await newsdesk.onRequestGet({ env, request: req('/api/newsdesk?queue=pending', { admin: true }) })).json();
  assert.equal(drain.pending.length, 0);
  assert.equal(drain.scheduled, 1);
  const all = await (await newsdesk.onRequestGet({ env, request: req('/api/newsdesk?all=1', { admin: true }) })).json();
  assert.equal(all.pending.length, 1);
  const art = all.pending[0].article;
  assert.equal(art.published_at, releaseAt);
  assert.equal(art.series, 'this-week-in-court');
  assert.deepEqual(art.tags, ['court', 'this-week-in-court']);
  // Once due (simulated by rewriting the stored release time), the drain sees it.
  const stored = JSON.parse(env.EVENTS_KV.store.get('newsdesk:pending'));
  stored[0].release_at = new Date(Date.now() - 1000).toISOString();
  env.EVENTS_KV.store.set('newsdesk:pending', JSON.stringify(stored));
  const due = await (await newsdesk.onRequestGet({ env, request: req('/api/newsdesk?queue=pending', { admin: true }) })).json();
  assert.equal(due.pending.length, 1);
});

test('newsdesk: release beyond 14 days refused; cancel withdraws; long court bodies survive', async () => {
  const env = makeEnv();
  const far = new Date(Date.now() + 20 * 86400000).toISOString();
  assert.equal((await newsdesk.onRequestPost({ env, request: req('/api/newsdesk', { body: { ...edition, release_at: far }, admin: true }) })).status, 400);
  const long = 'Case line.\n\n'.repeat(1000); // ~12,000 characters
  const ok = await newsdesk.onRequestPost({ env, request: req('/api/newsdesk', { body: { ...edition, body: long }, admin: true }) });
  assert.equal(ok.status, 201);
  const all = await (await newsdesk.onRequestGet({ env, request: req('/api/newsdesk?all=1', { admin: true }) })).json();
  assert.ok(all.pending[0].article.body.length > 11000);
  const c = await newsdesk.onRequestPost({ env, request: req('/api/newsdesk', { body: { action: 'cancel', id: edition.slug }, admin: true }) });
  assert.equal(c.status, 200);
  assert.equal((await (await newsdesk.onRequestGet({ env, request: req('/api/newsdesk?all=1', { admin: true }) })).json()).pending.length, 0);
  // Cancelling is editor-only.
  assert.equal((await newsdesk.onRequestPost({ env, request: req('/api/newsdesk', { body: { action: 'cancel', id: 'x' } }) })).status, 401);
});
