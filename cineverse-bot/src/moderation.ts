// Pure moderation logic: no network, easy to test.

export const DEFAULT_BANNED_WORDS = [
  'fuck', 'fucking', 'fucker', 'fuckers', 'motherfucker', 'shit', 'shitty',
  'bitch', 'bitches', 'bastard', 'asshole', 'assholes', 'dickhead', 'cunt',
  'slut', 'whore', 'nigger', 'nigga', 'faggot', 'retard', 'retarded',
];

// Subdomains are allowed automatically. Add your own site via ALLOWED_DOMAINS.
export const DEFAULT_ALLOWED_DOMAINS = [
  'youtube.com', 'youtu.be', 'imdb.com', 'themoviedb.org', 'tmdb.org', 'tenor.com',
  'giphy.com', 'imgur.com', 'wikipedia.org', 'myanimelist.net', 'anilist.co',
  'letterboxd.com', 'rottentomatoes.com', 'supabase.co', 'pages.dev',
];

export type Kind = 'profanity' | 'spam_flood' | 'spam_repeat' | 'spam_link';

export const REASONS: Record<Kind, string> = {
  profanity: 'inappropriate language',
  spam_flood: 'sending messages too fast',
  spam_repeat: 'repeating the same message',
  spam_link: 'a link that is not allowed',
};

const LEET: Record<string, string> = { '@': 'a', $: 's', '0': 'o', '1': 'i', '3': 'e', '4': 'a', '7': 't', '!': 'i', '5': 's' };

export const collapse = (s: string) => s.toLowerCase().replace(/(.)\1+/g, '$1');

/** Two normalised views of a message used for whole-word profanity matching. */
export function forms(text: string): [string, string] {
  const s = [...text.toLowerCase()].map((c) => LEET[c] ?? c).join('').replace(/(.)\1+/g, '$1');
  const a = ' ' + s.replace(/[^a-z]+/g, ' ') + ' ';
  const joined = s.replace(/[._*\-]+/g, '').replace(/[^a-z]+/g, ' ');
  // "f u c k" -> "fuck": join runs of single letters
  const b = ' ' + joined.replace(/\b([a-z]) (?=[a-z]\b)/g, '$1') + ' ';
  return [a, b];
}

export function hasProfanity(text: string, banned: string[]): boolean {
  const [a, b] = forms(text);
  return banned.some((w) => {
    const needle = ' ' + collapse(w) + ' ';
    return a.includes(needle) || b.includes(needle);
  });
}

const SCHEME_RE = /(?:https?:\/\/|www\.)([a-z0-9.-]+)/gi;
const BARE_RE = /\b((?:[a-z0-9-]+\.)+(?:com|net|org|io|gg|ly|xyz|top|tk|ru|cc|me|co|info|biz|link|click|club|site|online|shop|live|app|to|ml|ga|cf|gq|icu|vip|fun))\b/gi;

export function hostsIn(text: string): string[] {
  const out: string[] = [];
  for (const re of [SCHEME_RE, BARE_RE]) {
    for (const m of text.matchAll(re)) {
      out.push(m[1].toLowerCase().replace(/^www\./, '').replace(/\.+$/, ''));
    }
  }
  return out;
}

export function hasBadLink(text: string, allowed: string[]): boolean {
  return hostsIn(text).some((h) => !allowed.some((d) => h === d || h.endsWith('.' + d)));
}

export const norm = (t: string) => t.toLowerCase().replace(/[^a-z0-9]+/g, '');

/** Escalation ladder by number of violations in the last 24h (including this one). */
export function ladder(n: number): { mins: number; severity: 'low' | 'medium' | 'high' } {
  const mins = n >= 7 ? 1440 : n >= 5 ? 30 : n >= 3 ? 5 : 0;
  const severity = n >= 7 ? 'high' : n >= 3 ? 'medium' : 'low';
  return { mins, severity };
}

export const FLOOD_LIMIT = 5;       // more than 5 messages ...
export const FLOOD_WINDOW_MS = 10_000; // ... within 10 seconds
export const REPEAT_WINDOW_MS = 60_000;
export const REPEAT_LIMIT = 2;      // 3rd identical message in 60s
export const REVIEW_AT = 7;         // violations in 24h that trigger admin review

export const humanMins = (m: number) => (m >= 60 ? `${m / 60} hour(s)` : `${m} minutes`);

// ---------------------------------------------------------------------------
// v2: richer verdicts + time-aware spam detection
// ---------------------------------------------------------------------------

export interface JudgeConfig { banned: string[]; allowed: string[] }

export type VerdictKind =
  | 'profanity' | 'spam_link' | 'scam' | 'caps_shouting' | 'emoji_flood' | 'repeat_chars';

export interface Verdict {
  /** remove = delete now; review = hold for a human (/queue); allow = fine. */
  action: 'remove' | 'review' | 'allow';
  kind: VerdictKind | null;
  reason: string;
  score: number; // 0-100 rough confidence, for logging/sorting
}

const ALLOW: Verdict = { action: 'allow', kind: null, reason: '', score: 0 };

// Phrases almost never seen in genuine movie comments.
export const SCAM_PHRASES = [
  'double your money', 'free crypto', 'free money', 'claim your prize', 'you have won',
  'you won a', 'send bitcoin', 'send btc', 'investment opportunity', 'earn money fast',
  'cash app me', 'telegram.me/', 'wa.me/', 't.me/+', 'join my channel to earn',
  '100% profit', 'guaranteed profit', 'work from home and earn',
];

const SCAM_RE = /\b(bitcoin|btc|crypto|usdt)\b[^.\n]{0,40}\b(free|double|profit|earn|giveaway|airdrop)\b/i;

/**
 * Judge one comment (v2). Hard violations (profanity, bad links, scam
 * phrases) are removed; soft signals (shouting, emoji floods, character
 * floods) go to the human review queue instead of being auto-deleted,
 * so enthusiastic regulars are not punished for harmless excitement.
 */
export function judgeV2(text: string, cfg: JudgeConfig): Verdict {
  const t = text ?? '';
  if (hasProfanity(t, cfg.banned)) return { action: 'remove', kind: 'profanity', reason: 'inappropriate language', score: 90 };
  if (hasBadLink(t, cfg.allowed)) return { action: 'remove', kind: 'spam_link', reason: 'a link that is not allowed', score: 85 };
  const low = t.toLowerCase();
  if (SCAM_PHRASES.some((p) => low.includes(p)) || SCAM_RE.test(t)) {
    return { action: 'remove', kind: 'scam', reason: 'scam/phishing message', score: 80 };
  }

  const letters = t.replace(/[^A-Za-z]/g, '');
  if (letters.length >= 20) {
    const upper = letters.replace(/[^A-Z]/g, '').length;
    if (upper / letters.length > 0.75) {
      return { action: 'review', kind: 'caps_shouting', reason: 'all-caps shouting', score: 40 };
    }
  }
  const emoji = [...t.matchAll(/\p{Extended_Pictographic}/gu)].length;
  if (emoji > 12) return { action: 'review', kind: 'emoji_flood', reason: 'emoji flood', score: 40 };
  if (/(.)\1{11,}/is.test(t)) return { action: 'review', kind: 'repeat_chars', reason: 'repeated characters', score: 45 };
  return ALLOW;
}

export interface TimedComment { id: number; user_id: string; content?: string | null; created_at: string }

/**
 * Time-aware flood/repeat detection for one scan batch.
 * Unlike v1's "6th comment in the batch" rule, this uses the actual
 * timestamps with sliding windows, so a normal burst spread over the
 * 5-minute cron window is no longer flagged.
 * Returns a map of comment id -> reason for comments to remove.
 */
export function findSpamWindow(rows: TimedComment[]): Map<number, string> {
  const out = new Map<number, string>();
  const byUser = new Map<string, TimedComment[]>();
  for (const r of rows) {
    const list = byUser.get(r.user_id) ?? [];
    list.push(r);
    byUser.set(r.user_id, list);
  }
  for (const posts of byUser.values()) {
    const sorted = [...posts].sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at));
    // Flood: more than FLOOD_LIMIT inside FLOOD_WINDOW_MS.
    let lo = 0;
    for (let hi = 0; hi < sorted.length; hi++) {
      while (Date.parse(sorted[hi].created_at) - Date.parse(sorted[lo].created_at) > FLOOD_WINDOW_MS) lo++;
      if (hi - lo >= FLOOD_LIMIT && !out.has(sorted[hi].id)) out.set(sorted[hi].id, 'comment flooding');
    }
    // Repeat: REPEAT_LIMIT+1 identical (normalised) messages in REPEAT_WINDOW_MS.
    const seen = new Map<string, number[]>();
    for (const p of sorted) {
      const k = norm(p.content ?? '');
      if (!k) continue;
      const ts = [...(seen.get(k) ?? []), Date.parse(p.created_at)];
      while (ts.length && Date.parse(p.created_at) - ts[0] > REPEAT_WINDOW_MS) ts.shift();
      seen.set(k, ts);
      if (ts.length > REPEAT_LIMIT && !out.has(p.id)) out.set(p.id, 'repeated comment');
    }
  }
  return out;
}
