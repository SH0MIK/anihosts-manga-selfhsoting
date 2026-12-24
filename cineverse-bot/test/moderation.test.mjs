import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  hasProfanity, hasBadLink, judgeV2, findSpamWindow, ladder,
  DEFAULT_BANNED_WORDS, DEFAULT_ALLOWED_DOMAINS,
} from '../src/moderation.ts';
import { judge } from '../src/jobs/comments.ts';

const cfg = { banned: DEFAULT_BANNED_WORDS, allowed: DEFAULT_ALLOWED_DOMAINS };

test('profanity: plain, leet, dotted and spaced forms are caught', () => {
  assert.equal(hasProfanity('this is fucking great', cfg.banned), true);
  assert.equal(hasProfanity('fück off'.replace('ü', 'u'), cfg.banned), true);
  assert.equal(hasProfanity('what a b1tch', cfg.banned), true);
  assert.equal(hasProfanity('f u c k this', cfg.banned), true);
  assert.equal(hasProfanity('f.u.c.k', cfg.banned), true);
  assert.equal(hasProfanity('ffuucckk', cfg.banned), true);
});

test('profanity: innocent words containing banned substrings are allowed', () => {
  assert.equal(hasProfanity('the class discusses assassinations in history', cfg.banned), false);
  assert.equal(hasProfanity('Scunthorpe is a town in Lincolnshire', cfg.banned), false);
  assert.equal(hasProfanity('a really lovely movie, shiitake mushrooms though', cfg.banned), false);
});

test('links: allowed domains and subdomains pass, unknown hosts are bad', () => {
  assert.equal(hasBadLink('watch on youtube.com/@cineverse', cfg.allowed), false);
  assert.equal(hasBadLink('see https://www.imdb.com/title/tt123', cfg.allowed), false);
  assert.equal(hasBadLink('free movies at totally-legit-films.xyz now', cfg.allowed), true);
  assert.equal(hasBadLink('no links here at all', cfg.allowed), false);
});

test('judgeV2: hard violations remove, soft signals go to review, normal passes', () => {
  assert.equal(judgeV2('nice film', cfg).action, 'allow');
  assert.deepEqual(
    (({ action, kind }) => ({ action, kind }))(judgeV2('you fucking idiot', cfg)),
    { action: 'remove', kind: 'profanity' });
  assert.equal(judgeV2('double your money with crypto!!', cfg).kind, 'scam');
  assert.equal(judgeV2('THIS IS THE BEST MOVIE EVER MADE BY HUMANS', cfg).action, 'review');
  assert.equal(judgeV2('😀'.repeat(15) + ' great film', cfg).kind, 'emoji_flood');
  assert.equal(judgeV2('loooooooooooooove this scene', cfg).kind, 'repeat_chars');
});

test('judge (v1-compatible): soft signals are NOT auto-removed', () => {
  assert.equal(judge('THIS IS AMAZING MUST WATCH', cfg), null);
  assert.equal(judge('fuck this spam', cfg), 'inappropriate language');
});

test('ladder escalates with violation count', () => {
  assert.deepEqual(ladder(1), { mins: 0, severity: 'low' });
  assert.equal(ladder(3).mins, 5);
  assert.equal(ladder(5).mins, 30);
  assert.deepEqual(ladder(9), { mins: 1440, severity: 'high' });
});

const at = (sec) => new Date(Date.UTC(2026, 0, 1) + sec * 1000).toISOString();

test('findSpamWindow: flood only inside the 10s window', () => {
  const flood = Array.from({ length: 7 }, (_, i) => ({
    id: i + 1, user_id: 'u1', content: `unique ${i}`, created_at: at(i * 1),
  }));
  const spread = Array.from({ length: 7 }, (_, i) => ({
    id: i + 1, user_id: 'u1', content: `unique ${i}`, created_at: at(i * 120),
  }));
  assert.equal(findSpamWindow(flood).size, 2); // 6th and 7th within window
  assert.equal(findSpamWindow(spread).size, 0); // same count over 5-min cron window: fine
});

test('findSpamWindow: repeated identical message flagged on the 3rd', () => {
  const rows = [0, 1, 2].map((i) => ({ id: i + 1, user_id: 'u2', content: 'buy followers!!!', created_at: at(i * 5) }));
  const flagged = findSpamWindow(rows);
  assert.equal(flagged.get(3), 'repeated comment');
  assert.equal(flagged.has(1), false);
});

test('findSpamWindow: different users never combine', () => {
  const rows = Array.from({ length: 6 }, (_, i) => ({
    id: i + 1, user_id: `user-${i}`, content: 'same hype train', created_at: at(i),
  }));
  assert.equal(findSpamWindow(rows).size, 0);
});
