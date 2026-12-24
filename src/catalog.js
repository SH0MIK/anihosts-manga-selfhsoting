export const endpoint = 'https://anihosts-manga-api.mauryadivyansh598.workers.dev/api/manga';

export function positive(value) {
  const n = Number(value);
  return /^\d+$/.test(String(value)) && Number.isSafeInteger(n) && n > 0 ? n : null;
}

export async function publicCatalog(request = fetch) {
  const rows = [], seen = new Set();
  let total;
  do {
    const response = await request(`${endpoint}?limit=100&offset=${rows.length}`, {
      redirect: 'error', signal: AbortSignal.timeout(20000)
    });
    if (!response.ok) {
      const after = response.headers.get('retry-after');
      throw new Error(`Catalog paused: HTTP ${response.status}${after ? '; check Retry-After' : ''}`);
    }
    const page = await response.json();
    total ??= page.total;
    if (!Number.isSafeInteger(total) || total < 0 || page.total !== total || page.offset !== rows.length ||
        !Array.isArray(page.items) || page.items.length > 100 || rows.length + page.items.length > total ||
        (!page.items.length && rows.length < total)) throw new Error('Inconsistent catalog pagination');
    for (const item of page.items) {
      const id = String(item.id ?? '').trim();
      if (!id || seen.has(id)) throw new Error('Missing or repeated public ID');
      seen.add(id);
      rows.push(item);
    }
  } while (rows.length < total);
  return rows;
}

export function identities(rows) {
  const mal = new Map(), ani = new Map();
  for (const row of rows) {
    for (const [map, key] of [[mal, positive(row.mal_id)], [ani, positive(row.anilist_id)]]) {
      if (key) map.set(key, map.has(key) ? null : row);
    }
  }
  return { mal, ani };
}

function host(value) {
  try {
    const url = new URL(value);
    if (url.protocol === 'https:' && !url.username && !url.password && !url.port) return url.hostname;
  } catch { /* Not an artwork candidate. */ }
  return '';
}

export function classify(group, live) {
  const mal = /^mal:(\d+)$/.exec(group.key)?.[1];
  const id = positive(mal);
  const ids = (group.anilistIds ?? []).map(positive);
  const aid = ids[0];
  const name = String(group.title ?? '').normalize('NFKC').replace(/[^\p{L}\p{N}]/gu, '');
  if ([13,42,89734,793].includes(id) || ids.some(x => [30013,30042,86508].includes(x)) ||
      /onepiece|dragonball|dbz|novel/i.test(name) || group.flags.includes('exclude-review')) return 'excludedReview';
  if (group.flags.length || ids.length > 1) return 'conflictReview';
  if (!name || !id || !aid) return 'mappingReview';
  if (live) {
    const m = live.mal.get(id), a = live.ani.get(aid);
    if (m === null || a === null || (m && a && m !== a) ||
        (m?.anilist_id != null && positive(m.anilist_id) !== aid) ||
        (a?.mal_id != null && positive(a.mal_id) !== id)) return 'conflictReview';
    if (m || a) return m && a ? 'existingPair' : 'repairReview';
  }
  const poster = host(group.poster);
  if (!poster || /anilist|anili\.st/i.test(poster) || !host(group.banner) || group.poster === group.banner) return 'artworkMissing';
  return 'artworkReview';
}