// /category?type=… and /category?area=… send readers and crawlers to the real
// section and town pages.
//
// Why (Ahrefs site audit, 30 Nov 2026): /category is one JavaScript page that
// filters by query string, so Google saw 17 copies of the same HTML with no
// canonical ("Duplicate pages without canonical"), each competing with the
// proper hub (/news/crime, /heywood …). Every filter now 301s to its hub. A
// filter with no hub keeps working for readers but is marked noindex with a
// canonical to /category, so it never competes in search.

const SECTIONS = new Set([
  'business', 'community', 'crime', 'education', 'environment', 'events', 'health',
  'news', 'politics', 'sport', 'traffic', 'transport', 'older-rochdale',
]);
const TOWNS = {
  heywood: '/heywood',
  middleton: '/middleton',
  milnrow: '/milnrow',
  littleborough: '/littleborough',
  rochdale: '/news/news',
};

export async function onRequest(context) {
  const url = new URL(context.request.url);
  const type = (url.searchParams.get('type') || '').toLowerCase().trim();
  const area = (url.searchParams.get('area') || '').toLowerCase().trim();
  const onlyOne = [...url.searchParams.keys()].length === 1;

  if (onlyOne && type && SECTIONS.has(type)) {
    return Response.redirect(`${url.origin}/news/${type}`, 301);
  }
  if (onlyOne && area && TOWNS[area]) {
    return Response.redirect(`${url.origin}${TOWNS[area]}`, 301);
  }

  const response = await context.next();
  const contentType = response.headers.get('content-type') || '';
  if (!contentType.includes('text/html')) return response;

  const canonical = `${url.origin}/category`;
  const filtered = url.search.length > 1;
  return new HTMLRewriter()
    .on('link[rel="canonical"]', { element(el) { el.remove(); } })
    .on('meta[name="robots"]', {
      element(el) { if (filtered) el.setAttribute('content', 'noindex,follow'); },
    })
    .on('head', {
      element(el) { el.append(`<link rel="canonical" href="${canonical}">`, { html: true }); },
    })
    .transform(response);
}
