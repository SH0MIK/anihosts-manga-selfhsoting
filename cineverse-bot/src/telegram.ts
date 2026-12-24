import type { Env } from './env.ts';
import { list } from './env.ts';
import { chunkText, sleep } from './util.ts';

export const esc = (s: unknown) =>
  String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

export interface InlineKeyboard {
  inline_keyboard: { text: string; callback_data: string }[][];
}

/**
 * v2: retry transient failures. Telegram answers 429 with
 * parameters.retry_after — we honour it instead of dropping the message.
 */
export async function tg(env: Env, method: string, body: object): Promise<any> {
  let last: any = null;
  for (let attempt = 1; attempt <= 3; attempt++) {
    try {
      const res = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(10_000),
      });
      const json = (await res.json().catch(() => null)) as any;
      last = json;
      if (json?.ok) return json;
      const retryAfter = Number(json?.parameters?.retry_after ?? 0);
      const retryable = res.status === 429 || res.status >= 500;
      if (!retryable || attempt === 3) return json ?? { ok: false, description: `HTTP ${res.status}` };
      await sleep(retryAfter > 0 ? retryAfter * 1000 : 500 * attempt);
    } catch (e) {
      last = { ok: false, description: (e as Error).message };
      if (attempt === 3) return last;
      await sleep(500 * attempt);
    }
  }
  return last;
}

/** v2: long replies are sent as several messages instead of being cut off. */
export async function send(env: Env, chatId: string | number, html: string, keyboard?: InlineKeyboard): Promise<void> {
  const chunks = chunkText(html);
  for (let i = 0; i < chunks.length; i++) {
    await tg(env, 'sendMessage', {
      chat_id: chatId,
      text: chunks[i],
      parse_mode: 'HTML',
      disable_web_page_preview: true,
      ...(keyboard && i === 0 ? { reply_markup: keyboard } : {}),
    });
  }
}

export async function notifyAdmins(env: Env, html: string): Promise<void> {
  await Promise.allSettled(list(env.ADMIN_CHAT_IDS).map((id) => send(env, id, html)));
}

/** Edit a previously sent message (used after an inline button is pressed). */
export async function editMessage(env: Env, chatId: string | number, messageId: number, html: string): Promise<void> {
  await tg(env, 'editMessageText', {
    chat_id: chatId,
    message_id: messageId,
    text: html.slice(0, 3900),
    parse_mode: 'HTML',
    disable_web_page_preview: true,
  });
}

/** Acknowledge an inline-button press so Telegram stops showing a spinner. */
export async function answerCallback(env: Env, callbackId: string, text?: string): Promise<void> {
  await tg(env, 'answerCallbackQuery', { callback_query_id: callbackId, ...(text ? { text: text.slice(0, 200) } : {}) });
}

/** Sends a photo with a caption; falls back to plain text if Telegram cannot fetch the image.
 *  Returns true only if a message was actually delivered. */
export async function sendPhotoOrText(
  env: Env,
  chatId: string | number,
  photoUrl: string | null,
  html: string,
  keyboard?: InlineKeyboard,
): Promise<boolean> {
  if (photoUrl) {
    const caption = html.length > 1000 ? html.slice(0, 1000) + '…' : html;
    const r = await tg(env, 'sendPhoto', {
      chat_id: chatId,
      photo: photoUrl,
      caption,
      parse_mode: 'HTML',
      ...(keyboard ? { reply_markup: keyboard } : {}),
    });
    if (r?.ok) return true;
  }
  const plain = photoUrl ? `${html}\n\n🖼 ${esc(photoUrl)}` : html;
  const r = await tg(env, 'sendMessage', {
    chat_id: chatId,
    text: plain.slice(0, 3900),
    parse_mode: 'HTML',
    disable_web_page_preview: true,
    ...(keyboard ? { reply_markup: keyboard } : {}),
  });
  return !!r?.ok;
}
