# Cineverse Bot v2 (advanced)

A separate Cloudflare Worker that looks after your Cineverse site and talks to you on Telegram.
It connects to the same Supabase project as your site. Your site code is not part of this repo.

v1 watched health, deleted bad comments, posted new releases and forwarded feedback.
**v2 keeps every v1 command and behaviour**, and adds moderation with mutes and a human
review queue, inline-button feedback approval, scheduled announcements, a daily digest,
TMDB search/trending from Telegram, uptime history, cleanup jobs, webhook dedupe,
retrying API clients, unit tests and CI.

## What it does

| Job | How often | What you get |
|---|---|---|
| Site health | every 5 min | Telegram alert if the website, Supabase (DB + Auth) or TMDB goes down, and when it is back. Slow-but-up services are flagged 🐌. Every check is recorded for `/uptime`. |
| Comment moderation | every 5 min | Removes comments with bad language, non-allowed links or scam phrases, gives a strike, tells you. Flood/repeat detection is now **time-aware**. Soft signals (all-caps, emoji floods) are **held for your review** instead of deleted. Repeat offenders are **auto-muted**. |
| New releases | every 6 hours | Adds "New movie / New show / Trending / Coming soon" items to the site's notification bell, with ratings and expiry dates so the bell stays fresh. |
| Feedback | every 5 min | New site feedback arrives on Telegram **with ✅ Approve / 🗑 Reject buttons** — one tap, no typing ids. |
| Scheduled posts | every 5 min tick | Announcements you scheduled with `/schedule +2h …` are published when due. |
| Daily digest + cleanup | daily 04:15 UTC | One digest message (users, comments, pending feedback/review queue, health) and housekeeping: expired notifications, old audit/health rows are deleted. |
| GitHub events | on push/PR/release/CI failure | Telegram ping for pushes, pull requests, releases and failed workflow runs. |
| Admin | when you ask | 38 commands: stats, search, trending, mutes, bans, strikes, review queue, audit log and more (below). |

Only the Telegram chat ids you list can give it commands. Everyone else is refused.

## Upgrading from v1 (about 5 minutes)

Your v1 data and commands keep working. The bot also runs fine *before* you do step 1 —
v2-only features simply stay quiet until their tables exist.

1. **Database**: Supabase → SQL Editor → paste **`sql/002_advanced.sql`** → Run.
   (Additive only: mutes, review queue, scheduled posts, health history, dedupe.)
2. **Move your chat id**: v1 had `ADMIN_CHAT_IDS` committed in `wrangler.toml`.
   v2 ships it empty. Set it as a plain variable in
   Cloudflare → your worker → Settings → Variables and Secrets (`ADMIN_CHAT_IDS`).
3. **Deploy** the new code (`npx wrangler deploy`, or let Cloudflare build from GitHub).
   New cron added: `15 4 * * *` (digest/cleanup) — `wrangler.toml` already lists it;
   if you pasted `dist/worker.js` into the dashboard instead, add that cron by hand too.
4. **Re-run setup**: open `https://YOUR-WORKER.workers.dev/setup?key=YOUR_SETUP_KEY`
   once. This re-registers the webhook (now also accepting button taps) and the new
   command menu. `/setup` now also tells you if a required secret is missing.
5. Optional: in GitHub → repo Settings → Webhooks, tick **Pull requests**,
   **Releases** and **Workflow runs** events to get those pings.

## Fresh setup (about 20 minutes)

### 1. Create the Telegram bot
1. In Telegram, open **@BotFather**, send `/newbot`, pick a name and a username.
2. Copy the **token** it gives you. Keep it private.

### 2. Supabase
1. Supabase dashboard, **SQL Editor, New query**. Paste all of `sql/001_bot_and_notifications.sql` and press **Run**. Then paste all of **`sql/002_advanced.sql`** and press **Run**. Both are additive-only and safe to re-run.
2. Go to **Project Settings, API Keys** and copy the **service_role** (secret) key. This key can do anything in your database. It goes only into Cloudflare secrets, never into the site, never into GitHub.

### 3. TMDB
Use your TMDB **API Read Access Token** (TMDB account, Settings, API).

### 4. GitHub
Create a new **private** repo, for example `cineverse-bot`, and upload everything from this folder (not `node_modules`). Run `npm run bundle` first if you want the ready-to-paste `dist/worker.js`.

### 5. Cloudflare
1. **Workers & Pages, Create, Import a repository**, choose `cineverse-bot`. Keep the defaults (deploy command `npx wrangler deploy`).
2. Open the worker, **Settings, Variables and Secrets**. Add these as **Secret**:
   - `SUPABASE_SERVICE_ROLE_KEY`: from step 2
   - `TELEGRAM_BOT_TOKEN`: from step 1
   - `TELEGRAM_WEBHOOK_SECRET`: invent a long random string
   - `SETUP_KEY`: invent another long random string
   - `TMDB_READ_TOKEN`: from step 3
3. Add plain variable `ADMIN_CHAT_IDS` (your Telegram chat id — see step 6). Check `SUPABASE_URL` / `SITE_URL` in `wrangler.toml` are right.
4. Open `https://YOUR-WORKER.workers.dev/setup?key=YOUR_SETUP_KEY`. You should see `"ok":true` twice. This connects Telegram to the bot and registers the command menu.

### 6. Make yourself admin
1. In Telegram, send any message to your bot. It replies with your **chat id**.
2. In Cloudflare, add the plain variable `ADMIN_CHAT_IDS` with that number (several ids: comma separated), save and deploy.
3. Send `/help`. Then `/status`.

### 7. Check the site side
Upload the new site version (separate zip) so the bell and `/notifications` page exist. Send `/announce Hello | Testing the bell`. It should appear in the bell within a moment.

## Commands (v2)

Everything from v1, plus the bold new ones:

**Everyday** `/status` `/stats` `/health` **`/ping`** **`/uptime`**
**Announcements** `/announce` `/update` **`/schedule +2h Title | Message | /link`** **`/scheduled`** **`/unschedule id`**
**Bell** `/notifications` `/delnotif id`
**TMDB** `/releases` **`/trending movie|tv|all`** **`/search Dune`**
**Comments** `/comments` `/delcomment id` **`/queue`** **`/keep queue_id`** **`/dropq queue_id`**
**Users** `/user …` `/ban` `/unban` `/banned` **`/mute user_id minutes`** **`/unmute`** **`/muted`** **`/warn`** **`/clearstrikes`** `/strikes`
**Feedback** `/feedback` `/approve` `/reject` — or just tap the buttons under each feedback message
**Housekeeping** **`/digest`** **`/cleanup`** **`/audit [n]`** **`/backup`**
`/help`

## How v2 moderation decides

| Signal | Action |
|---|---|
| Profanity (incl. leet/dotted/spaced evasions), links to non-allowed domains, scam phrases ("double your money", crypto giveaways…) | **Removed immediately** + 1 strike |
| 6+ comments in 10 seconds, or the same message 3× in a minute | **Removed** + strike (time-based now — posting spread over 5 minutes is fine) |
| From a banned or muted user | **Removed** (mute enforced by DB policy from sql/002, banned by sql/001) |
| ALL-CAPS shouting, 13+ emojis, 12+ repeated characters | **Held in `/queue`** — comment stays live until you `/keep` or `/dropq` it |
| 5 strikes (configurable) | **Auto-muted** on the escalation ladder (30 min → 24 h), `/unmute` to undo instantly |

## Settings (all optional environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `MIN_POPULARITY` | `30` | TMDB popularity floor for release notifications |
| `MIN_RATING` | `0` | TMDB vote average floor for release notifications |
| `MAX_RELEASES_PER_RUN` | `5` | Cap per releases run |
| `AUTO_MUTE_AT_STRIKES` | `5` | Strikes before auto-mute (`0` disables) |
| `HEALTH_FAIL_THRESHOLD` | `2` | Consecutive failed checks before a DOWN alert (at the 5-min cron, 2 ≈ 10 min) |
| `DIGEST_ENABLED` | `true` | Daily digest on/off (`false`/`0` = off) |
| `ALLOWED_DOMAINS` / `BANNED_WORDS` | built-in lists | Extra comment domains/words, comma separated |
| `GITHUB_WEBHOOK_SECRET` | — | Enables the `/github` webhook |

## Files

- `src/index.ts` — entry: Telegram webhook (commands **and** button taps, with update dedupe), GitHub webhook, `/setup`, cron routing
- `src/commands.ts` — all 38 Telegram commands
- `src/moderation.ts` — pure moderation brain (unit-tested)
- `src/jobs/` — `health.ts`, `comments.ts`, `releases.ts`, `feedback.ts`, `digest.ts` (digest + cleanup + scheduled posts)
- `src/tmdb.ts`, `src/telegram.ts`, `src/supabase.ts`, `src/util.ts` — clients; v2 adds timeouts, retries (incl. Telegram 429s), long-message splitting and button support
- `sql/001_*.sql` — v1 tables (notifications, strikes, bans) · `sql/002_advanced.sql` — v2 tables (mutes, review queue, scheduling, health history, dedupe)
- `src/components/moderation/ModerationPanel.tsx` — optional moderator dashboard **for the site repo** (it needs the site's React/Supabase deps, so it is excluded from this Worker's typecheck; copy it into the site when you use it)
- `supabase/001_cineverse_bot.sql` — the separate server-side moderation RPC schema for community chat (unchanged from v1)
- `test/` — `node --test` unit tests (moderation, spam windows, utilities). Run `npm test` (needs Node ≥ 22).
- `dist/worker.js` — ready bundle; regenerate with `npm run bundle`
- `.github/workflows/ci.yml` — typecheck + tests + bundle on every push/PR

## Development

```bash
npm ci
npm run typecheck   # worker code only (ModerationPanel.tsx excluded, see above)
npm test            # 14 unit tests, no network needed
npm run bundle      # -> dist/worker.js
npm run dev         # wrangler dev (needs .dev.vars, see .dev.vars.example)
```

Imports use explicit `.ts` extensions so the same files run under Node's test
runner and inside the Worker.

## Honest limits

- Comment removal is still **after the fact** (within ~5 minutes) unless the
  DB policies from sql/001 (bans) and sql/002 (mutes) reject the insert — those
  two *are* instant for site-signed-in users. Soft-signal comments in the
  review queue stay visible until you decide; that is deliberate.
- Your comments table currently lets anyone insert/edit/delete (its policies
  are open). The bot cleans up, but it does not close that hole. sql/001/002
  only *add* restrictive rules for banned/muted users; tightening the rest
  touches the comments code, so it is left to you.
- A ban works on the user id the comment is sent with. Guests and people who
  make new accounts can come back. Mutes/bans are always your decision;
  auto-mute is reversible with `/unmute`.
- Health checks run from Cloudflare, so they show if the services are up, not
  whether a visitor's ISP blocks Supabase. `/uptime` covers only the bot's
  own recent checks (needs sql/002).
- v2 was tested with unit tests, typecheck, a bundled-worker smoke test and
  simulated Supabase/TMDB/Telegram data paths — not yet against your live
  accounts. Run the upgrade steps and tell me what you see.

## Rollback

v2 is backward compatible: sql/002 only adds tables/columns (dropping the
`media_reviews` mute policy is documented in the file). Redeploying v1 code
against a v2 database is safe; v1 simply ignores the new tables.
