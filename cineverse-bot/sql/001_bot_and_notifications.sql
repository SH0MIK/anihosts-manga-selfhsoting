-- ==============================================================
-- Cineverse Bot: notifications + bot tables
-- Safe to run more than once. Additive only: it does not change
-- any existing table, and does not touch the comments code.
-- Run in Supabase -> SQL Editor -> New query -> Run.
-- ==============================================================

-- 1) Site notifications (shown in the bell + /notifications page on the site)
CREATE TABLE IF NOT EXISTS public.site_notifications (
    id          BIGSERIAL PRIMARY KEY,
    kind        TEXT NOT NULL DEFAULT 'announcement'
                CHECK (kind IN ('release', 'update', 'announcement', 'alert')),
    title       TEXT NOT NULL,
    body        TEXT,
    image_url   TEXT,            -- TMDB poster path like /abc.jpg, or a full https URL
    link        TEXT,            -- site path like /movies/123, or a full https URL
    media_id    BIGINT,
    media_type  TEXT CHECK (media_type IN ('movie', 'tv')),
    dedupe_key  TEXT UNIQUE,     -- stops the bot adding the same release twice
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_site_notifications_created
    ON public.site_notifications (created_at DESC);

ALTER TABLE public.site_notifications ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Public read notifications" ON public.site_notifications;
CREATE POLICY "Public read notifications"
ON public.site_notifications FOR SELECT
USING (expires_at IS NULL OR expires_at > NOW());
-- No insert/update/delete policies: only the bot (service role key) can write.

-- 2) Bot private tables (nobody on the website can read or write these)
CREATE TABLE IF NOT EXISTS public.bot_state (
    key         TEXT PRIMARY KEY,
    value       JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.bot_audit_log (
    id          BIGSERIAL PRIMARY KEY,
    actor       TEXT NOT NULL,           -- 'bot' or 'telegram:<chat id>'
    action      TEXT NOT NULL,
    details     JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_bot_audit_created ON public.bot_audit_log (created_at DESC);

CREATE TABLE IF NOT EXISTS public.user_strikes (
    user_id     TEXT PRIMARY KEY,
    strikes     INTEGER NOT NULL DEFAULT 0,
    last_reason TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.banned_users (
    user_id     TEXT PRIMARY KEY,
    reason      TEXT,
    banned_by   TEXT,
    banned_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.bot_state     ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.bot_audit_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.user_strikes  ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.banned_users  ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.bot_state, public.bot_audit_log, public.user_strikes, public.banned_users
    FROM anon, authenticated;

-- 3) OPTIONAL but recommended: banned users cannot post new comments.
-- This is an extra rule on media_reviews. It does not edit your existing
-- policies or CommentsSection. To undo it later:
--   DROP POLICY "Bot: banned users cannot comment" ON public.media_reviews;
CREATE OR REPLACE FUNCTION public.cbot_is_banned(uid TEXT)
RETURNS BOOLEAN
LANGUAGE sql SECURITY DEFINER STABLE
SET search_path = public
AS $$ SELECT EXISTS (SELECT 1 FROM public.banned_users WHERE user_id = uid) $$;
GRANT EXECUTE ON FUNCTION public.cbot_is_banned(TEXT) TO anon, authenticated;

DROP POLICY IF EXISTS "Bot: banned users cannot comment" ON public.media_reviews;
CREATE POLICY "Bot: banned users cannot comment"
ON public.media_reviews AS RESTRICTIVE FOR INSERT TO public
WITH CHECK (NOT public.cbot_is_banned(user_id));
