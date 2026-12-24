// Pure TMDB detail -> Telegram text formatters (HTML-escaped fields).
// Unit-tested in test/format.test.mjs. No network here.

import { esc } from './telegram.ts';
import { itemTitle, itemYear, type TmdbItem } from './tmdb.ts';

export const ratingText = (m: { vote_average?: number; vote_count?: number }) =>
  m.vote_average ? `★${Number(m.vote_average).toFixed(1)}${m.vote_count ? ` (${Number(m.vote_count).toLocaleString('en-US')} votes)` : ''}` : 'no rating yet';

const genreText = (d: any): string =>
  (Array.isArray(d?.genres) ? d.genres.map((g: any) => g?.name).filter(Boolean) : []).join(', ');

const runtimeText = (type: string, d: any): string => {
  if (type === 'movie') return d?.runtime ? `${d.runtime} min` : '';
  const parts: string[] = [];
  if (d?.number_of_seasons) parts.push(`${d.number_of_seasons} season(s)`);
  if (d?.number_of_episodes) parts.push(`${d.number_of_episodes} episode(s)`);
  const ep = Array.isArray(d?.episode_run_time) && d.episode_run_time[0] ? `${d.episode_run_time[0]} min/ep` : '';
  return [...parts, ep].filter(Boolean).join(' · ');
};

/** One-line summary used in lists (search/trending/top/similar). */
export function listLine(m: TmdbItem, rank?: number, typeHint?: string): string {
  const kind = typeHint === 'tv' || m.media_type === 'tv' ? 'tv' : 'movie';
  const link = kind === 'tv' ? `/tv/${m.id}` : `/movies/${m.id}`;
  const prefix = rank ? `${rank}. ` : '• ';
  return `${prefix}<b>${esc(itemTitle(m))}</b> (${esc(itemYear(m) || '?')}) ${ratingText(m)} — ${esc(link)}`;
}

/** Full /movie and /show output. `d` is a TMDB details payload. */
export function formatTitleDetail(type: 'movie' | 'tv', d: any): string {
  const title = itemTitle(d ?? {});
  const year = itemYear(d ?? {});
  const lines: string[] = [];
  lines.push(`${type === 'movie' ? '🎬' : '📺'} <b>${esc(title)}</b>${year ? ` (${esc(year)})` : ''}`);
  const meta = [ratingText(d ?? {}), runtimeText(type, d), d?.status, d?.original_language ? `lang: ${String(d.original_language).toUpperCase()}` : '']
    .filter(Boolean).join(' · ');
  if (meta) lines.push(esc(meta));

  const genres = genreText(d);
  if (genres) lines.push(`Genres: ${esc(genres)}`);

  const overview = String(d?.overview ?? '').replace(/\s+/g, ' ').trim();
  if (overview) lines.push(`\n${esc(overview.length > 420 ? overview.slice(0, 419) + '…' : overview)}`);

  const cast = Array.isArray(d?.credits?.cast) ? d.credits.cast.slice(0, 5) : [];
  if (cast.length) {
    lines.push(`\n<b>Cast:</b> ${cast.map((c: any) => `${esc(c.name)}${c.character ? ` as ${esc(c.character)}` : ''}`).join(', ')}`);
  }

  const directors = Array.isArray(d?.credits?.crew)
    ? d.credits.crew.filter((c: any) => c?.job === 'Director').slice(0, 3)
    : [];
  const creators = Array.isArray(d?.created_by) ? d.created_by.slice(0, 3) : [];
  const names = [...directors.map((c: any) => c.name), ...creators.map((c: any) => c.name)].filter(Boolean);
  if (names.length) lines.push(`<b>${type === 'tv' ? 'Created by' : 'Directed by'}:</b> ${names.map(esc).join(', ')}`);

  const recs = Array.isArray(d?.recommendations?.results) ? d.recommendations.results.slice(0, 5) : [];
  if (recs.length) {
    lines.push(`\n<b>You may also like:</b>\n${recs.map((r: any) => listLine(r, undefined, type)).join('\n')}`);
  }

  const sitePath = type === 'tv' ? `/tv/${d?.id}` : `/movies/${d?.id}`;
  const imdb = d?.external_ids?.imdb_id;
  lines.push(`\nSite: ${esc(sitePath)} · TMDB id: ${esc(d?.id)}` + (imdb ? ` · <a href="https://www.imdb.com/title/${esc(imdb)}">IMDb</a>` : ''));
  if (d?.homepage) lines.push(`Homepage: ${esc(String(d.homepage).slice(0, 120))}`);
  lines.push(`<i>More: /credits ${type} ${d?.id} · /providers ${type} ${d?.id} · /similar ${type} ${d?.id}</i>`);
  return lines.join('\n');
}

/** /credits output. */
export function formatCredits(type: 'movie' | 'tv', id: number, credits: any): string {
  const cast = Array.isArray(credits?.cast) ? credits.cast.slice(0, 12) : [];
  const crew = Array.isArray(credits?.crew) ? credits.crew : [];
  const directors = crew.filter((c: any) => ['Director', 'Creator', 'Executive Producer'].includes(c?.job)).slice(0, 6);
  const lines = [`<b>Credits</b> (${esc(type)} ${id})`];
  if (cast.length) {
    lines.push('\n<b>Cast</b>\n' + cast.map((c: any, i: number) =>
      `${i + 1}. ${esc(c.name)}${c.character ? ` — ${esc(c.character)}` : ''}`).join('\n'));
  }
  if (directors.length) {
    lines.push('\n<b>Directors / creators</b>\n' + directors.map((c: any) =>
      `• ${esc(c.name)} (${esc(c.job)})`).join('\n'));
  }
  if (!cast.length && !directors.length) lines.push('\nNo credits found on TMDB.');
  return lines.join('\n');
}

/** /providers output (watch_providers payload for one region, or null). */
export function formatProviders(region: string, providers: any): string {
  if (!providers) return `No streaming info for region <b>${esc(region)}</b> on TMDB for this title.`;
  const names = (key: string): string[] => {
    const arr = Array.isArray(providers?.[key]) ? providers[key] : [];
    return [...new Set(arr.map((p: any) => p?.provider_name).filter(Boolean))];
  };
  const stream = names('flatrate');
  const rent = names('rent');
  const buy = names('buy');
  const lines = [`<b>Where to watch</b> (${esc(region)})`];
  if (stream.length) lines.push(`\n<b>Stream:</b> ${stream.map(esc).join(', ')}`);
  if (rent.length) lines.push(`<b>Rent:</b> ${rent.map(esc).join(', ')}`);
  if (buy.length) lines.push(`<b>Buy:</b> ${buy.map(esc).join(', ')}`);
  if (providers?.link) lines.push(`\n${esc(String(providers.link).slice(0, 160))}`);
  if (lines.length === 1) lines.push('\nNo providers listed for this region yet.');
  return lines.join('\n');
}

/** /episodes (season) output. */
export function formatSeason(s: any): string {
  const eps = Array.isArray(s?.episodes) ? s.episodes : [];
  const lines = [`<b>${esc(s?.name || 'Season')}</b>${s?.air_date ? ` (${esc(String(s.air_date).slice(0, 4))})` : ''} — ${eps.length} episode(s)`];
  for (const e of eps) {
    const bits = [e?.air_date, ratingText(e ?? {}), e?.runtime ? `${e.runtime} min` : '']
      .filter(Boolean).map(esc).join(' · ');
    lines.push(`\n<b>${esc(e?.episode_number)}. ${esc(e?.name || 'Untitled')}</b>${bits ? ` — ${bits}` : ''}`);
    const ov = String(e?.overview ?? '').replace(/\s+/g, ' ').trim();
    if (ov) lines.push(esc(ov.length > 140 ? ov.slice(0, 139) + '…' : ov));
  }
  return lines.join('\n');
}

/** /episode output. */
export function formatEpisode(e: any): string {
  const lines = [`<b>${esc(e?.name || 'Episode')}</b>`];
  const bits = [
    e?.season_number != null && e?.episode_number != null ? `S${e.season_number}E${e.episode_number}` : '',
    e?.air_date, ratingText(e ?? {}), e?.runtime ? `${e.runtime} min` : '',
  ].filter(Boolean).map(esc).join(' · ');
  if (bits) lines.push(bits);
  const ov = String(e?.overview ?? '').replace(/\s+/g, ' ').trim();
  if (ov) lines.push(`\n${esc(ov.length > 500 ? ov.slice(0, 499) + '…' : ov)}`);
  return lines.join('\n');
}

/** /person output. */
export function formatPerson(p: any): string {
  const lines = [`<b>${esc(p?.name || 'Unknown')}</b>`];
  const bits = [
    p?.birthday ? `born ${String(p.birthday).slice(0, 4)}` : '',
    p?.place_of_birth ? `from ${p.place_of_birth}` : '',
    p?.known_for_department || '',
    p?.popularity ? `popularity ${Number(p.popularity).toFixed(0)}` : '',
  ].filter(Boolean).map(esc).join(' · ');
  if (bits) lines.push(bits);
  const bio = String(p?.biography ?? '').replace(/\s+/g, ' ').trim();
  if (bio) lines.push(`\n${esc(bio.length > 550 ? bio.slice(0, 549) + '…' : bio)}`);

  const credits = p?.combined_credits?.cast ?? p?.combined_credits?.crew ?? [];
  const top = [...credits]
    .sort((a: any, b: any) => ((b.vote_average ?? 0) * Math.log10((b.vote_count ?? 1) + 1)) - ((a.vote_average ?? 0) * Math.log10((a.vote_count ?? 1) + 1)))
    .slice(0, 8);
  if (top.length) {
    lines.push('\n<b>Best-known works</b>\n' + top.map((c: any) => listLine(c, undefined,
      c.media_type === 'tv' ? 'tv' : 'movie')).join('\n'));
  }
  if (p?.id) lines.push(`\nTMDB person id: ${esc(p.id)}`);
  return lines.join('\n');
}
