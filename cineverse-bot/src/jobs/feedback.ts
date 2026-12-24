import type { Env } from '../env.ts';
import { list } from '../env.ts';
import { Db } from '../supabase.ts';
import { sendPhotoOrText, esc, type InlineKeyboard } from '../telegram.ts';

export interface FeedbackRow {
  id: number; user_id: string; user_name: string; rating: number; message: string;
  image_url: string | null; status: string; created_at: string;
}

export const stars = (n: number) => '★'.repeat(n) + '☆'.repeat(Math.max(0, 5 - n));

export function describe(f: FeedbackRow): string {
  return `📝 <b>New feedback #${f.id}</b>\n${stars(f.rating)} from ${esc(f.user_name)}\n\n${esc(f.message.slice(0, 500))}\n\n` +
    `Show it on the site: <code>/approve ${f.id}</code>\nDelete it: <code>/reject ${f.id}</code>`;
}

/** v2: ✅/🗑 buttons under each feedback message (callback data handled in index.ts). */
export const feedbackKeyboard = (id: number): InlineKeyboard => ({
  inline_keyboard: [[
    { text: '✅ Approve', callback_data: `fb:approve:${id}` },
    { text: '🗑 Reject', callback_data: `fb:reject:${id}` },
  ]],
});

/** Tell the admins about each new pending feedback once (with its picture).
 *  v2: a row is marked notified only if at least one admin actually got it. */
export async function runFeedback(env: Env, db: Db): Promise<number> {
  const rows = await db.select<FeedbackRow>('site_feedback', 'status=eq.pending&notified=eq.false&order=id.asc&limit=10');
  let sent = 0;
  for (const f of rows) {
    const results = await Promise.allSettled(
      list(env.ADMIN_CHAT_IDS).map((id) => sendPhotoOrText(env, id, f.image_url, describe(f), feedbackKeyboard(f.id))),
    );
    const delivered = results.some((r) => r.status === 'fulfilled' && r.value);
    if (!delivered) continue;
    sent++;
    await db.update('site_feedback', `id=eq.${f.id}`, { notified: true });
  }
  return sent;
}

/** Removes the picture from storage (best effort). */
export async function deleteFeedbackImage(env: Env, imageUrl: string | null): Promise<void> {
  if (!imageUrl) return;
  const m = imageUrl.match(/\/storage\/v1\/object\/public\/feedback\/(.+)$/);
  if (!m) return;
  const base = env.SUPABASE_URL.replace(/\/+$/, '');
  const key = env.SUPABASE_SERVICE_ROLE_KEY;
  const headers: Record<string, string> = key.startsWith('sb_secret_') ? { apikey: key } : { apikey: key, Authorization: `Bearer ${key}` };
  await fetch(`${base}/storage/v1/object/feedback/${m[1]}`, { method: 'DELETE', headers }).catch(() => {});
}
