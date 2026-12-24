import type { Env } from '../env.ts';
import { bool, num } from '../env.ts';
import { Db } from '../supabase.ts';
import { esc } from '../telegram.ts';
import { aiEnabled, buildMessages, chatComplete, systemPrompt, NOT_CONFIGURED, type ChatMsg } from '../ai.ts';
import { judgeV2 } from '../moderation.ts';
import { modConfig } from './comments.ts';

// v2.1: conversational AI chat with per-chat memory.
// Memory lives in bot_chat_history (sql/003_ai_chat.sql); on a pre-003
// database it falls back to a capped array in bot_state, so /chat works
// either way — history just won't be tabular.

const MAX_STORED = 24; // turns kept per chat (sent to the model: last 12)

async function loadHistory(db: Db, chatId: string): Promise<ChatMsg[]> {
  try {
    const rows = await db.select<ChatMsg>(
      'bot_chat_history', `chat_id=eq.${encodeURIComponent(chatId)}&order=id.desc&limit=${MAX_STORED}&select=role,content`);
    return rows.reverse();
  } catch {
    const saved = await db.getState<ChatMsg[]>(`chat:${chatId}`).catch(() => null);
    return Array.isArray(saved) ? saved.slice(-MAX_STORED) : [];
  }
}

async function appendHistory(db: Db, chatId: string, turn: ChatMsg[]): Promise<void> {
  try {
    await db.insert('bot_chat_history', turn.map((m) => ({ chat_id: chatId, role: m.role, content: m.content })));
    return;
  } catch { /* fall through to bot_state */ }
  const cur = await db.getState<ChatMsg[]>(`chat:${chatId}`).catch(() => null);
  const next = [...(Array.isArray(cur) ? cur : []), ...turn].slice(-MAX_STORED);
  await db.setState(`chat:${chatId}`, next).catch(() => {});
}

/** /reset — forget this chat's conversation. */
export async function clearChatHistory(db: Db, chatId: string): Promise<void> {
  await db.remove('bot_chat_history', `chat_id=eq.${encodeURIComponent(chatId)}`).catch(() => []);
  await db.remove('bot_state', `key=eq.${encodeURIComponent(`chat:${chatId}`)}`).catch(() => []);
}

const hourBucket = () => new Date().toISOString().slice(0, 13); // "2026-01-01T20"

/** Rough per-chat hourly cap for public users (admins are exempt). */
async function rateLimited(env: Env, db: Db, chatId: string): Promise<boolean> {
  const limit = Math.max(1, Math.trunc(num(env.AI_RATE_PER_HOUR, 20)));
  const key = `ai_rate:${chatId}:${hourBucket()}`;
  const cur = await db.getState<{ n: number }>(key).catch(() => null);
  if ((cur?.n ?? 0) >= limit) return true;
  await db.setState(key, { n: (cur?.n ?? 0) + 1 }).catch(() => {});
  return false;
}

/**
 * One conversational turn. Returns an HTML-escaped reply ready for send().
 * Admins: always allowed when AI is configured.
 * Public users: only when AI_PUBLIC=true, in private chat, moderated and
 * rate-limited — their profanity/spam never reaches the model.
 */
export async function handleAiChat(
  env: Env,
  db: Db,
  chatId: string,
  userText: string,
  isAdmin: boolean,
): Promise<string> {
  const text = (userText ?? '').trim();
  if (!text) return 'Say something — e.g. <code>/chat Recommend a sci-fi movie for tonight</code>, or just type normally.';
  if (text.length > 2000) return 'That message is too long for chat (max 2000 characters).';

  if (!isAdmin) {
    if (!bool(env.AI_PUBLIC, false)) return 'AI chat is currently for admins only. Send /help to see what I can do.';
    if (judgeV2(text, modConfig(env)).action === 'remove') {
      return 'I can\'t continue that conversation — please keep it friendly and on-topic.';
    }
    if (await rateLimited(env, db, chatId)) {
      return 'You\'re chatting a bit too fast. Try again in a little while (hourly limit reached).';
    }
  }

  if (!aiEnabled(env)) return esc(NOT_CONFIGURED);

  try {
    const history = await loadHistory(db, chatId);
    const messages = buildMessages(systemPrompt(env), history, text);
    const reply = (await chatComplete(env, messages)).trim();
    if (!reply) return 'The AI replied with nothing — try again, or /reset to clear the conversation.';
    await appendHistory(db, chatId, [
      { role: 'user', content: text },
      { role: 'assistant', content: reply.slice(0, 4000) },
    ]);
    await db.audit(isAdmin ? 'bot' : 'public', 'ai_chat', { chat_id: chatId, chars: text.length, admin: isAdmin }).catch(() => {});
    return esc(reply.slice(0, 12000));
  } catch (e) {
    console.error('ai chat failed', e);
    return `⚠️ AI chat failed: ${esc(((e as Error).message ?? 'unknown error').slice(0, 250))}`;
  }
}
