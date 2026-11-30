// functions/_middleware.js must never turn a page read into a 500.
// Ahrefs Site Audit 30 Nov 2026 14:10:10 GMT: an intact article answered 500
// during a redeploy because the middleware threw. Run:
//   node --test scraper/test_middleware_never_500.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { onRequest, isPageRead } from '../functions/_middleware.js';

function ctx(url, { method = 'GET', next } = {}) {
  const c = {
    request: new Request(url, { method, headers: { Accept: 'text/html' } }),
    passedThrough: false,
    passThroughOnException() { c.passedThrough = true; },
    next,
  };
  return c;
}

const htmlPage = () => new Response('<html><head></head><body><p>hi</p></body></html>', {
  status: 200, headers: { 'Content-Type': 'text/html; charset=utf-8' },
});

test('page reads arm passThroughOnException before anything can throw', async () => {
  const c = ctx('https://rochdaledaily.co.uk/articles/jack-stewart-rochdale-missing-ten-years-2016-appeal',
    { next: async () => { throw new Error('asset fetch failed mid-deploy'); } });
  await assert.rejects(onRequest(c));
  assert.equal(c.passedThrough, true, 'Pages would serve the static file instead of a 500');
});

test('API routes and writes keep their own errors', async () => {
  for (const [url, method] of [
    ['https://rochdaledaily.co.uk/api/newsletter', 'GET'],
    ['https://rochdaledaily.co.uk/articles/x', 'POST'],
  ]) {
    const c = ctx(url, { method, next: async () => htmlPage() });
    await onRequest(c);
    assert.equal(c.passedThrough, false, `${method} ${url}`);
  }
});

test('isPageRead', () => {
  assert.equal(isPageRead(new Request('https://rochdaledaily.co.uk/')), true);
  assert.equal(isPageRead(new Request('https://rochdaledaily.co.uk/articles/x', { method: 'HEAD' })), true);
  assert.equal(isPageRead(new Request('https://rochdaledaily.co.uk/api/poll')), false);
});

test('normal HTML still served 200 with Vary: Accept', async () => {
  const c = ctx('https://rochdaledaily.co.uk/articles/x', { next: async () => htmlPage() });
  const r = await onRequest(c);
  assert.equal(r.status, 200);
  assert.match(r.headers.get('Vary') || '', /Accept/);
});
