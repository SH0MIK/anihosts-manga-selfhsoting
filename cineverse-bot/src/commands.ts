import type { Env } from './env.ts';
import { clampInt } from './util.ts';
import { Db } from './supabase.ts';
import { esc } from './telegram.ts';
import { stars, deleteFeedbackImage, type FeedbackRow } from './jobs/feedback.ts';
import { runHealth, formatHealth, summariseUptime } from './jobs/health.ts';
import { runReleases } from './jobs/releases.ts';
import { runDigest, runCleanup } from './jobs/digest.ts';
import { searchMedia, trending, itemTitle, itemYear } from './tmdb.ts';
import { humanMins } from './moderation.ts';
import { handleAiChat, clearChatHistory } from './jobs/aiChat.ts';

export const COMMANDS: [string, string][] = [
  ['status', 'Site health and quick numbers'],
  ['stats', 'Users, comments, notifications'],
  ['health', 'Check website, Supabase and TMDB now'],
  ['ping', 'Is the bot awake? (reply time)'],
  ['uptime', 'Uptime % per service from health history'],
  ['announce', 'Send a site announcement: Title | Message | /link'],
  ['update', 'Post a site update: Title | Message | /link'],
  ['schedule', 'Schedule it: /schedule +2h Title | Message | /link'],
  ['scheduled', 'List scheduled announcements'],
  ['unschedule', 'Cancel a scheduled announcement by id'],
  ['notifications', 'Latest notifications with ids'],
  ['delnotif', 'Delete a notification by id'],
  ['releases', 'Check for new releases now'],
  ['trending', 'TMDB trending this week: /trending movie|tv|all'],
  ['search', 'Search TMDB: /search movie name'],
  ['comments', 'Latest comments with ids'],
  ['delcomment', 'Delete a comment by id'],
  ['queue', 'Comments held for human review (soft signals)'],
  ['keep', 'Approve a queued comment and restore it: /keep queue_id'],
  ['dropq', 'Reject a queued comment (and delete the original)'],
  ['user', 'Look up a user by email, username or id'],
  ['ban', 'Ban a user id from commenting'],
  ['unban', 'Remove a ban'],
  ['banned', 'List banned users'],
  ['mute', 'Mute a user: /mute user_id minutes [reason]'],
  ['unmute', 'Remove a mute'],
  ['muted', 'List currently muted users'],
  ['warn', 'Add a strike: /warn user_id [reason]'],
  ['clearstrikes', 'Reset a user\'s strikes to zero'],
  ['strikes', 'Users with the most strikes'],
  ['feedback', 'Feedback waiting for approval (or: /feedback approved)'],
  ['approve', 'Show a feedback on the site by id'],
  ['reject', 'Delete a feedback (and its picture) by id'],
  ['digest', 'Send today\'s digest now'],
  ['cleanup', 'Delete expired notifications and old logs'],
  ['audit', 'Recent bot audit-log entries: /audit [n]'],
  ['backup', 'Counts export (CSV-style) for a quick snapshot'],
  ['chat', 'Chat with the AI assistant: /chat hello! (or just type normally)'],
  ['reset', 'Forget the AI conversation for this chat'],
  ['help', 'Show this list'],
];

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const ago = (iso: string) => {
  const m = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 60000));
  return m < 60 ? `${m}m ago` : m < 1440 ? `${Math.round(m / 60)}h ago` : `${Math.round(m / 1440)}d ago`;
};

export function helpText(): string {
  return '<b>Cineverse Bot</b> (v2)\n' + COMMANDS.map(([c, d]) => `/${c} - ${esc(d)}`).join('\n');
}

function parseNotice(args: string): { title: string; body: string; link: string | null } | null {
  const parts = args.split('|').map((s) => s.trim());
  if (!parts[0]) return null;
  const link = parts[2] ? parts[2] : null;
  return { title: parts[0], body: parts[1] ?? '', link };
}

/** "+30m" | "+2h" | "+1d" | ISO date -> Date, or null. */
export function parseWhen(s: string): Date | null {
  const rel = s.trim().match(/^\+(\d+)(m|h|d)$/i);
  if (rel) {
    const n = Number(rel[1]);
    const unit = rel[2].toLowerCase();
    const ms = unit === 'm' ? n * 60000 : unit === 'h' ? n * 3600000 : n * 86400000;
    return new Date(Date.now() + ms);
  }
  const d = new Date(s);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** Increment a user's strikes (works before and after sql/002). */
async function addStrike(db: Db, userId: string, reason: string): Promise<number> {
  const cur = await db.select<{ strikes: number }>('user_strikes', `user_id=eq.${encodeURIComponent(userId)}&select=strikes`);
  const strikes = (cur[0]?.strikes ?? 0) + 1;
  const base = { user_id: userId, strikes, last_reason: reason, updated_at: new Date().toISOString() };
  await db.upsert('user_strikes', { ...base, last_violated_at: new Date().toISOString() }, 'user_id')
    .catch(() => db.upsert('user_strikes', base, 'user_id'));
  return strikes;
}

const NEEDS_002 = 'This needs sql/002_advanced.sql — run it in Supabase SQL Editor, then redeploy.';

export async function handleCommand(env: Env, db: Db, actor: string, cmd: string, args: string): Promise<string> {
  switch (cmd) {
    case 'start':
    case 'help':
      return helpText();

    case 'ping':
      return `🏓 pong — ${new Date().toISOString().slice(11, 19)} UTC`;

    case 'health': {
      return '<b>Health</b>\n' + formatHealth(await runHealth(env, db, false));
    }

    case 'uptime': {
      try {
        const rows = await db.select<{ check_name: string; ok: boolean }>(
          'bot_health_history', 'select=check_name,ok&order=id.desc&limit=500');
        if (!rows.length) return 'No health history yet — it fills in after the next scheduled checks (sql/002).';
        const s = summariseUptime(rows);
        return '<b>Uptime (recent history)</b>\n' + s.map((x) => `${x.pct >= 99 ? '🟢' : '🟡'} ${esc(x.name)}: ${x.pct}% (${x.total} checks)`).join('\n');
      } catch {
        return `Uptime history is unavailable. ${NEEDS_002}`;
      }
    }

    case 'status': {
      const [h, users, comments24, notifs] = await Promise.all([
        runHealth(env, db, false),
        db.count('profiles'),
        db.count('media_reviews', `created_at=gt.${new Date(Date.now() - 86400000).toISOString()}`),
        db.count('site_notifications'),
      ]);
      return `<b>Status</b>\n${formatHealth(h)}\n\n👤 Users: ${users}\n💬 Comments (24h): ${comments24}\n🔔 Notifications: ${notifs}`;
    }

    case 'stats': {
      const since = new Date(Date.now() - 86400000).toISOString();
      const [users, newUsers, reviews, reviews24, notifs, banned] = await Promise.all([
        db.count('profiles'), db.count('profiles', `created_at=gt.${since}`),
        db.count('media_reviews'), db.count('media_reviews', `created_at=gt.${since}`),
        db.count('site_notifications'), db.count('banned_users'),
      ]);
      const [fav, wl, hist] = await Promise.all([db.count('favorites'), db.count('watchlist'), db.count('watch_history')]);
      return `<b>Stats</b>\n👤 Users: ${users} (+${newUsers} in 24h)\n💬 Comments: ${reviews} (+${reviews24} in 24h)\n❤️ Favorites: ${fav}\n🔖 Watchlist items: ${wl}\n🕘 History rows: ${hist}\n🔔 Notifications: ${notifs}\n🚫 Banned: ${banned}`;
    }

    case 'announce':
    case 'update': {
      const n = parseNotice(args);
      if (!n) return `Usage: <code>/${cmd} Title | Message | /optional-link</code>`;
      const rows = await db.insert<{ id: number }>('site_notifications', {
        kind: cmd === 'update' ? 'update' : 'announcement', title: n.title, body: n.body || null, link: n.link,
      });
      await db.audit(actor, cmd, { id: rows[0]?.id, title: n.title });
      return `✅ Published (id ${rows[0]?.id}). It shows in the site bell now.`;
    }

    case 'schedule': {
      const sp = args.trim().indexOf(' ');
      const whenRaw = sp > 0 ? args.trim().slice(0, sp) : '';
      const rest = sp > 0 ? args.trim().slice(sp + 1) : '';
      const when = parseWhen(whenRaw);
      const n = parseNotice(rest);
      if (!when || !n) return 'Usage: <code>/schedule +2h Title | Message | /link</code> (also +30m, +1d, or 2026-01-01T20:00:00Z)';
      if (when.getTime() <= Date.now()) return 'That time is in the past.';
      try {
        const rows = await db.insert<{ id: number }>('bot_scheduled_notifications', {
          kind: 'announcement', title: n.title, body: n.body || null, link: n.link,
          run_at: when.toISOString(), created_by: actor,
        });
        await db.audit(actor, 'schedule', { id: rows[0]?.id, run_at: when.toISOString() });
        return `⏰ Scheduled #${rows[0]?.id} for ${esc(when.toISOString().replace('T', ' ').slice(0, 16))} UTC.`;
      } catch {
        return NEEDS_002;
      }
    }

    case 'scheduled': {
      try {
        const rows = await db.select<{ id: number; title: string; run_at: string }>(
          'bot_scheduled_notifications', 'status=eq.pending&order=run_at.asc&limit=10&select=id,title,run_at');
        return rows.length
          ? '<b>Scheduled</b>\n' + rows.map((r) => `#${r.id} ${esc(r.title)} — ${esc(r.run_at.replace('T', ' ').slice(0, 16))} UTC`).join('\n')
          : 'Nothing scheduled.';
      } catch {
        return NEEDS_002;
      }
    }

    case 'unschedule': {
      const id = Number(args);
      if (!Number.isInteger(id)) return 'Usage: <code>/unschedule 12</code>';
      try {
        const gone = await db.update('bot_scheduled_notifications', `id=eq.${id}&status=eq.pending`, { status: 'cancelled' });
        await db.audit(actor, 'unschedule', { id });
        return gone.length ? `✅ Cancelled scheduled #${id}.` : `No pending scheduled #${id}.`;
      } catch {
        return NEEDS_002;
      }
    }

    case 'notifications': {
      const rows = await db.select<{ id: number; kind: string; title: string; created_at: string }>(
        'site_notifications', 'select=id,kind,title,created_at&order=created_at.desc&limit=8');
      return rows.length
        ? '<b>Latest notifications</b>\n' + rows.map((r) => `#${r.id} [${r.kind}] ${esc(r.title)} (${ago(r.created_at)})`).join('\n')
        : 'No notifications yet.';
    }

    case 'delnotif': {
      const id = Number(args);
      if (!Number.isInteger(id)) return 'Usage: <code>/delnotif 12</code>';
      const gone = await db.remove('site_notifications', `id=eq.${id}`);
      await db.audit(actor, 'delnotif', { id });
      return gone.length ? `🗑 Deleted notification #${id}.` : `No notification #${id}.`;
    }

    case 'releases': {
      const added = await runReleases(env, db, false);
      return added.length ? `✅ Added ${added.length}:\n` + added.map((t) => `• ${esc(t)}`).join('\n') : 'Nothing new to add right now.';
    }

    case 'trending': {
      const kindArg = args.trim().toLowerCase();
      const kind = kindArg === 'movie' || kindArg === 'tv' ? kindArg : 'all';
      const items = await trending(env, kind);
      if (!items.length) return 'TMDB returned no trending items.';
      return `<b>Trending (${esc(kind)}, this week)</b>\n` + items.slice(0, 8).map((m) =>
        `• ${esc(itemTitle(m))} (${esc(itemYear(m) || '?')})${m.vote_average ? ` ★${m.vote_average.toFixed(1)}` : ''} — ${esc(m.media_type === 'tv' ? `/tv/${m.id}` : `/movies/${m.id}`)}`).join('\n');
    }

    case 'search': {
      const q = args.trim();
      if (!q) return 'Usage: <code>/search Dune</code>';
      const items = await searchMedia(env, q);
      if (!items.length) return `No TMDB results for “${esc(q)}”.`;
      return `<b>Results for ${esc(q)}</b>\n` + items.map((m) =>
        `• ${esc(itemTitle(m))} (${esc(itemYear(m) || '?')})${m.vote_average ? ` ★${m.vote_average.toFixed(1)}` : ''} [${m.media_type === 'tv' ? 'show' : 'movie'}] — ${esc(m.media_type === 'tv' ? `/tv/${m.id}` : `/movies/${m.id}`)}\n  ${esc((m.overview ?? '').slice(0, 110))}`).join('\n');
    }

    case 'comments': {
      const n = Math.min(Math.max(Number(args) || 8, 1), 20);
      const rows = await db.select<{ id: number; user_name: string; user_id: string; content: string; created_at: string }>(
        'media_reviews', `select=id,user_name,user_id,content,created_at&order=id.desc&limit=${n}`);
      return rows.length
        ? '<b>Latest comments</b>\n' + rows.map((r) => `#${r.id} ${esc(r.user_name)} (${ago(r.created_at)}): ${esc((r.content ?? '').slice(0, 80))}`).join('\n')
        : 'No comments.';
    }

    case 'delcomment': {
      const id = Number(args);
      if (!Number.isInteger(id)) return 'Usage: <code>/delcomment 123</code>';
      const gone = await db.remove('media_reviews', `id=eq.${id}`);
      await db.audit(actor, 'delcomment', { id });
      return gone.length ? `🗑 Deleted comment #${id}.` : `No comment #${id}.`;
    }

    case 'queue': {
      try {
        const rows = await db.select<{ id: number; user_name: string; reason: string; content: string; created_at: string }>(
          'mod_review_queue', 'status=eq.pending&order=id.desc&limit=10&select=id,user_name,reason,content,created_at');
        return rows.length
          ? '<b>Held for review</b> (the comments are still live on the site)\n' +
            rows.map((r) => `#${r.id} ${esc(r.user_name)} [${esc(r.reason)}] (${ago(r.created_at)}): ${esc((r.content ?? '').slice(0, 80))}`).join('\n') +
            '\n\n<code>/keep QUEUE_ID</code> restores/trusts it · <code>/dropq QUEUE_ID</code> deletes it'
          : 'Review queue is empty.';
      } catch {
        return NEEDS_002;
      }
    }

    case 'keep':
    case 'dropq': {
      const id = Number(args);
      if (!Number.isInteger(id)) return `Usage: <code>/${cmd} 12</code>`;
      try {
        const rows = await db.update<{ comment_id: number | null; content: string; user_id: string; user_name: string; media_type: string | null; media_id: number | null }>(
          'mod_review_queue', `id=eq.${id}&status=eq.pending`,
          { status: cmd === 'keep' ? 'approved' : 'rejected', decided_by: actor, decided_at: new Date().toISOString() });
        if (!rows.length) return `No pending queue item #${id}.`;
        const q = rows[0];
        if (cmd === 'dropq') {
          if (q.comment_id) await db.remove('media_reviews', `id=eq.${q.comment_id}`).catch(() => []);
          await db.audit(actor, 'queue_drop', { id, comment_id: q.comment_id });
          return `🗑 Dropped queued #${id} and deleted the original comment.`;
        }
        await db.audit(actor, 'queue_keep', { id, comment_id: q.comment_id });
        return `✅ Kept queued #${id}. The comment stays on the site${q.comment_id ? ` (#${q.comment_id})` : ''}.`;
      } catch {
        return NEEDS_002;
      }
    }

    case 'user': {
      const q = args.trim();
      if (!q) return 'Usage: <code>/user email, username or id</code>';
      const filter = UUID.test(q) ? `id=eq.${q}` : q.includes('@') ? `email=ilike.${encodeURIComponent(q)}` : `username=ilike.${encodeURIComponent(q)}`;
      const ps = await db.select<{ id: string; email: string; username: string; name: string; created_at: string }>('profiles', `${filter}&limit=3`);
      if (!ps.length) return 'No user found.';
      const out: string[] = [];
      for (const p of ps) {
        const [reviews, strikes, ban] = await Promise.all([
          db.count('media_reviews', `user_id=eq.${p.id}`),
          db.select<{ strikes: number }>('user_strikes', `user_id=eq.${p.id}&select=strikes`),
          db.select('banned_users', `user_id=eq.${p.id}&select=user_id`),
        ]);
        out.push(`<b>${esc(p.name || p.username)}</b> (${esc(p.username)})\n${esc(p.email)}\nid: <code>${p.id}</code>\nJoined ${ago(p.created_at)}\nComments: ${reviews}, strikes: ${strikes[0]?.strikes ?? 0}${ban.length ? ', 🚫 BANNED' : ''}`);
      }
      return out.join('\n\n');
    }

    case 'ban': {
      const [id, ...why] = args.trim().split(/\s+/);
      if (!id) return 'Usage: <code>/ban user_id optional reason</code>';
      await db.upsert('banned_users', { user_id: id, reason: why.join(' ') || null, banned_by: actor }, 'user_id');
      await db.audit(actor, 'ban', { user_id: id, reason: why.join(' ') });
      return `🚫 Banned <code>${esc(id)}</code>. New comments from this id are blocked and removed.`;
    }

    case 'unban': {
      const id = args.trim();
      if (!id) return 'Usage: <code>/unban user_id</code>';
      const gone = await db.remove('banned_users', `user_id=eq.${encodeURIComponent(id)}`);
      await db.audit(actor, 'unban', { user_id: id });
      return gone.length ? `✅ Unbanned <code>${esc(id)}</code>.` : 'That id was not banned.';
    }

    case 'banned': {
      const rows = await db.select<{ user_id: string; reason: string | null; banned_at: string }>('banned_users', 'order=banned_at.desc&limit=20');
      return rows.length ? '<b>Banned</b>\n' + rows.map((r) => `<code>${esc(r.user_id)}</code> ${esc(r.reason ?? '')} (${ago(r.banned_at)})`).join('\n') : 'Nobody is banned.';
    }

    case 'mute': {
      const [id, minsRaw, ...why] = args.trim().split(/\s+/);
      const mins = clampInt(Number(minsRaw), 1, 43200, 0);
      if (!id || !mins) return 'Usage: <code>/mute user_id minutes [reason]</code> (e.g. /mute abc-123 60 spam)';
      try {
        await db.upsert('bot_mutes', {
          user_id: id, muted_until: new Date(Date.now() + mins * 60000).toISOString(),
          reason: why.join(' ') || null, muted_by: actor,
        }, 'user_id');
      } catch {
        return NEEDS_002;
      }
      await db.audit(actor, 'mute', { user_id: id, minutes: mins, reason: why.join(' ') });
      return `🔇 Muted <code>${esc(id)}</code> for ${humanMins(mins)}. Their comments are removed while muted.`;
    }

    case 'unmute': {
      const id = args.trim();
      if (!id) return 'Usage: <code>/unmute user_id</code>';
      try {
        const gone = await db.remove('bot_mutes', `user_id=eq.${encodeURIComponent(id)}`);
        await db.audit(actor, 'unmute', { user_id: id });
        return gone.length ? `✅ Unmuted <code>${esc(id)}</code>.` : 'That id is not muted.';
      } catch {
        return NEEDS_002;
      }
    }

    case 'muted': {
      try {
        const rows = await db.select<{ user_id: string; muted_until: string; reason: string | null }>(
          'bot_mutes', `muted_until=gt.${encodeURIComponent(new Date().toISOString())}&order=muted_until.asc&limit=20&select=user_id,muted_until,reason`);
        return rows.length
          ? '<b>Muted now</b>\n' + rows.map((r) => `<code>${esc(r.user_id)}</code> until ${esc(r.muted_until.slice(0, 16).replace('T', ' '))} — ${esc(r.reason ?? '')}`).join('\n')
          : 'Nobody is muted.';
      } catch {
        return NEEDS_002;
      }
    }

    case 'warn': {
      const [id, ...why] = args.trim().split(/\s+/);
      if (!id) return 'Usage: <code>/warn user_id [reason]</code>';
      const strikes = await addStrike(db, id, why.join(' ') || 'manual warning');
      await db.audit(actor, 'warn', { user_id: id, strikes });
      return `⚠️ Warned <code>${esc(id)}</code> — now ${strikes} strike(s).`;
    }

    case 'clearstrikes': {
      const id = args.trim();
      if (!id) return 'Usage: <code>/clearstrikes user_id</code>';
      await db.upsert('user_strikes', { user_id: id, strikes: 0, last_reason: 'cleared by admin', updated_at: new Date().toISOString() }, 'user_id');
      await db.audit(actor, 'clearstrikes', { user_id: id });
      return `✅ Strikes reset for <code>${esc(id)}</code>.`;
    }

    case 'strikes': {
      const rows = await db.select<{ user_id: string; strikes: number; last_reason: string | null }>('user_strikes', 'order=strikes.desc&limit=10');
      return rows.length ? '<b>Most strikes</b>\n' + rows.map((r) => `${r.strikes}× <code>${esc(r.user_id)}</code> ${esc(r.last_reason ?? '')}`).join('\n') : 'No strikes yet.';
    }

    case 'feedback': {
      const approved = args.trim().toLowerCase() === 'approved';
      const rows = await db.select<FeedbackRow>('site_feedback',
        `status=eq.${approved ? 'approved' : 'pending'}&order=id.desc&limit=10`);
      if (!rows.length) return approved ? 'No approved feedback yet.' : 'Nothing waiting for approval.';
      return `<b>${approved ? 'Approved' : 'Waiting'} feedback</b>\n` + rows.map((f) =>
        `#${f.id} ${stars(f.rating)} ${esc(f.user_name)} (${ago(f.created_at)})${f.image_url ? ' 🖼' : ''}\n${esc(f.message.slice(0, 120))}`).join('\n\n') +
        `\n\n${approved ? '/reject ID removes one.' : '/approve ID shows it on the site. /reject ID deletes it.'}`;
    }

    case 'approve': {
      const id = Number(args);
      if (!Number.isInteger(id)) return 'Usage: <code>/approve 12</code>';
      const rows = await db.update<FeedbackRow>('site_feedback', `id=eq.${id}`, { status: 'approved' });
      await db.audit(actor, 'approve_feedback', { id });
      return rows.length ? `✅ Feedback #${id} is now live on the Feedback page.` : `No feedback #${id}.`;
    }

    case 'reject': {
      const id = Number(args);
      if (!Number.isInteger(id)) return 'Usage: <code>/reject 12</code>';
      const gone = await db.remove<FeedbackRow>('site_feedback', `id=eq.${id}`);
      if (gone[0]) await deleteFeedbackImage(env, gone[0].image_url);
      await db.audit(actor, 'reject_feedback', { id });
      return gone.length ? `🗑 Deleted feedback #${id}.` : `No feedback #${id}.`;
    }

    case 'digest':
      return await runDigest(env, db);

    case 'cleanup':
      return await runCleanup(db);

    case 'audit': {
      const n = clampInt(Number(args) || 10, 1, 20, 10);
      const rows = await db.select<{ actor: string; action: string; details: unknown; created_at: string }>(
        'bot_audit_log', `order=id.desc&limit=${n}&select=actor,action,details,created_at`);
      return rows.length
        ? '<b>Recent bot audit log</b>\n' + rows.map((r) =>
            `${ago(r.created_at)} · ${esc(r.actor)} · <b>${esc(r.action)}</b> ${esc(JSON.stringify(r.details ?? {}).slice(0, 120))}`).join('\n')
        : 'Audit log is empty.';
    }

    case 'backup': {
      const tables = ['profiles', 'media_reviews', 'site_notifications', 'site_feedback', 'banned_users', 'user_strikes', 'bot_audit_log'];
      const counts = await Promise.all(tables.map(async (t) => {
        try { return `${t},${await db.count(t)}`; } catch { return `${t},`; }
      }));
      await db.audit(actor, 'backup', {});
      return `<b>Snapshot ${new Date().toISOString().slice(0, 10)}</b>\n<pre>${esc(counts.join('\n'))}</pre>\nFor a full backup use Supabase Dashboard → Database → Backups.`;
    }

    case 'chat': {
      if (!args.trim()) return 'Usage: <code>/chat your message</code> — or simply send a normal message and I\'ll reply as AI. /reset forgets the conversation.';
      const chatId = actor.replace(/^telegram:/, '');
      return await handleAiChat(env, db, chatId, args, true);
    }

    case 'reset': {
      const chatId = actor.replace(/^telegram:/, '');
      await clearChatHistory(db, chatId);
      await db.audit(actor, 'ai_reset', {});
      return '🧹 AI conversation memory cleared for this chat. Fresh start!';
    }

    default:
      return `Unknown command. Try /help.`;
  }
}
