import type { Env } from './env.ts';

export interface TmdbItem {
  id: number;
  title?: string;
  name?: string;
  overview?: string;
  poster_path?: string | null;
  backdrop_path?: string | null;
  popularity?: number;
  vote_average?: number;
  vote_count?: number;
  release_date?: string;
  first_air_date?: string;
  media_type?: string;
}

const titleOf = (m: TmdbItem) => m.title || m.name || 'Untitled';

/** One TMDB GET with timeout. Throws on HTTP errors (jobs catch + report). */
export async function tmdbGet<T = TmdbItem[]>(env: Env, path: string, params: Record<string, string>): Promise<T> {
  const qs = new URLSearchParams({ language: 'en-US', include_adult: 'false', ...params });
  const res = await fetch(`https://api.themoviedb.org/3${path}?${qs}`, {
    headers: { Authorization: `Bearer ${env.TMDB_READ_TOKEN}`, Accept: 'application/json' },
    signal: AbortSignal.timeout(10_000),
  });
  if (!res.ok) throw new Error(`TMDB ${res.status} on ${path}`);
  return (await res.json()) as T;
}

export async function tmdbList(env: Env, path: string, params: Record<string, string>): Promise<TmdbItem[]> {
  const data = await tmdbGet<{ results?: TmdbItem[] }>(env, path, params);
  return data.results ?? [];
}

export const posterUrl = (path: string | null | undefined, size = 'w500') =>
  !path ? '' : path.startsWith('http') ? path : `https://image.tmdb.org/t/p/${size}${path}`;

export const itemTitle = titleOf;
export const itemYear = (m: TmdbItem) => (m.release_date || m.first_air_date || '').slice(0, 4);

/** Search movies + TV, merged and sorted by popularity. Used by /search. */
export async function searchMedia(env: Env, query: string): Promise<TmdbItem[]> {
  const [movies, shows] = await Promise.all([
    tmdbList(env, '/search/movie', { query }),
    tmdbList(env, '/search/tv', { query }),
  ]);
  return [...movies.map((m) => ({ ...m, media_type: 'movie' })), ...shows.map((t) => ({ ...t, media_type: 'tv' }))]
    .sort((a, b) => (b.popularity ?? 0) - (a.popularity ?? 0))
    .slice(0, 5);
}

/** Trending this week for 'movie' | 'tv' | 'all'. Used by /trending and the releases job. */
export async function trending(env: Env, kind: 'movie' | 'tv' | 'all'): Promise<TmdbItem[]> {
  return tmdbList(env, `/trending/${kind}/week`, {});
}

// ---------------------------------------------------------------------------
// v2.2: everything-search APIs (details, credits, episodes, providers, people)
// ---------------------------------------------------------------------------

export type MediaType = 'movie' | 'tv';

/** Full details with external ids, credits and recommendations in one call. */
export async function titleDetails(env: Env, type: MediaType, id: number): Promise<any> {
  return tmdbGet(env, `/${type}/${id}`, { append_to_response: 'external_ids,credits,recommendations' });
}

export async function titleCredits(env: Env, type: MediaType, id: number): Promise<any> {
  return tmdbGet(env, `/${type}/${id}/credits`, {});
}

export async function titleRecommendations(env: Env, type: MediaType, id: number): Promise<TmdbItem[]> {
  const data = await tmdbGet<{ results?: TmdbItem[] }>(env, `/${type}/${id}/recommendations`, {});
  return data.results ?? [];
}

/** Streaming/rent/buy providers, default region IN (override with TMDB_REGION). */
export async function watchProviders(env: Env, type: MediaType, id: number): Promise<any> {
  const region = env.TMDB_REGION?.trim() || 'IN';
  const data = await tmdbGet<any>(env, `/${type}/${id}/watch/providers`, {});
  return data?.results?.[region] ?? null;
}

export async function seasonDetails(env: Env, tvId: number, season: number): Promise<any> {
  return tmdbGet(env, `/tv/${tvId}/season/${season}`, {});
}

export async function episodeDetails(env: Env, tvId: number, season: number, episode: number): Promise<any> {
  return tmdbGet(env, `/tv/${tvId}/season/${season}/episode/${episode}`, {});
}

export async function personSearch(env: Env, query: string): Promise<any[]> {
  const data = await tmdbGet<{ results?: any[] }>(env, '/search/person', { query });
  return (data.results ?? []).slice(0, 5);
}

export async function personDetails(env: Env, id: number): Promise<any> {
  return tmdbGet(env, `/person/${id}`, { append_to_response: 'combined_credits' });
}

export async function topRated(env: Env, type: MediaType): Promise<TmdbItem[]> {
  return tmdbList(env, `/${type}/top_rated`, {});
}

export async function popularList(env: Env, type: MediaType): Promise<TmdbItem[]> {
  return tmdbList(env, `/${type}/popular`, {});
}

/** Movies now/upcoming, or TV on-the-air — used by /upcoming. */
export async function upcomingList(env: Env, type: MediaType): Promise<TmdbItem[]> {
  return tmdbList(env, type === 'movie' ? '/movie/upcoming' : '/tv/on_the_air', {});
}

/** Resolve a numeric id or a title search to a TMDB id for one media type. */
export async function resolveTitleId(env: Env, type: MediaType, text: string): Promise<number | null> {
  const t = text.trim();
  if (/^\d+$/.test(t)) return Number(t);
  const items = await tmdbList(env, `/search/${type}`, { query: t });
  return items[0]?.id ?? null;
}
