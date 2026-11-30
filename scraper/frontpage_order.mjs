// Print the live front-page order as JSON: the slugs, in the order the
// /articles/frontpage.json Function serves them to readers.
//
// Why (30 Nov 2026): AI search crawlers (GPTBot, OAI-SearchBot, ClaudeBot,
// PerplexityBot) do not run JavaScript, so they only see the homepage's static
// HTML. That HTML was built from the raw feed order, so on 29 Nov crawlers saw
// a school-award story as the lead while readers saw the Dubai extradition.
// Running the Function's own code here means the static homepage and the live
// page follow one set of rules (editor lead, crime block, pins), never two.
//
// Usage: node scraper/frontpage_order.mjs [repo root] [ISO time]
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const root = path.resolve(process.argv[2] || '.');
const at = process.argv[3] ? Date.parse(process.argv[3]) : Date.now();
if (Number.isNaN(at)) throw new Error('bad time');

const RealDate = Date;
globalThis.Date = class extends RealDate {
  constructor(...args) { if (args.length) super(...args); else super(at); }
  static now() { return at; }
};

const fn = await import(pathToFileURL(path.join(root, 'functions/articles/frontpage.json.js')).href);
const env = {
  ASSETS: {
    fetch: async (url) => {
      const rel = decodeURIComponent(new URL(url).pathname).replace(/^\/+/, '');
      const file = path.join(root, rel);
      if (!file.startsWith(root) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
        return new Response('', { status: 404 });
      }
      return new Response(fs.readFileSync(file), { status: 200 });
    },
  },
};
const response = await fn.onRequest({ request: new Request('https://rochdaledaily.co.uk/articles/frontpage.json'), env });
const data = await response.json();
process.stdout.write(JSON.stringify((data.articles || []).map((a) => a && a.slug).filter(Boolean)));
