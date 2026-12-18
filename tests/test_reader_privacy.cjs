'use strict';
// node --test tests/test_reader_privacy.cjs  (no network or installed packages)
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function reader(values = {}, session = {}) {
  const storage = data => ({
    getItem: key => data[key] ?? null,
    setItem: (key, value) => { data[key] = String(value); },
    removeItem: key => { delete data[key]; },
    key: n => Object.keys(data)[n], get length() { return Object.keys(data).length; }
  });
  function element(tag) {
    const listeners = {};
    return {
      tag, children: [], style: {}, classList: { toggle() {}, add() {} },
      addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
      dispatchEvent(event) { for (const fn of new Set(listeners[event.type] || [])) fn.call(this, event); },
      click() { this.dispatchEvent({ type: 'click' }); },
      appendChild(node) { this.children.push(node); },
      querySelector(type) { return this.children.find(n => n.tag === type) || null; },
      querySelectorAll() { return []; },
      getAttribute(key) { return this[key]; }, setAttribute(key, value) { this[key] = value; },
      contains() { return false; }, focus() {},
      set textContent(value) { this.children = []; this.text = value; },
      get textContent() { return this.text; }
    };
  }
  const ids = {};
  for (const id of ['cookie-banner', 'cookie-options', 'cookie-accept', 'cookie-decline',
    'cookie-save', 'cookie-returns', 'cookie-stats', 'since-last']) ids[id] = element(id);
  const document = Object.assign(element('document'), {
    createElement: element, getElementById: id => ids[id],
    head: element('head'), body: element('body'), referrer: '', cookie: ''
  });
  const loc = { pathname: '/', hostname: 'rochdaledaily.co.uk', search: '',
    origin: 'https://rochdaledaily.co.uk', reload() { loc.reloaded = true; } };
  const context = Object.assign(element('window'), {
    document, location: loc, localStorage: storage(values), sessionStorage: storage(session),
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } }
  });
  context.window = context;
  function run(name) {
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '..', 'assets/js', name + '.js'), 'utf8'), context);
  }
  return { run, context, ids, values, session, document, scripts: document.head.children };
}

test('first visit and refusal never turn on optional features', () => {
  for (const choice of [null, 'essential-only', 'corrupt']) {
    const { run, context, values, scripts } = reader({ 'rd-cookie-choice': choice, rd_last_visit: '1' });
    run('cookie-consent'); run('retention');
    context.dispatchEvent({ type: 'pagehide' });
    assert.equal(scripts.length, 0);
    assert.equal(context.rdCookieConsent(), false);
    assert.equal(context.rdPersonalisationConsent(), false);
    assert.equal(values.rd_last_visit, undefined);
    assert.equal(values.rd_visit_days, undefined);
  }
});

test('visit highlights work independently, ignore republished, future or duplicate headlines, and clear on withdrawal', () => {
  const now = Date.now();
  const { run, context, ids, values, scripts } = reader({
    'rd-cookie-choice': 'returns-v2', rd_last_visit: String(now - 3600000), rd_visit_days: '{}'
  });
  run('cookie-consent'); run('retention');
  const story = { slug: 'local', title: 'New <local> story', published_at: new Date(now - 5000).toISOString() };
  context.dispatchEvent({ type: 'rd:feed', detail: [story, story,
    { ...story, slug: '../foreign' },
    { ...story, slug: 'old', first_published_at: new Date(now - 86400000).toISOString() },
    { ...story, slug: 'future', published_at: new Date(now + 3600000).toISOString() }
  ] });
  assert.equal(scripts.length, 0);
  assert.ok(values.rd_last_visit);
  const details = ids['since-last'].querySelector('details');
  assert.match(details.querySelector('summary').textContent, /^1 new story/);
  const link = details.querySelector('ul').children[0].children[0];
  assert.equal(link.href, '/articles/local');
  assert.equal(link.textContent, story.title);
  ids['cookie-decline'].click();
  context.dispatchEvent({ type: 'pagehide' });
  assert.equal(ids['since-last'].hidden, true);
  assert.equal(values.rd_last_visit, undefined);
});

test('analytics-only counts a success, never a submit attempt, and stops across tabs', () => {
  const { run, context, document, ids, values, scripts, session } = reader({ rd_my_ward: 'ward' });
  run('cookie-consent'); run('retention');
  ids['cookie-stats'].checked = true;
  ids['cookie-save'].click();
  assert.equal(values.rd_last_visit, undefined);
  assert.equal(scripts.length, 1);
  assert.match(scripts[0].src, /googletagmanager/);
  ids['cookie-accept'].click();
  assert.equal(scripts.length, 1);
  assert.ok(values.rd_last_visit);
  document.dispatchEvent({ type: 'submit', target: { id: 'newsletter-form' } });
  assert.equal(values.rd_newsletter_done, undefined);
  assert.equal(context.dataLayer.length, 2);
  document.dispatchEvent({ type: 'rd:newsletter-saved' });
  assert.equal(context.dataLayer[2][1], 'newsletter_signup');
  assert.equal(values.rd_newsletter_done, '1');
  session['rd_read_next_closed:/a'] = '1';
  session.rd_visit_count = '2';
  values['rd-cookie-choice'] = 'essential-only';
  context.dispatchEvent({ type: 'storage', key: 'rd-cookie-choice' });
  context.rdTrack('after_withdrawal');
  assert.equal(context.dataLayer.length, 3);
  assert.equal(context['ga-disable-G-FGW8TMCXBD'], true);
  assert.equal(context.location.reloaded, true);
  assert.equal(values.rd_last_visit, undefined);
  assert.equal(values.rd_my_ward, 'ward');
  assert.equal(values.rd_newsletter_done, '1');
  assert.equal(Object.keys(session).length, 0);
});

test('poll visits stay anonymous and the server vote count is displayed once', () => {
  const { run, context, ids, values, document } = reader();
  const host = ids['community-poll'] = document.createElement('div');
  const button = document.createElement('button'), vote = document.createElement('button');
  button.setAttribute('data-poll-option', 'a');
  host.querySelectorAll = () => [button];
  host.querySelector = () => vote;
  const calls = [];
  let refresh;
  context.setInterval = fn => { refresh = fn; };
  context.XMLHttpRequest = class {
    open(method, url) { calls.push({ method, url }); }
    setRequestHeader() {}
    send(body) {
      const n = body ? 2 : 1;
      this.responseText = JSON.stringify({
        poll: { id: 'p', options: [{ id: 'a', label: 'Choice A' }] },
        state: { open: true }, results: { total: n, options: [{ id: 'a', label: 'Choice A', votes: n, percentage: 100 }] },
        voted_for: body ? 'a' : null
      });
      this.readyState = 4;
      this.status = 200;
      this.onreadystatechange();
    }
  };
  run('community-poll-v2');
  assert.equal(Object.keys(values).length, 0);
  assert.equal(calls[0].url.includes('voter_id'), false);
  document.hidden = true;
  refresh();
  assert.equal(calls.length, 1);
  document.hidden = false;
  button.click(); vote.click();
  assert.equal(calls[1].method, 'POST');
  assert.ok(values['rd-community-poll-voter-poll']);
  assert.match(host.innerHTML, /rd-poll-total">2 votes</);
});

test('an earlier blanket "Accept" counts as analytics consent only, and is migrated', () => {
  const { run, context, values, scripts } = reader({ 'rd-cookie-choice': 'optional-accepted', rd_last_visit: '1' });
  run('cookie-consent'); run('retention');
  context.dispatchEvent({ type: 'pagehide' });
  assert.equal(context.rdCookieConsent(), true);
  assert.equal(context.rdPersonalisationConsent(), false);
  assert.equal(values['rd-cookie-choice'], 'analytics-v2');
  assert.equal(scripts.length, 1);
  assert.match(scripts[0].src, /googletagmanager/);
  assert.equal(values.rd_last_visit, undefined);
});

test('Ahrefs Web Analytics is never loaded by the consent script', () => {
  const source = fs.readFileSync(path.join(__dirname, '..', 'assets/js/cookie-consent.js'), 'utf8');
  assert.doesNotMatch(source, /analytics\.ahrefs\.com/);
});

test('every page gets the cookieless Ahrefs tag from the edge, once', async () => {
  const { HEAD_SNIPPETS } = await import('../functions/_middleware.js');
  assert.equal(HEAD_SNIPPETS.length, 1);
  assert.match(HEAD_SNIPPETS[0], /^<script src="https:\/\/analytics\.ahrefs\.com\/analytics\.js" data-key="ig\/keOifB1InzE7s\+tP1oQ" async><\/script>$/);
});
