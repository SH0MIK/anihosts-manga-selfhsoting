-- ==============================================================
-- Cineverse Bot v2 (advanced): mutes, review queue, scheduling,
-- health history and webhook dedupe.
-- Run AFTER sql/001_bot_and_notifications.sql in Supabase SQL Editor.
-- Safe to run more than once. Additive only.
-- The bot also works WITHOUT this file (v2 features that need these
-- tables degrade gracefully to v1 behaviour), but /mute, /queue,
-- /schedule and /uptime need it.
-- ==============================================================

-- 1) Mutes: a timed, softer punishment than a ban.
CREATE TABLE IF NOT EXISTS public.bot_mutes (
    user_id     TEXT PRIMARY KEY,
    muted_until TIMESTAMPTZ NOT NULL,
    reason      TEXT,
    muted_by    TEXT,            -- 'bot' (auto-mute) or 'telegram:<chat id>'
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_bot_mutes_until ON public.bot_mutes (muted_until);

-- 2) Telegram webhook dedupe: one row per processed update_id.
CREATE TABLE IF NOT EXISTS public.bot_processed_updates (
    update_id     BIGINT PRIMARY KEY,
    processed_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 3) Human review queue: soft-signal comments (all-caps, emoji floods…)
-- are held here instead of being deleted. The comment stays live on the
-- site until an admin runs /dropq (deletes it) or /keep (approves it).
CREATE TABLE IF NOT EXISTS public.mod_review_queue (
    id          BIGSERIAL PRIMARY KEY,
    comment_id  BIGINT,          -- media_reviews.id at scan time
    user_id     TEXT NOT NULL,
    user_name   TEXT,
    content     TEXT,
    media_type  TEXT,
    media_id    BIGINT,
    reason      TEXT NOT NULL,
    kind        TEXT,
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'approved', 'rejected')),
    created_by  TEXT NOT NULL DEFAULT 'bot',
    decided_by  TEXT,
    decided_at  TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_review_queue_pending
    ON public.mod_review_queue (created_at DESC) WHERE status = 'pending';

-- 4) Scheduled announcements published by the 5-minute cron tick.
CREATE TABLE IF NOT EXISTS public.bot_scheduled_notifications (
    id          BIGSERIAL PRIMARY KEY,
    kind        TEXT NOT NULL DEFAULT 'announcement'
                CHECK (kind IN ('release', 'update', 'announcement', 'alert')),
    title       TEXT NOT NULL,
    body        TEXT,
    link        TEXT,
    run_at      TIMESTAMPTZ NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'sent', 'cancelled')),
    created_by  TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sent_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_scheduled_due
    ON public.bot_scheduled_notifications (run_at) WHERE status = 'pending';

-- 5) Health-check history, powers /uptime.
CREATE TABLE IF NOT EXISTS public.bot_health_history (
    id          BIGSERIAL PRIMARY KEY,
    check_name  TEXT NOT NULL,
    ok          BOOLEAN NOT NULL,
    status      TEXT,
    ms          INTEGER,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_health_history_created
    ON public.bot_health_history (created_at DESC);

-- 6) Lock everything down: only the bot's service-role key can touch
--    these tables. No policies = nobody on the website can read/write.
ALTER TABLE public.bot_mutes                   ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.bot_processed_updates       ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.mod_review_queue            ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.bot_scheduled_notifications ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.bot_health_history          ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.bot_mutes, public.bot_processed_updates, public.mod_review_queue,
            public.bot_scheduled_notifications, public.bot_health_history
    FROM anon, authenticated;

-- 7) Strike bookkeeping: when the last violation happened.
ALTER TABLE public.user_strikes
    ADD COLUMN IF NOT EXISTS last_violated_at TIMESTAMPTZ;
UPDATE public.user_strikes SET last_violated_at = updated_at WHERE last_violated_at IS NULL;

-- Index so the daily cleanup of expired bell items stays cheap.
CREATE INDEX IF NOT EXISTS idx_site_notifications_expires
    ON public.site_notifications (expires_at);

-- 8) OPTIONAL (same pattern as the banned-user rule in 001): muted users
-- cannot post new comments at all, enforced by the database itself —
-- not just removed by the bot up to 5 minutes later.
-- To undo: DROP POLICY "Bot: muted users cannot comment" ON public.media_reviews;
CREATE OR REPLACE FUNCTION public.cbot_is_muted(uid TEXT)
RETURNS BOOLEAN
LANGUAGE sql SECURITY DEFINER STABLE
SET search_path = public
AS $$ SELECT EXISTS (SELECT 1 FROM public.bot_mutes
                    WHERE user_id = uid AND muted_until > NOW()) $$;
GRANT EXECUTE ON FUNCTION public.cbot_is_muted(TEXT) TO anon, authenticated;

DROP POLICY IF EXISTS "Bot: muted users cannot comment" ON public.media_reviews;
CREATE POLICY "Bot: muted users cannot comment"
ON public.media_reviews AS RESTRICTIVE FOR INSERT TO public
WITH CHECK (NOT public.cbot_is_muted(user_id));
