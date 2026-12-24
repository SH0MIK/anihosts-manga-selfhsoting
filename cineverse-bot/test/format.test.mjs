import { test } from 'node:test';
import assert from 'node:assert/strict';
import { formatTitleDetail, formatCredits, formatProviders, formatSeason, formatEpisode, formatPerson, listLine } from '../src/format.ts';

const movie = {
  id: 693134, title: 'Dune: Part Two', release_date: '2024-03-01', vote_average: 8.2, vote_count: 5432,
  runtime: 166, status: 'Released', original_language: 'en', overview: 'Paul unites with the Fremen.',
  genres: [{ name: 'Sci-Fi' }, { name: 'Adventure' }],
  credits: {
    cast: [{ name: 'Timothee Chalamet', character: 'Paul' }, { name: 'Zendaya', character: 'Chani' }],
    crew: [{ name: 'Denis Villeneuve', job: 'Director' }],
  },
  recommendations: { results: [{ id: 11, title: 'Arrival', release_date: '2016-11-10', vote_average: 7.6, vote_count: 100 }] },
  external_ids: { imdb_id: 'tt15239678' },
};

const show = {
  id: 1399, name: 'Game of Thrones', first_air_date: '2011-04-17', vote_average: 8.4, vote_count: 20000,
  number_of_seasons: 8, number_of_episodes: 73, episode_run_time: [57], status: 'Ended', original_language: 'en',
  overview: 'Nine noble families wage war.', genres: [{ name: 'Drama' }],
  credits: { cast: [{ name: 'Emilia Clarke', character: 'Daenerys' }], crew: [] },
  recommendations: { results: [] }, external_ids: {},
  created_by: [{ name: 'David Benioff' }],
};

test('formatTitleDetail (movie): rating, runtime, genres, cast, director, IMDb, links', () => {
  const out = formatTitleDetail('movie', movie);
  assert.match(out, /Dune: Part Two/);
  assert.match(out, /8\.2 \(5,432 votes\)/);
  assert.match(out, /166 min/);
  assert.match(out, /Sci-Fi, Adventure/);
  assert.match(out, /Timothee Chalamet as Paul/);
  assert.match(out, /Directed by/);
  assert.match(out, /imdb\.com\/title\/tt15239678/);
  assert.match(out, /\/movies\/693134/);
  assert.match(out, /Arrival/);
});

test('formatTitleDetail (tv): seasons/episodes + creators', () => {
  const out = formatTitleDetail('tv', show);
  assert.match(out, /8 season\(s\)/);
  assert.match(out, /73 episode\(s\)/);
  assert.match(out, /Created by/);
  assert.match(out, /\/tv\/1399/);
});

test('formatTitleDetail escapes HTML in TMDB fields', () => {
  const evil = { ...movie, title: '<script>alert(1)</script>', overview: '<b>x</b>' };
  const out = formatTitleDetail('movie', evil);
  assert.ok(!out.includes('<script>'));
  assert.match(out, /&lt;script&gt;/);
});

test('listLine formats rank, year, rating and site link', () => {
  const line = listLine({ id: 42, title: 'The Test', release_date: '2020-05-05', vote_average: 9, vote_count: 10 }, 3, 'movie');
  assert.match(line, /^3\. /);
  assert.match(line, /The Test/);
  assert.match(line, /\/movies\/42/);
});

test('formatCredits lists cast and directors', () => {
  const out = formatCredits('movie', 693134, {
    cast: [{ name: 'A Actor', character: 'Hero' }],
    crew: [{ name: 'D Director', job: 'Director' }, { name: 'P Prod', job: 'Producer' }],
  });
  assert.match(out, /A Actor/);
  assert.match(out, /D Director/);
  assert.ok(!out.includes('P Prod'));
});

test('formatProviders groups stream/rent/buy and handles missing region', () => {
  const out = formatProviders('IN', {
    flatrate: [{ provider_name: 'Netflix' }, { provider_name: 'Netflix' }, { provider_name: 'Prime Video' }],
    rent: [{ provider_name: 'Apple TV' }],
    buy: [],
    link: 'https://www.themoviedb.org/movie/1/watch',
  });
  assert.match(out, /Stream:.*Netflix, Prime Video/);
  assert.match(out, /Rent:.*Apple TV/);
  assert.match(formatProviders('XX', null), /No streaming info/);
});

test('formatSeason and formatEpisode', () => {
  const season = formatSeason({
    name: 'Season 1', air_date: '2011-04-17',
    episodes: [
      { episode_number: 1, name: 'Winter Is Coming', air_date: '2011-04-17', vote_average: 7.9, runtime: 62, overview: 'Eddard Stark learns...' },
      { episode_number: 2, name: 'The Kingsroad' },
    ],
  });
  assert.match(season, /Winter Is Coming/);
  assert.match(season, /62 min/);
  const ep = formatEpisode({ name: 'Winter Is Coming', season_number: 1, episode_number: 1, air_date: '2011-04-17', vote_average: 7.9, runtime: 62, overview: 'Full overview here.' });
  assert.match(ep, /S1E1/);
  assert.match(ep, /Full overview here/);
});

test('formatPerson: bio, facts and best-known works sorted by weighted rating', () => {
  const out = formatPerson({
    name: 'Test Actor', birthday: '1990-01-01', place_of_birth: 'Mumbai, India',
    known_for_department: 'Acting', popularity: 42.7, biography: 'A very famous test actor.',
    combined_credits: { cast: [
      { id: 1, title: 'Big Hit', release_date: '2020-01-01', vote_average: 9, vote_count: 9000, media_type: 'movie' },
      { id: 2, title: 'Flop', release_date: '2019-01-01', vote_average: 9.5, vote_count: 3, media_type: 'movie' },
    ] },
  });
  assert.match(out, /Test Actor/);
  assert.match(out, /born 1990/);
  assert.match(out, /Mumbai, India/);
  assert.ok(out.indexOf('Big Hit') < out.indexOf('Flop'), 'weighted ranking puts the well-voted film first');
});
