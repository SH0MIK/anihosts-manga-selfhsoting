-- ==============================================================
-- Cineverse Bot v2.1: AI chat memory
-- Run AFTER sql/001 and sql/002 in Supabase SQL Editor. Optional:
-- the bot works without it (conversation memory then falls back to
-- a capped list in bot_state). Additive only, safe to re-run.
-- NOTE: chat contents are stored here. Only enable public AI chat
-- (AI_PUBLIC=true) if you are comfortable with that.
-- ==============================================================

CREATE TABLE IF NOT EXISTS public.bot_chat_history (
    id          BIGSERIAL PRIMARY KEY,
    chat_id     TEXT NOT NULL,       -- Telegram chat id (as text)
    role        TEXT NOT NULL CHECK (role IN ('system', 'user', 'assistant')),
    content     TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_chat_history_chat
    ON public.bot_chat_history (chat_id, id DESC);

-- Only the bot's service-role key can read/write chat history.
ALTER TABLE public.bot_chat_history ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.bot_chat_history FROM anon, authenticated;
