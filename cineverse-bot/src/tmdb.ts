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
