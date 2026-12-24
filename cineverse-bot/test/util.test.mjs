import { test } from 'node:test';
import assert from 'node:assert/strict';
import { timingSafeEqual, chunkText, clampInt } from '../src/util.ts';
import { summariseUptime } from '../src/jobs/health.ts';
import { parseWhen } from '../src/commands.ts';

test('timingSafeEqual', () => {
  assert.equal(timingSafeEqual('s3cret-token', 's3cret-token'), true);
  assert.equal(timingSafeEqual('s3cret-token', 's3cret-tokem'), false);
  assert.equal(timingSafeEqual('short', 'much-longer-secret'), false);
  assert.equal(timingSafeEqual('', ''), true);
  assert.equal(timingSafeEqual('', 'x'), false);
});

test('chunkText keeps chunks within the limit and loses nothing', () => {
  assert.deepEqual(chunkText('hello'), ['hello']);
  const long = Array.from({ length: 300 }, (_, i) => `line ${i} with some text`).join('\n');
  const chunks = chunkText(long, 200);
  assert.ok(chunks.length > 5);
  assert.ok(chunks.every((c) => c.length <= 200));
  assert.equal(chunks.join('\n').replace(/\n+/g, '\n'), long); // content-complete
  const noNewlines = 'x'.repeat(5000);
  const hard = chunkText(noNewlines, 1000);
  assert.equal(hard.join(''), noNewlines);
});

test('clampInt falls back on garbage', () => {
  assert.equal(clampInt(5, 1, 10, 0), 5);
  assert.equal(clampInt(99, 1, 10, 0), 10);
  assert.equal(clampInt(NaN, 1, 10, 3), 3);
});

test('summariseUptime computes percentages, worst first', () => {
  const rows = [
    ...Array.from({ length: 9 }, () => ({ check_name: 'Website', ok: true })),
    { check_name: 'Website', ok: false },
    { check_name: 'TMDB API', ok: true },
    { check_name: 'TMDB API', ok: true },
  ];
  const out = summariseUptime(rows);
  assert.deepEqual(out[0], { name: 'Website', pct: 90, total: 10 });
  assert.deepEqual(out[1], { name: 'TMDB API', pct: 100, total: 2 });
});

test('parseWhen handles relative and ISO times, rejects junk/past handled by caller', () => {
  const before = Date.now();
  const plus2h = parseWhen('+2h');
  assert.ok(plus2h.getTime() >= before + 2 * 3600000 - 1000);
  assert.ok(parseWhen('2027-01-01T00:00:00Z') instanceof Date);
  assert.equal(parseWhen('not-a-date'), null);
  assert.equal(parseWhen(''), null);
});
