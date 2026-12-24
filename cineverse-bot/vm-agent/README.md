# Cineverse VM Agent — ChatGPT-style Telegram bot with VM tools

Your main bot runs on Cloudflare Workers — fast and handy for the website, but
**stateless: it has no access to any VM, files, or shell.** A Telegram bot can
only do what a program somewhere allows it to do. This folder is that program
for your VM: a small Python agent (standard library only, no pip installs)
that lives on the VM, chats with you like an AI, and can perform **guarded**
actions on the machine.

```
Telegram (you chat normally)
   │
   ▼
VM agent (this folder, on your Ubuntu VM) ──► LLM API (Groq/OpenRouter/OpenAI…)
   │  tools: sysinfo, files in AGENT_ROOT, service status,
   │         run command / write file / restart / git pull  (confirm-gated)
   ▼
Your VM project folder + allowlisted systemd services
```

The Worker bot and this agent are **separate bots** (different BotFather bots):
one program gets Telegram updates per bot, so they can't share a token while
the Worker uses its webhook. The Worker bot keeps doing site/admin jobs; this
agent is your private AI operator for the VM.

## Can it have "all access"? Honest answer

Technically, yes — a program on the VM could run *any* shell command an LLM
asks for. **We deliberately did not build that.** An unrestricted
LLM→shell pipe means: one hallucinated `rm`, one prompt-injection, or one
compromised Telegram account = a dead or owned server. Instead this agent has:

- **You only, private chat only.** Chat ids in `AGENT_ADMIN_CHAT_IDS`; group
  messages ignored, strangers get told their id (so you can add yourself once).
- **One folder.** File tools only work inside `AGENT_ROOT` — set it to your
  project folder, never `/`.
- **Secrets are off-limits.** `.env`, `*.key`, `*.pem`, `id_rsa*`, `.git/`
  files are never read or written by tools. Don't paste secrets into chat.
- **Confirm-before-change.** Running a command, writing a file, restarting a
  service, or `git pull` never executes immediately. The agent prepares it and
  sends you a one-time code; only your `/confirm CODE` (within 2 minutes,
  same chat) executes it. Even then, a deny-list refuses destructive commands
  (`rm -rf`, `sudo`, `shutdown`, `curl|sh`, `mkfs`/`dd`, firewall changes,
  raw-device writes, `chmod 777`…). A deny-list can be bypassed by a
  determined attacker — your real protections are *admin-only + confirmation +
  audit log + no sudo*. Run it as a normal user, keep VM snapshots/backups.
- **Limits everywhere:** output truncation, command timeout (default 30s),
  max 6 tool steps per message, 20-turn memory (`/reset` clears it).
- **Audit log:** every tool call is appended to `agent-audit.log` next to
  `agent.py`. Read it after anything happens.

If you eventually want broader access (more services, more folders), add them
explicitly in `.env` (`AGENT_ROOT`, `AGENT_SERVICES`) — keep the confirm step.

## Setup (on the VM, ~10 minutes)

### 1. Create the agent bot
In Telegram, @BotFather → `/newbot` → name it e.g. “Cineverse VM Agent” →
copy the **new** token. (Don't reuse the Worker bot's token.)

### 2. Get an LLM API key (any OpenAI-compatible API)
Examples in `.env.example`. Quick free-ish picks:
- **Groq** — `LLM_BASE_URL=https://api.groq.com/openai/v1`, `LLM_MODEL=llama-3.3-70b-versatile`
- **OpenRouter** — `LLM_BASE_URL=https://openrouter.ai/api/v1`, a `:free` model
- **OpenAI** — default base URL, `LLM_MODEL=gpt-4o-mini`

### 3. Configure
```bash
cd cineverse-bot/vm-agent
cp .env.example .env
nano .env        # TELEGRAM_BOT_TOKEN, AGENT_ADMIN_CHAT_IDS (fill after step 4),
                 # AGENT_ROOT=/path/to/your/project, LLM_API_KEY, LLM_MODEL…
chmod 600 .env
```

### 4. Test in foreground
```bash
python3 agent.py
```
Message your new bot in Telegram. It replies with your chat id — put that in
`AGENT_ADMIN_CHAT_IDS`, restart the agent, then try:
- `hello, who are you and what can you do?` (normal AI chat)
- `/status` (system info, no AI involved)
- `check disk usage and list the project files` (read-only tools)
- `run git status` → you'll get a `/confirm CODE` → send it → it runs

### 5. Run it as a service (optional but recommended)
```bash
sudo cp cineverse-agent.service /etc/systemd/system/
sudo nano /etc/systemd/system/cineverse-agent.service  # fix User= and paths
sudo systemctl daemon-reload
sudo systemctl enable --now cineverse-agent
journalctl -u cineverse-agent -f   # logs
```
The sample unit runs as user `ubuntu` with basic hardening — adjust
`ReadWritePaths` if your `AGENT_ROOT` is elsewhere.

## Tools the AI can use

| Tool | Needs confirm? | Notes |
|---|---|---|
| `sysinfo` | No | OS, CPU, RAM, disk, uptime |
| `list_dir`, `read_file`, `tail_file` | No | Inside `AGENT_ROOT`; secrets blocked; ~20KB caps |
| `service_status` | No | Only services listed in `AGENT_SERVICES` |
| `run_command` | **Yes — `/confirm CODE`** | Any shell command in `AGENT_ROOT`, deny-list enforced, timeout |
| `write_file` | **Yes** | Inside `AGENT_ROOT` only, secrets blocked |
| `restart_service` | **Yes** | Allowlist (`AGENT_SERVICES`) only |
| `git_pull` | **Yes** | `git pull --ff-only` in `AGENT_ROOT` |

Telegram commands on the agent bot itself: `/help`, `/status`, `/confirm CODE`,
`/cancel`, `/reset`. Everything else is normal AI chat (with memory).

## Files

- `agent.py` — the whole agent (Telegram long-poll ↔ LLM tool loop ↔ guarded tools). Python 3.9+ stdlib only.
- `.env.example` — config template with provider examples.
- `cineverse-agent.service` — example systemd unit with hardening.
- `test_agent_safety.py` — path/secret/command/confirmation tests. Run: `python3 -m unittest discover -v` (15 tests, no network).
- `agent-audit.log` — created at runtime (git-ignored). Check it!

## Limits

- Memory is in-process (lost on restart) and capped at 20 turns; chats are not
  stored in a database. Fine for one operator; not multi-user.
- The LLM sees file contents you ask it to read — anything in `AGENT_ROOT`
  (except blocked secrets) can end up at your LLM provider. Pick a provider
  you're comfortable with, and don't point `AGENT_ROOT` at a folder full of
  private data.
- One bot token = one poller. Don't run two copies of this agent (or a manual
  `agent.py` *and* the systemd service) with the same token.
- Tested with unit tests and simulated tool flows — not against your live VM,
  Telegram, or LLM account. First run: foreground (`python3 agent.py`) and try
  read-only chat before giving it `AGENT_SERVICES` or confirm powers.
