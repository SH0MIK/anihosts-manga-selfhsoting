import type { Env } from '../env.ts';
import { bool } from '../env.ts';
import { Db } from '../supabase.ts';
import { notifyAdmins } from '../telegram.ts';
import { runHealth, formatHealth } from './health.ts';

const DAY = 86400000;
const sinceIso = (msAgo: number) => new Date(Date.now() - msAgo).toISOString();

/** Daily digest text (also used by /digest). Tables from sql/002 are
 *  counted best-effort so this also works on a v1-only database. */
export async function runDigest(env: Env, db: Db): Promise<string> {
  const since = sinceIso(DAY);
  const soft = async (fn: () => Promise<number>): Promise<number | null> => {
    try { return await fn(); } catch { return null; }
  };
  const [users, newUsers, reviews24, pendingFeedback, banned, notifs, mutes, queue, scheduled] =
    await Promise.all([
      db.count('profiles'),
      db.count('profiles', `created_at=gt.${since}`),
      db.count('media_reviews', `created_at=gt.${since}`),
      soft(() => db.count('site_feedback', 'status=eq.pending')),
      db.count('banned_users'),
      db.count('site_notifications'),
      soft(() => db.count('bot_mutes', `muted_until=gt.${encodeURIComponent(new Date().toISOString())}`)),
      soft(() => db.count('mod_review_queue', 'status=eq.pending')),
      soft(() => db.count('bot_scheduled_notifications', 'status=eq.pending')),
    ]);
  const health = await runHealth(env, db, false);
  const lines = [
    '📊 <b>Cineverse daily digest</b>',
    `${formatHealth(health)}`,
    '',
    `👤 Users: ${users} (+${newUsers} in 24h)`,
    `💬 Comments (24h): ${reviews24}`,
    `📝 Feedback waiting: ${pendingFeedback ?? '—'}`,
    `🔔 Notifications total: ${notifs}`,
    `🚫 Banned: ${banned}` + (mutes !== null ? ` · 🔇 Muted now: ${mutes}` : ''),
  ];
  if (queue !== null) lines.push(`👀 Review queue: ${queue} waiting`);
  if (scheduled !== null) lines.push(`⏰ Scheduled announcements: ${scheduled} pending`);
  return lines.join('\n');
}

/**
 * Housekeeping: expired notifications, old audit rows, old health history
 * and processed-update ids. Returns a one-line summary for /cleanup.
 */
export async function runCleanup(db: Db): Promise<string> {
  const now = new Date().toISOString();
  const parts: string[] = [];
  const step = async (label: string, table: string, query: string) => {
    try {
      const gone = await db.remove(table, query);
      if (gone.length) parts.push(`${label}: ${gone.length}`);
    } catch { /* table may not exist yet */ }
  };
  await step('expired notifications', 'site_notifications', `expires_at=lte.${now}`);
  await step('old audit rows', 'bot_audit_log', `created_at=lt.${sinceIso(90 * DAY)}`);
  await step('old health history', 'bot_health_history', `created_at=lt.${sinceIso(30 * DAY)}`);
  await step('old processed updates', 'bot_processed_updates', `processed_at=lt.${sinceIso(7 * DAY)}`);
  await step('old AI rate counters', 'bot_state',
    `key=like.${encodeURIComponent('ai_rate:*')}&updated_at=lt.${sinceIso(7 * DAY)}`);
  await step('stale chat fallbacks', 'bot_state',
    `key=like.${encodeURIComponent('chat:*')}&updated_at=lt.${sinceIso(30 * DAY)}`);
  return parts.length ? `🧹 Cleaned up — ${parts.join(', ')}.` : '🧹 Nothing to clean up.';
}

/** Publish due scheduled announcements (/schedule). Returns how many were sent. */
export async function runDueScheduled(env: Env, db: Db): Promise<number> {
  let due: { id: number; kind: string; title: string; body: string | null; link: string | null }[];
  try {
    due = await db.select('bot_scheduled_notifications',
      `status=eq.pending&run_at=lte.${encodeURIComponent(new Date().toISOString())}&order=run_at.asc&limit=10`);
  } catch {
    return 0; // sql/002 not run yet
  }
  let sent = 0;
  for (const n of due) {
    const rows = await db.insert<{ id: number }>('site_notifications', {
      kind: n.kind, title: n.title, body: n.body, link: n.link,
    });
    await db.update('bot_scheduled_notifications', `id=eq.${n.id}`, {
      status: 'sent', sent_at: new Date().toISOString(),
    }).catch(() => {});
    await db.audit('bot', 'scheduled_sent', { id: n.id, notification_id: rows[0]?.id });
    sent++;
  }
  if (sent) await notifyAdmins(env, `⏰ Published ${sent} scheduled announcement(s).`).catch(() => {});
  return sent;
}

export const digestEnabled = (env: Env) => bool(env.DIGEST_ENABLED, true);
