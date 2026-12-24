// Small pure helpers (no network) — unit-tested in test/util.test.mjs.

/** Constant-time-ish string compare: does not early-exit on the first mismatch
 *  and does not leak length through timing of the loop itself. */
export function timingSafeEqual(a: string, b: string): boolean {
  const len = Math.max(a.length, b.length, 1);
  let diff = a.length ^ b.length;
  for (let i = 0; i < len; i++) {
    const ca = i < a.length ? a.charCodeAt(i) : 0;
    const cb = i < b.length ? b.charCodeAt(i) : 0;
    diff |= ca ^ cb;
  }
  return diff === 0;
}

/** Split a long message into chunks of at most `max` chars, preferring to
 *  break at a newline so HTML tags/lines are rarely cut in half. */
export function chunkText(text: string, max = 3900): string[] {
  if (text.length <= max) return [text];
  const out: string[] = [];
  let rest = text;
  while (rest.length > max) {
    let cut = rest.lastIndexOf('\n', max);
    if (cut < Math.floor(max / 2)) cut = max; // no good line break: hard cut
    out.push(rest.slice(0, cut));
    rest = rest.slice(cut).replace(/^\n/, '');
  }
  if (rest) out.push(rest);
  return out;
}

export const clampInt = (n: number, lo: number, hi: number, dflt: number): number =>
  Number.isFinite(n) ? Math.min(hi, Math.max(lo, Math.trunc(n))) : dflt;

export const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
