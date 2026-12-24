# Cineverse Bot v2.2 (advanced command search + AI chat)

A separate Cloudflare Worker that looks after your Cineverse site and talks to you on Telegram.
It connects to the same Supabase project as your site. Your site code is not part of this repo.

v1 watched health, deleted bad comments, posted new releases and forwarded feedback.
v2 added moderation with mutes and a human review queue, inline-button feedback approval,
scheduled announcements, a daily digest, TMDB search/trending from Telegram, uptime history,
cleanup jobs, webhook dedupe, retrying API clients, unit tests and CI.
**v2.1 adds AI chat**: talk to the bot normally, like ChatGPT, in your private chat —
or with `/chat` — with per-chat memory via Cloudflare Workers AI (no API key needed)
or any OpenAI-compatible API.
**v2.2 adds everything-search by command**: `/find` searches users, TMDB, comments,
notifications and feedback in one go; `/movie`, `/show`, `/person`, `/episodes`,
`/episode`, `/similar`, `/credits`, `/providers`, `/top`, `/popular`, `/upcoming`
return full details with posters — no VM agent or extra setup needed.

Everything from v1/v2 keeps working unchanged.

## What it does

| Job | How often | What you get |
|---|---|---|
| **AI chat (new in v2.1)** | when you type | Normal conversation in private chat — just type, no command needed (admins), or `/chat …` from anyone if `AI_PUBLIC=true`. Remembers the conversation per chat; `/reset` forgets it. |
| Site health | every 5 min | Telegram alert if the website, Supabase (DB + Auth) or TMDB goes down, and when it is back. Slow-but-up services are flagged 🐌. Every check is recorded for `/uptime`. |
| Comment moderation | every 5 min | Removes comments with bad language, non-allowed links or scam phrases, gives a strike, tells you. Flood/repeat detection is **time-aware**. Soft signals (all-caps, emoji floods) are **held for your review** instead of deleted. Repeat offenders are **auto-muted**. |
| New releases | every 6 hours | Adds "New movie / New show / Trending / Coming soon" items to the site's notification bell, with ratings and expiry dates so the bell stays fresh. |
| Feedback | every 5 min | New site feedback arrives on Telegram **with ✅ Approve / 🗑 Reject buttons** — one tap, no typing ids. |
| Scheduled posts | every 5 min tick | Announcements you scheduled with `/schedule +2h …` are published when due. |
| Daily digest + cleanup | daily 04:15 UTC | One digest message (users, comments, pending feedback/review queue, health) and housekeeping: expired notifications, old audit/health rows, stale chat data are deleted. |
| GitHub events | on push/PR/release/CI failure | Telegram ping for pushes, pull requests, releases and failed workflow runs. |
| Search / details | when you ask | **53 commands.** `/find` (everything, one query), `/movie` `/show` `/person` with posters, episodes, credits, streaming providers, top/popular/upcoming lists, plus all admin commands. |

Only admin chat ids can give admin commands. Everyone else is refused — except
`/chat` in private chat when you set `AI_PUBLIC=true` (moderated + rate-limited, see below).

## AI chat (v2.1)

Two ways to talk to it:

- **Just type normally** in your private chat with the bot (admins). Replies keep
  context from earlier messages in that chat, like a normal AI chat.
- **`/chat <message>`** anywhere the command is accepted; **`/reset`** clears the memory.

Backends (pick one, same interface):

| Backend | Setup | Cost/notes |
|---|---|---|
| **Cloudflare Workers AI** (default) | Nothing extra — `wrangler.toml` already has the `[ai]` binding. Just deploy. | Uses your account's Workers AI quota (free tier includes daily neurons). Model default `@cf/meta/llama-3.1-8b-instruct`, override with `AI_MODEL`. |
| **OpenAI-compatible API** | Set secret `AI_API_KEY`, `AI_PROVIDER=openai`, optionally `AI_MODEL` / `AI_BASE_URL` (OpenAI, OpenRouter, Groq, …) | Pay-as-you-go per provider. |

Selection logic: `AI_PROVIDER` wins; otherwise an API key means OpenAI-compatible,
otherwise the Workers AI binding is used, otherwise AI chat replies with setup
instructions instead of failing.

Memory: last turns per chat are stored in `bot_chat_history` (`sql/003_ai_chat.sql`,
optional — without it, a capped memory in `bot_state` is used). **Chats are stored
in your Supabase database**; don't use public AI chat for anything sensitive.

Public mode (`AI_PUBLIC=true`): non-admins can `/chat` in **private** chat only
(never groups, never plain messages). Their messages are run through the comment
moderator first (profanity/scam is refused), capped at 20/hour per chat
(`AI_RATE_PER_HOUR`), and AI replies are HTML-escaped so model output can't break
or inject Telegram markup. Admins are exempt from the cap and moderation.

## Upgrading from v1/v2 (about 5 minutes)

Your existing data and commands keep working. The bot also runs fine *before* you
do the SQL steps — v2/v2.1-only features simply stay quiet until their tables exist.

1. **Database**: Supabase → SQL Editor → paste **`sql/002_advanced.sql`** → Run.
   For tabular AI memory also paste **`sql/003_ai_chat.sql`** → Run.
2. **Move your chat id** (from v1): set `ADMIN_CHAT_IDS` as a plain variable in
   Cloudflare → your worker → Settings → Variables and Secrets.
3. **Deploy** the new code (`npx wrangler deploy`, or let Cloudflare build from GitHub).
   New crons since v1: `15 4 * * *` (digest/cleanup) — `wrangler.toml` already lists it;
   if you pasted `dist/worker.js` into the dashboard instead, add that cron by hand too.
   v2.1 also adds the `[ai]` Workers AI binding (already in `wrangler.toml`).
4. **Re-run setup**: open `https://YOUR-WORKER.workers.dev/setup?key=YOUR_SETUP_KEY`
   once. This re-registers the webhook (now also accepting button taps) and the
   command menu (now 53 commands, including `/find` and the full-detail lookups).
5. Optional: in GitHub → repo Settings → Webhooks, tick **Pull requests**,
   **Releases** and **Workflow runs** events to get those pings.

## Fresh setup (about 20 minutes)

### 1. Create the Telegram bot
1. In Telegram, open **@BotFather**, send `/newbot`, pick a name and a username.
2. Copy the **token** it gives you. Keep it private.

### 2. Supabase
1. Supabase dashboard, **SQL Editor, New query**. Paste all of `sql/001_bot_and_notifications.sql` and press **Run**. Then paste **`sql/002_advanced.sql`**, then **`sql/003_ai_chat.sql`**, each Run. All are additive-only and safe to re-run.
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
3. Add plain variable `ADMIN_CHAT_IDS` (your Telegram chat id — see step 6). Check `SUPABASE_URL` / `SITE_URL` in `wrangler.toml` are right. AI chat needs no key: the `[ai]` binding in `wrangler.toml` enables Workers AI on deploy.
4. Open `https://YOUR-WORKER.workers.dev/setup?key=YOUR_SETUP_KEY`. You should see `"ok":true` twice. This connects Telegram to the bot and registers the command menu.

### 6. Make yourself admin
1. In Telegram, send any message to your bot. It replies with your **chat id**.
2. In Cloudflare, add the plain variable `ADMIN_CHAT_IDS` with that number (several ids: comma separated), save and deploy.
3. Send `/help`. Then `/status`. Then just type `hello` — the AI should answer.

### 7. Check the site side
Upload the new site version (separate zip) so the bell and `/notifications` page exist. Send `/announce Hello | Testing the bell`. It should appear in the bell within a moment.

## Commands (v2.2)

Everything from v1/v2, plus the bold new ones:

**AI chat** `/chat message` (or just type normally in private chat) `/reset` (forget this chat's AI memory)
**Search everything** **`/find <anything>`** — users + TMDB titles + comments + bell + feedback in one answer
**Everyday** `/status` `/stats` `/health` `/ping` `/uptime`
**Announcements** `/announce` `/update` `/schedule +2h Title | Message | /link` `/scheduled` `/unschedule id`
**Bell** `/notifications` `/delnotif id`
**TMDB** `/releases` `/trending movie|tv|all` `/search Dune` **`/movie <id|title>`** **`/show <id|title>`** (full details + poster) **`/person <name>`** **`/episodes <tv id> <season>`** **`/episode <tv id> <s> <e>`** **`/similar movie|tv <id|title>`** **`/credits …`** **`/providers …`** (where to stream, IN) **`/top` `/popular` `/upcoming`**
**Comments** `/comments` `/delcomment id` **`/searchcomments <words>`** `/queue` `/keep queue_id` `/dropq queue_id`
**Users** `/user …` (now full profile: favourites/watchlist/history/feedback counts, mute/ban, latest comments) `/ban` `/unban` `/banned` `/mute user_id minutes` `/unmute` `/muted` `/warn` `/clearstrikes` `/strikes`
**Feedback** `/feedback` `/approve` `/reject` — or just tap the buttons under each feedback message
**Housekeeping** `/digest` `/cleanup` `/audit [n]` `/backup`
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
| `AI_PROVIDER` | auto | `workers` (Workers AI binding), `openai` (API key), or `off` |
| `AI_MODEL` | per provider | e.g. `@cf/meta/llama-3.1-8b-instruct` or `gpt-4o-mini` |
| `AI_API_KEY` / `AI_BASE_URL` | — / `https://api.openai.com/v1` | For OpenAI-compatible backends (OpenRouter, Groq, …) |
| `AI_SYSTEM_PROMPT` | built-in persona | Extra owner instructions appended to the system prompt |
| `AI_PUBLIC` | `false` | `true` lets non-admins use `/chat` in private chat (moderated, rate-limited) |
| `AI_RATE_PER_HOUR` | `20` | Public `/chat` messages per hour per chat |
| `TMDB_REGION` | `IN` | Country code for `/providers` streaming info |

## Files

- `src/index.ts` — entry: Telegram webhook (commands, **button taps**, **normal-message AI chat**, with update dedupe), GitHub webhook, `/setup`, cron routing
- `src/commands.ts` — all 53 Telegram commands
- `src/format.ts` — TMDB detail formatters (movie/show/person/episode/providers), unit-tested
- `src/ai.ts` — AI provider layer (Workers AI + OpenAI-compatible), pure helpers (unit-tested)
- `src/jobs/aiChat.ts` — per-chat memory, public-mode moderation + rate limits
- `src/moderation.ts` — pure moderation brain (unit-tested)
- `src/jobs/` — `health.ts`, `comments.ts`, `releases.ts`, `feedback.ts`, `digest.ts` (digest + cleanup + scheduled posts)
- `src/tmdb.ts`, `src/telegram.ts`, `src/supabase.ts`, `src/util.ts` — clients; v2 adds timeouts, retries (incl. Telegram 429s), long-message splitting and button support
- `sql/001_*.sql` — v1 tables (notifications, strikes, bans) · `sql/002_advanced.sql` — v2 tables (mutes, review queue, scheduling, health history, dedupe) · `sql/003_ai_chat.sql` — v2.1 chat memory
- `src/components/moderation/ModerationPanel.tsx` — optional moderator dashboard **for the site repo** (it needs the site's React/Supabase deps, so it is excluded from this Worker's typecheck; copy it into the site when you use it)
- `supabase/001_cineverse_bot.sql` — the separate server-side moderation RPC schema for community chat (unchanged from v1)
- `test/` — `node --test` unit tests (moderation, spam windows, utilities, AI chat with a fake model, detail formatters). Run `npm test` (needs Node ≥ 22).
- `dist/worker.js` — ready bundle; regenerate with `npm run bundle`
- `.github/workflows/ci.yml` — typecheck + tests + bundle on every push/PR

## Development

```bash
npm ci
npm run typecheck   # worker code only (ModerationPanel.tsx excluded, see above)
npm test            # 32 unit tests, no network needed (AI tests use a fake model)
npm run bundle      # -> dist/worker.js
npm run dev         # wrangler dev (needs .dev.vars, see .dev.vars.example)
```

Imports use explicit `.ts` extensions so the same files run under Node's test
runner and inside the Worker.

## Honest limits

- AI chat quality depends on the model you pick (`AI_MODEL`). The default
  Workers AI Llama 3.1 8B is fast/small — expect short-chat quality, not
  frontier-model quality. Switch `AI_MODEL` (Workers AI or an API provider)
  for better answers. Model output is not fact-checked.
- Conversations are stored (Supabase table or `bot_state`) so the bot can
  remember context. `/reset` clears a chat; the daily cleanup prunes stale
  fallbacks. Don't put secrets or private material into chats.
- Public AI chat (`AI_PUBLIC=true`) is private-chat-only by design: plain
  messages and group messages are never auto-answered, so the bot can't be
  spammed into spending your quota from groups. It is rate-limited and
  moderated, but an LLM endpoint is still an endpoint — watch your usage.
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
- v2.2 was tested with unit tests (fake model, fake DB, TMDB fixtures),
  typecheck, a bundled-worker smoke test and simulated data paths — not yet
  against your live Cloudflare/Supabase/Telegram accounts. Run the upgrade
  steps and tell me what you see (especially AI chat: if the `[ai]` binding
  is rejected by your deploy, delete the `[ai]` section and use `AI_API_KEY`
  instead). TMDB `/providers` depends on TMDB having IN-region data for a
  title; titles with no provider data say so plainly.

## Rollback

v2.x is backward compatible: sql/002/003 only add tables/columns (dropping
the `media_reviews` mute policy is documented in sql/002). Redeploying v1 code
against a v2 database is safe; v1 simply ignores the new tables. To disable
AI only, set `AI_PROVIDER=off`.
