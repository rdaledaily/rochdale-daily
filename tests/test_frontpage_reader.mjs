import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { onRequest } from '../functions/articles/frontpage.json.js';

const html = readFileSync('index.html', 'utf8');
const published_at = '2026-01-01T00:00:00Z';
const item = { slug: 'rochdale', title: 'Rochdale story', published_at, content_html: '<p>Rochdale</p>',
  core_fact_check: { status: 'passed' }, context_research: [{ scratch: 'private notes' }] };
const edition = {
  articles: [item, ...['blocked','held','draft','future','hidden'].map(slug => ({
    ...item, slug, hidden: slug === 'hidden', status: slug === 'draft' ? 'draft' : 'published',
    published_at: slug === 'future' ? '2999-01-01T00:00:00Z' : published_at
  }))],
  events: [{ ...item, slug: 'blocked' }, { ...item, slug: 'fete', category: 'events', manual_event: true }],
  source_quality_guard: { held_slugs: ['held'] }
};
async function run(view, input = JSON.stringify(edition)) {
  const env = { ASSETS: { fetch: async url => {
    const path = new URL(url).pathname;
    if (path === '/articles/frontpage.json') return new Response(input);
    if (path === '/story_blocklist.json') return Response.json({slugs: ['blocked']});
    return new Response('', {status: 404});
  } } };
  return onRequest({ env, request: new Request('https://example.org/articles/frontpage.json?view=' + view) });
}

test('compact cards and alerts honour publication rules without leaking research', async () => {
  const full = await (await run('')).json();
  const cards = await (await run('cards')).json();
  const alerts = await (await run('alerts')).json();
  for (const data of [full, cards, alerts]) {
    assert.deepEqual(data.articles.map(a => a.slug), ['rochdale']);
    assert.equal(data.count, 1);
  }
  assert.equal(full.articles[0].core_fact_check.status, 'passed');
  assert.equal(cards.articles[0].frontpage_rank, 0);
  assert.deepEqual(cards.events.map(e => e.slug), ['fete']);
  assert.equal(cards.events[0].manual_event, true);
  assert.ok(!JSON.stringify(cards).includes('private notes'));
  assert.equal(alerts.articles[0].content_html, undefined);
  assert.equal(alerts.events, undefined);
  assert.equal((await run('cards','{')).status, 503);
  assert.equal((await run('cards','[]')).status, 503);
});

function slice(start, end) {
  const i = html.indexOf(start), j = html.indexOf(end, i + 1);
  assert.ok(i >= 0 && j > i, start);
  return html.slice(i, j);
}
const code = slice('    const STOCK_IMAGES =','    const placeholderImage') +
  slice('    let stories = [];', '    let breakingTickerFrame') +
  slice('    async function readNews(', '    const eventImages =') +
  slice('    const contextRequiredPlaceNames', '    function filteredStories()') +
  slice('    function eventTagsForStory(', '    function renderEvents(');

test('first load and alerts share one request, failed refresh preserves the news', async () => {
  const urls = [], win = { dispatchEvent() {} };
  const api = new Function('window','fetch','document','CustomEvent',code +
    'function renderEvents(){} function renderTopStories(){} function renderNewsGrid(){}' +
    'function renderMobileSections(){} function applyFilterFromUrl(){} function setBreakingTicker(){}' +
    'return {loadArticleFeed,prepareStories,eventTagsForStory};'
  )(win, async url => {
    urls.push(url);
    return urls.length === 1 ? run('cards') : new Response('offline', {status: 503});
  }, {getElementById() {}, querySelector() {}, readyState: 'complete'}, class {});
  const loaded = api.loadArticleFeed();
  const alerts = win.ROCHDALE_DAILY.headlines();
  assert.equal(await loaded, true);
  assert.equal((await alerts)[0].title, item.title);
  assert.deepEqual(urls, ['/articles/frontpage.json?view=cards']);
  assert.equal(await api.loadArticleFeed(), false);
  assert.equal((await win.ROCHDALE_DAILY.headlines())[0].title, item.title);
  assert.equal(api.prepareStories([{ ...item, slug: '../breaking/safe' }])[0].slug, '../breaking/safe');
  assert.equal(api.prepareStories([{ ...item, slug: '../private/bad' }]).length, 0);
  const event = { ...item, source_kind: 'event', category: 'events', title: 'Wardle fair',
    event_location: 'Wardle Club', manual_event: true, event_start_at: '2999-01-01T10:00:00Z',
    excerpt: 'Entry is free. Book online.', content_html: '', source_url: 'javascript:bad' };
  const [card] = api.prepareStories([event]);
  assert.equal(card.sourceUrl, '');
  assert.ok(api.eventTagsForStory(card, new Date()).includes('free'));
  assert.equal(api.prepareStories([{...event, title:'Virtual book club'}]).length, 0);
});

test('the delivered ad bundle cannot replace the event grid or reload the homepage', async () => {
  const { onRequest: assets } = await import('../functions/assets/_middleware.js');
  const result = await assets({request: new Request('https://example.org/assets/ads.js'),
    next: async () => new Response(readFileSync('assets/ads.js', 'utf8'))});
  const bundle = await result.text();
  assert.doesNotMatch(bundle, /window\.(?:renderEvents|eventTagsForStory|isCurrentOrFutureEvent)\s*=|whats-on-community-fix|loadArticleFeed\(/);
  assert.match(bundle, /democracy-hover/);
  const legacy = readFileSync('assets/whats-on-community-fix.js', 'utf8');
  new Function('eventStories', legacy)([]);
});

test('the event grid uses its own feed even when there are no news records', () => {
  const grid = {};
  const script = code + slice('    function renderEvents(', '    function reportBoxMarkup(') +
    slice('    const areaLabels =', '    function areaLabel(') +
    slice('    function areaLabel(', '\n    }') + '\n    }\n' +
    (code.includes('const formatEventDate') ? '' : slice('    const formatEventDate', '    // Tidy the credit')) +
    (code.includes('let communityEvents') ? '' : 'let communityEvents = [];') +
    'return rows => { if (rows) { feedReady = true; eventStories = prepareStories(rows); } renderEvents("week"); };';
  const show = new Function('window', 'document', script)({}, {getElementById: () => grid});
  assert.doesNotMatch(html, /^\s+renderEvents\(\);/m);
  grid.innerHTML = '<a href="/articles/dated-fallback">Fair</a>';
  show(null);
  assert.match(grid.innerHTML, /dated-fallback/);
  const tomorrow = new Date(Date.now() + 86400000).toISOString();
  const yesterday = new Date(Date.now() - 86400000).toISOString();
  const event = { ...item, slug: 'wardle-fair', title: 'Wardle fair', source_kind: 'event',
    category: 'events', event_location: 'Wardle Club', manual_event: true, event_start_at: yesterday,
    event_end_at: tomorrow, excerpt: 'Family activities. Book online.', content_html: '' };
  show([event]);
  assert.match(grid.innerHTML, /href="\/articles\/wardle-fair"/);
  show([{...event, event_end_at: yesterday}]);
  assert.doesNotMatch(grid.innerHTML, /wardle-fair/);
});
