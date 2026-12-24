import type { Env } from '../env.ts';
import { num } from '../env.ts';
import { Db } from '../supabase.ts';
import { notifyAdmins, esc } from '../telegram.ts';
import { tmdbList, trending, itemTitle, type TmdbItem } from '../tmdb.ts';

const day = (offset: number) => new Date(Date.now() + offset * 86400000).toISOString().slice(0, 10);
const inDays = (n: number) => new Date(Date.now() + n * 86400000).toISOString();
const short = (s: string | undefined, n: number) => {
  const t = (s ?? '').replace(/\s+/g, ' ').trim();
  return t.length > n ? t.slice(0, n - 1) + '…' : t;
};
const ratingNote = (m: TmdbItem) => (m.vote_average ? ` ★${m.vote_average.toFixed(1)}` : '');

/**
 * Add "new release", "trending" and "coming soon" notifications.
 * Duplicates are skipped by dedupe_key.
 * v2: also trending + upcoming TV, a MIN_RATING filter, and expires_at so
 * the bell does not fill with year-old release notices.
 */
export async function runReleases(env: Env, db: Db, notify: boolean): Promise<string[]> {
  const minPop = num(env.MIN_POPULARITY, 30);
  const minRating = num(env.MIN_RATING, 0);
  const max = num(env.MAX_RELEASES_PER_RUN, 5);
  const rows: object[] = [];

  const [newMovies, newShows, soonMovies, soonShows, hot] = await Promise.all([
    tmdbList(env, '/discover/movie', { sort_by: 'popularity.desc', 'primary_release_date.gte': day(-3), 'primary_release_date.lte': day(0) }),
    tmdbList(env, '/discover/tv', { sort_by: 'popularity.desc', 'first_air_date.gte': day(-3), 'first_air_date.lte': day(0) }),
    tmdbList(env, '/discover/movie', { sort_by: 'popularity.desc', 'primary_release_date.gte': day(1), 'primary_release_date.lte': day(10) }),
    tmdbList(env, '/discover/tv', { sort_by: 'popularity.desc', 'first_air_date.gte': day(1), 'first_air_date.lte': day(10) }),
    trending(env, 'all').catch(() => [] as TmdbItem[]),
  ]);

  const pick = (xs: TmdbItem[], n: number) =>
    xs.filter((x) => (x.popularity ?? 0) >= minPop && (x.vote_average ?? 0) >= minRating && x.poster_path).slice(0, n);

  for (const m of pick(newMovies, max)) {
    rows.push({
      kind: 'release', title: `New movie: ${itemTitle(m)}${ratingNote(m)}`,
      body: short(m.overview, 160) || 'Now available on Cineverse.',
      image_url: m.poster_path, link: `/movies/${m.id}`, media_id: m.id, media_type: 'movie',
      dedupe_key: `release:movie:${m.id}`, expires_at: inDays(30),
    });
  }
  for (const t of pick(newShows, Math.max(1, Math.floor(max / 2)))) {
    rows.push({
      kind: 'release', title: `New show: ${itemTitle(t)}${ratingNote(t)}`,
      body: short(t.overview, 160) || 'New series just started.',
      image_url: t.poster_path, link: `/tv/${t.id}`, media_id: t.id, media_type: 'tv',
      dedupe_key: `release:tv:${t.id}`, expires_at: inDays(30),
    });
  }
  for (const m of pick(hot, 2)) {
    const isTv = m.media_type === 'tv';
    rows.push({
      kind: 'release', title: `Trending: ${itemTitle(m)}${ratingNote(m)}`,
      body: short(m.overview, 160) || 'Trending this week.',
      image_url: m.poster_path, link: isTv ? `/tv/${m.id}` : `/movies/${m.id}`,
      media_id: m.id, media_type: isTv ? 'tv' : 'movie',
      dedupe_key: `trending:${isTv ? 'tv' : 'movie'}:${m.id}`, expires_at: inDays(14),
    });
  }
  for (const m of pick(soonMovies, 3)) {
    rows.push({
      kind: 'release', title: `Coming soon: ${itemTitle(m)}`,
      body: `Releases ${m.release_date}. ${short(m.overview, 130)}`.trim(),
      image_url: m.poster_path, link: `/movies/${m.id}`, media_id: m.id, media_type: 'movie',
      dedupe_key: `soon:movie:${m.id}`, expires_at: inDays(14),
    });
  }
  for (const t of pick(soonShows, 2)) {
    rows.push({
      kind: 'release', title: `Coming soon: ${itemTitle(t)}`,
      body: `Starts ${t.first_air_date}. ${short(t.overview, 130)}`.trim(),
      image_url: t.poster_path, link: `/tv/${t.id}`, media_id: t.id, media_type: 'tv',
      dedupe_key: `soon:tv:${t.id}`, expires_at: inDays(14),
    });
  }

  if (!rows.length) return [];
  const added = await db.insert<{ id: number; title: string }>('site_notifications', rows, 'dedupe_key');
  if (added.length) {
    await db.audit('bot', 'releases_added', { count: added.length });
    if (notify) {
      await notifyAdmins(env, `📣 <b>${added.length} new notification(s) added to the site</b>\n` + added.map((a) => `• ${esc(a.title)}`).join('\n'));
    }
  }
  return added.map((a) => a.title);
}
