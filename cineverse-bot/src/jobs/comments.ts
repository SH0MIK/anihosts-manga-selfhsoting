import type { Env } from '../env.ts';
import { list, num } from '../env.ts';
import { Db } from '../supabase.ts';
import { notifyAdmins, esc } from '../telegram.ts';
import {
  DEFAULT_BANNED_WORDS, DEFAULT_ALLOWED_DOMAINS,
  judgeV2, findSpamWindow, ladder, humanMins, type JudgeConfig,
} from '../moderation.ts';

interface Review { id: number; user_id: string; user_name: string; content: string; media_type: string; media_id: number; created_at: string }

export interface ModConfig { banned: string[]; allowed: string[] }
export function modConfig(env: Env): ModConfig {
  let siteHost = '';
  try { siteHost = new URL(env.SITE_URL).hostname.replace(/^www\./, ''); } catch { /* ignore */ }
  return {
    banned: [...DEFAULT_BANNED_WORDS, ...list(env.BANNED_WORDS)],
    allowed: [...DEFAULT_ALLOWED_DOMAINS, ...(siteHost ? [siteHost] : []), ...list(env.ALLOWED_DOMAINS)],
  };
}

/** Pure decision for one comment (v1-compatible): reason to remove, or null.
 *  Soft signals (caps/emoji floods) return null here — they go to the
 *  review queue in runComments instead of being deleted. */
export function judge(text: string, cfg: ModConfig): string | null {
  const v = judgeV2(text, cfg);
  return v.action === 'remove' ? v.reason : null;
}

/** Soft-signal comments are held here rather than deleted (sql/002).
 *  Returns false when the table is missing, so callers can fall back to removal. */
async function queueForReview(db: Db, r: Review, reason: string, kind: string | null): Promise<boolean> {
  try {
    const rows = await db.insert('mod_review_queue', {
      comment_id: r.id, user_id: r.user_id, user_name: r.user_name, content: r.content,
      media_type: r.media_type, media_id: r.media_id, reason, kind: kind ?? 'soft',
    });
    return rows.length > 0;
  } catch {
    return false;
  }
}

/** Currently-muted user ids (sql/002). Empty set when the table is missing. */
async function mutedUserIds(db: Db): Promise<Set<string>> {
  try {
    const rows = await db.select<{ user_id: string }>(
      'bot_mutes', `select=user_id&muted_until=gt.${encodeURIComponent(new Date().toISOString())}`);
    return new Set(rows.map((b) => b.user_id));
  } catch {
    return new Set();
  }
}

/** Auto-mute once strikes reach AUTO_MUTE_AT_STRIKES (default 5). Best effort. */
async function maybeAutoMute(env: Env, db: Db, userId: string, strikes: number): Promise<string> {
  const at = Math.trunc(num(env.AUTO_MUTE_AT_STRIKES, 5));
  if (at <= 0 || strikes < at) return '';
  const { mins } = ladder(strikes);
  const minutes = mins > 0 ? mins : 60;
  try {
    await db.upsert('bot_mutes', {
      user_id: userId,
      muted_until: new Date(Date.now() + minutes * 60000).toISOString(),
      reason: `auto-mute at ${strikes} strikes`,
      muted_by: 'bot',
    }, 'user_id');
    await db.audit('bot', 'user_auto_muted', { user_id: userId, strikes, minutes });
    return `Auto-muted for ${humanMins(minutes)}.`;
  } catch {
    return ''; // table missing (pre-002): strikes/warnings still work as in v1
  }
}

/** Scan comments posted since the last run, remove bad ones, record strikes. */
export async function runComments(env: Env, db: Db): Promise<number> {
  const cfg: JudgeConfig = modConfig(env);
  const cursor = await db.getState<{ id: number }>('comment_cursor');

  if (!cursor) {
    // First run: start from now, do not touch old comments.
    const last = await db.select<{ id: number }>('media_reviews', 'select=id&order=id.desc&limit=1');
    await db.setState('comment_cursor', { id: last[0]?.id ?? 0 });
    return 0;
  }

  const batch = await db.select<Review>('media_reviews', `id=gt.${cursor.id}&order=id.asc&limit=100`);
  if (!batch.length) return 0;

  const banned = new Set(
    (await db.select<{ user_id: string }>('banned_users', 'select=user_id')).map((b) => b.user_id),
  );
  const muted = await mutedUserIds(db);
  const spam = findSpamWindow(batch); // time-aware flood/repeat (v2)

  const lines: string[] = [];
  const queued: string[] = [];
  const warn: string[] = [];

  for (const r of batch) {
    const verdict = judgeV2(r.content ?? '', cfg);
    let removeReason: string | null = null;
    let reviewReason: string | null = null;

    if (banned.has(r.user_id)) removeReason = 'banned user';
    else if (muted.has(r.user_id)) removeReason = 'muted user';
    else if (spam.has(r.id)) removeReason = spam.get(r.id) ?? null;
    else if (verdict.action === 'remove') removeReason = verdict.reason;
    else if (verdict.action === 'review') reviewReason = verdict.reason;

    if (reviewReason) {
      if (await queueForReview(db, r, reviewReason, verdict.kind)) {
        queued.push(`• ${esc(r.user_name)}: ${esc(reviewReason)} — "${esc((r.content ?? '').slice(0, 60))}"`);
        await db.audit('bot', 'comment_queued', { id: r.id, user_id: r.user_id, reason: reviewReason });
        continue;
      }
      removeReason = reviewReason; // no queue table yet: fall back to v1 behaviour
    }

    if (!removeReason) continue;
    await db.remove('media_reviews', `id=eq.${r.id}`);
    lines.push(`• ${esc(r.user_name)}: ${esc(removeReason)} — "${esc((r.content ?? '').slice(0, 60))}"`);
    if (removeReason === 'banned user' || removeReason === 'muted user') continue;
    const cur = await db.select<{ strikes: number }>('user_strikes', `user_id=eq.${encodeURIComponent(r.user_id)}&select=strikes`);
    const strikes = (cur[0]?.strikes ?? 0) + 1;
    await db.upsert('user_strikes', {
      user_id: r.user_id, strikes, last_reason: removeReason,
      updated_at: new Date().toISOString(), last_violated_at: new Date().toISOString(),
    }, 'user_id').catch(async () => {
      // Pre-002 databases have no last_violated_at column.
      await db.upsert('user_strikes', {
        user_id: r.user_id, strikes, last_reason: removeReason, updated_at: new Date().toISOString(),
      }, 'user_id');
    });
    const muteNote = await maybeAutoMute(env, db, r.user_id, strikes);
    if ((strikes >= 3 || muteNote) && !warn.some((w) => w.includes(r.user_id))) {
      warn.push(`${esc(r.user_name)} has ${strikes} strikes. To ban: <code>/ban ${esc(r.user_id)}</code>${muteNote ? ' ' + muteNote : ''}`);
    }
    await db.audit('bot', 'comment_removed', { id: r.id, user_id: r.user_id, reason: removeReason });
  }

  await db.setState('comment_cursor', { id: batch[batch.length - 1].id });

  if (lines.length || queued.length) {
    await notifyAdmins(env,
      (lines.length ? `🛡 <b>Removed ${lines.length} comment(s)</b>\n${lines.join('\n')}` : '') +
      (queued.length ? `\n\n👀 <b>Held for review (${queued.length})</b> — /queue to inspect, /keep or /dropq to decide\n${queued.join('\n')}` : '') +
      (warn.length ? '\n\n⚠️ ' + warn.join('\n⚠️ ') : ''));
  }
  return lines.length;
}
