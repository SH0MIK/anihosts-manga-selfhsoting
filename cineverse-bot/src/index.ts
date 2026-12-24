import type { Env } from './env.ts';
import { list, missingRequired } from './env.ts';
import { timingSafeEqual } from './util.ts';
import { Db } from './supabase.ts';
import { send, sendPhotoOrText, tg, notifyAdmins, esc, editMessage, answerCallback } from './telegram.ts';
import { COMMANDS, handleCommand, replyText } from './commands.ts';
import { runHealth } from './jobs/health.ts';
import { runReleases } from './jobs/releases.ts';
import { runComments } from './jobs/comments.ts';
import { runFeedback } from './jobs/feedback.ts';
import { runDigest, runCleanup, runDueScheduled, digestEnabled } from './jobs/digest.ts';
import { handleAiChat } from './jobs/aiChat.ts';
import { aiEnabled } from './ai.ts';

const makeDb = (env: Env) => new Db(env.SUPABASE_URL.replace(/\/+$/, ''), env.SUPABASE_SERVICE_ROLE_KEY);

const isAdminChat = (env: Env, chatId: string, chatType?: string) =>
  list(env.ADMIN_CHAT_IDS).includes(chatId) && chatType === 'private';

async function onTelegram(req: Request, env: Env): Promise<Response> {
  if (!timingSafeEqual(req.headers.get('x-telegram-bot-api-secret-token') ?? '', env.TELEGRAM_WEBHOOK_SECRET ?? '')) {
    return new Response('forbidden', { status: 403 });
  }
  const update = (await req.json().catch(() => null)) as any;
  if (!update) return new Response('ok');
  const db = makeDb(env);

  // v2: Telegram sometimes redelivers an update. Claim each update_id once
  // so /announce, /ban etc. cannot run twice for the same tap.
  if (typeof update.update_id === 'number') {
    const first = await db.claimUpdate(update.update_id).catch(() => true);
    if (!first) return new Response('ok (duplicate)');
  }

  // Inline buttons (feedback Approve/Reject).
  const cb = update.callback_query;
  if (cb?.data && cb?.from) {
    const chatId = String(cb.message?.chat?.id ?? cb.from.id);
    const chatType = cb.message?.chat?.type;
    const m = String(cb.data).match(/^fb:(approve|reject):(\d+)$/);
    if (!m || !isAdminChat(env, chatId, chatType)) {
      await answerCallback(env, cb.id, 'Not authorised.');
      return new Response('ok');
    }
    const reply = replyText(await handleCommand(env, db, `telegram:${chatId}`, m[1], m[2]).catch(
      (e) => `⚠️ Failed: ${esc((e as Error).message)}`));
    await answerCallback(env, cb.id, reply.replace(/<[^>]+>/g, '').slice(0, 180));
    if (cb.message?.message_id) {
      await editMessage(env, chatId, cb.message.message_id,
        `${esc(String(cb.message.text ?? 'Feedback').split('\n')[0])}\n\n${reply}`);
    }
    return new Response('ok');
  }

  const msg = update.message;
  if (!msg?.text || !msg.chat) return new Response('ok');

  const chatId = String(msg.chat.id);
  if (!isAdminChat(env, chatId, msg.chat.type)) {
    // v2.1: non-admins may use /chat in private chat when AI_PUBLIC=true
    // (handleAiChat enforces that flag, moderation and rate limits).
    // Plain messages and group chats are never answered publicly.
    const chatMatch = String(msg.text).match(/^\/chat(?:@\w+)?\s*([\s\S]*)$/);
    if (chatMatch && msg.chat.type === 'private') {
      const reply = await handleAiChat(env, db, chatId, chatMatch[1], false).catch(
        (e) => `⚠️ AI chat failed: ${esc((e as Error).message)}`);
      await send(env, chatId, reply);
      return new Response('ok');
    }
    // Lets you find your own chat id the first time you message the bot.
    await send(env, chatId, `Not authorised.\nYour chat id is <code>${esc(chatId)}</code>.\nPut it in ADMIN_CHAT_IDS to use this bot.`);
    return new Response('ok');
  }

  const m = msg.text.match(/^\/([a-zA-Z_]+)(?:@\w+)?\s*([\s\S]*)$/);
  if (!m) {
    // v2.1: a normal message in private admin chat is an AI conversation.
    // (/chat works too, and /reset forgets the conversation.)
    if (aiEnabled(env) && msg.chat.type === 'private') {
      const reply = await handleAiChat(env, db, chatId, msg.text, true).catch(
        (e) => `⚠️ AI chat failed: ${esc((e as Error).message)}`);
      await send(env, chatId, reply);
    }
    return new Response('ok');
  }
  try {
    const reply = await handleCommand(env, db, `telegram:${chatId}`, m[1].toLowerCase(), m[2].trim());
    if (typeof reply === 'string') await send(env, chatId, reply);
    else if (reply.photo) await sendPhotoOrText(env, chatId, reply.photo, reply.text);
    else await send(env, chatId, reply.text);
  } catch (e) {
    console.error(e);
    await send(env, chatId, `⚠️ Command failed: ${esc((e as Error).message)}`);
  }
  return new Response('ok');
}

async function hmacHex(secret: string, body: string): Promise<string> {
  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const sig = await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(body));
  return [...new Uint8Array(sig)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

// GitHub webhook -> Telegram ping (admins only; nothing is shown to visitors).
// v2: push, pull requests, releases and failed workflow runs.
async function onGithub(req: Request, env: Env): Promise<Response> {
  const body = await req.text();
  const sig = (req.headers.get('x-hub-signature-256') ?? '').replace(/^sha256=/, '');
  if (!env.GITHUB_WEBHOOK_SECRET) {
    return new Response('forbidden: secret not set on bot', { status: 403 });
  }
  if (!timingSafeEqual(sig, await hmacHex(env.GITHUB_WEBHOOK_SECRET, body))) {
    return new Response('forbidden: signature mismatch', { status: 403 });
  }
  const event = req.headers.get('x-github-event');
  if (event === 'ping') return new Response('pong');
  const p = JSON.parse(body) as any;
  const repo = esc(p.repository?.name ?? 'repo');

  if (event === 'push') {
    const branch = String(p.ref ?? '').replace('refs/heads/', '');
    const commits: any[] = p.commits ?? [];
    if (!commits.length) return new Response('ok');
    const lines = commits.slice(0, 5).map((c) => `• ${esc(String(c.message).split('\n')[0].slice(0, 100))}`);
    const more = commits.length > 5 ? `\n…and ${commits.length - 5} more` : '';
    await notifyAdmins(env,
      `🚀 <b>Push to ${repo}</b> (${esc(branch)}) by ${esc(p.pusher?.name ?? 'someone')}\n` +
      `${lines.join('\n')}${more}\n\nDeploy starts now. To tell visitors, send:\n<code>/update Title | Message</code>`);
    return new Response('ok');
  }

  if (event === 'pull_request') {
    const pr = p.pull_request ?? {};
    const action = String(p.action ?? '');
    const merged = pr.merged ? 'merged 🎉' : action;
    await notifyAdmins(env,
      `🔀 <b>PR #${pr.number} ${esc(merged)}</b> on ${repo}\n${esc(pr.title ?? '')}\nby ${esc(pr.user?.login ?? 'someone')}` +
      (pr.html_url ? `\n${esc(pr.html_url)}` : ''));
    return new Response('ok');
  }

  if (event === 'release' && p.action === 'published') {
    await notifyAdmins(env,
      `🏷️ <b>Release ${esc(p.release?.tag_name ?? '')}</b> on ${repo}\n${esc(p.release?.name ?? '')}` +
      (p.release?.html_url ? `\n${esc(p.release.html_url)}` : ''));
    return new Response('ok');
  }

  if (event === 'workflow_run' && p.action === 'completed' && p.workflow_run?.conclusion === 'failure') {
    await notifyAdmins(env,
      `❌ <b>Workflow failed:</b> ${esc(p.workflow_run?.name ?? 'CI')} on ${repo}\n${esc(p.workflow_run?.html_url ?? '')}`);
    return new Response('ok');
  }

  return new Response('ignored');
}

async function onSetup(req: Request, url: URL, env: Env): Promise<Response> {
  const key = req.method === 'POST'
    ? (await req.text().catch(() => '')).trim()
    : (url.searchParams.get('key') ?? '');
  if (!timingSafeEqual(key, env.SETUP_KEY ?? '')) return new Response('forbidden', { status: 403 });

  const missing = missingRequired(env);
  if (missing.length) {
    return Response.json({ ok: false, missing, note: 'Set these in Cloudflare → Settings → Variables and Secrets, redeploy, then open /setup again.' }, { status: 400 });
  }
  const hook = await tg(env, 'setWebhook', {
    url: `${url.origin}/telegram`,
    secret_token: env.TELEGRAM_WEBHOOK_SECRET,
    allowed_updates: ['message', 'callback_query'],
  });
  const cmds = await tg(env, 'setMyCommands', {
    commands: COMMANDS.map(([command, description]) => ({ command, description: description.slice(0, 120) })),
  });
  return Response.json({ webhook: hook, commands: cmds, note: 'If both say ok:true you are done. Now message your bot on Telegram.' });
}

export default {
  async fetch(req: Request, env: Env): Promise<Response> {
    const url = new URL(req.url);
    if (req.method === 'POST' && url.pathname === '/telegram') return onTelegram(req, env);
    if (req.method === 'POST' && url.pathname === '/github') return onGithub(req, env);
    if ((req.method === 'GET' || req.method === 'POST') && url.pathname === '/setup') return onSetup(req, url, env);
    if (url.pathname === '/health') return new Response('Cineverse Bot: ok');
    return new Response('Cineverse Bot', { status: 200 });
  },

  async scheduled(event: ScheduledEvent, env: Env, ctx: ExecutionContext): Promise<void> {
    const db = makeDb(env);
    const guard = async (name: string, fn: () => Promise<unknown>) => {
      try {
        await fn();
      } catch (e) {
        console.error(name, e);
        // at most one error message per job per hour
        const key = `joberr:${name}`;
        const last = await db.getState<{ at: number }>(key).catch(() => null);
        if (!last || Date.now() - last.at > 3600_000) {
          await db.setState(key, { at: Date.now() }).catch(() => {});
          await notifyAdmins(env, `⚠️ Bot job <b>${esc(name)}</b> failed: ${esc((e as Error).message)}`).catch(() => {});
        }
      }
    };
    if (event.cron === '0 */6 * * *') {
      ctx.waitUntil(guard('releases', () => runReleases(env, db, true)));
    } else if (event.cron === '15 4 * * *') {
      // v2 daily: digest + housekeeping + anything scheduled
      ctx.waitUntil(Promise.all([
        guard('digest', async () => { if (digestEnabled(env)) await notifyAdmins(env, await runDigest(env, db)); }),
        guard('cleanup', () => runCleanup(db)),
        guard('scheduled', () => runDueScheduled(env, db)),
      ]));
    } else {
      // */5: health + moderation + feedback + due scheduled announcements
      ctx.waitUntil(Promise.all([
        guard('health', () => runHealth(env, db, true)),
        guard('comments', () => runComments(env, db)),
        guard('feedback', () => runFeedback(env, db)),
        guard('scheduled', () => runDueScheduled(env, db)),
      ]));
    }
  },
};
