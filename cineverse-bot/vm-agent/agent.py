#!/usr/bin/env python3
"""
Cineverse VM Agent — a Telegram bot that lives ON your VM and chats like AI,
with real (guarded) tool use: system info, files inside one project folder,
service status/restarts, and shell commands.

Why a separate program? The Cineverse Worker bot runs on Cloudflare and has
no access to this machine — a Telegram bot can only do what a program running
somewhere allows it to do. THIS agent is that program for the VM.

Safety model (read this before running):
  * Only chat ids in AGENT_ADMIN_CHAT_IDS, and only in PRIVATE chats.
  * File tools can only touch AGENT_ROOT (default: this folder).
  * Secret-looking files (.env, *.key, *.pem, id_rsa*, .git internals) are
    never read or written by tools.
  * Anything that changes the machine (run command, write file, restart a
    service, git pull) needs a one-time /confirm CODE from you in Telegram
    (expires in 2 minutes). The AI cannot execute them on its own.
  * A deny-list blocks obviously destructive commands even after confirm
    (rm -, sudo, shutdown, curl|sh, mkfs, dd, ...). A deny-list is NOT
    proof against a determined attacker — the real protections are
    admin-only access, confirmation, timeouts, and audit logging.
  * Every tool call is appended (truncated) to agent-audit.log next to
    this script. Check it regularly.
  * No sudo. Run as a normal user whose rights you are happy to lend to
    an AI with confirmation. Keep VM snapshots/backups.

No third-party dependencies: Python 3.9+ standard library only.
Config comes from environment variables or a .env file next to this script
(see .env.example). Never commit a real .env.
"""

import json
import os
import re
import secrets
import shutil
import string
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
AUDIT_LOG = SCRIPT_DIR / "agent-audit.log"

# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


load_dotenv(SCRIPT_DIR / ".env")


def cfg(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


TELEGRAM_TOKEN = cfg("TELEGRAM_BOT_TOKEN")
ADMIN_CHAT_IDS = {s.strip() for s in cfg("AGENT_ADMIN_CHAT_IDS").split(",") if s.strip()}
ROOT = Path(cfg("AGENT_ROOT") or str(SCRIPT_DIR)).expanduser().resolve()
LLM_BASE_URL = cfg("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
LLM_API_KEY = cfg("LLM_API_KEY")
LLM_MODEL = cfg("LLM_MODEL", "gpt-4o-mini")
SERVICES = [s.strip() for s in cfg("AGENT_SERVICES").split(",") if s.strip()]  # restart/status allowlist
CMD_TIMEOUT = max(5, min(120, int(cfg("CMD_TIMEOUT", "30") or "30")))
MAX_STEPS = max(1, min(12, int(cfg("MAX_STEPS", "6") or "6")))
MAX_HISTORY = 20

# --------------------------------------------------------------------------
# Safety helpers (pure — unit tested in test_agent_safety.py)
# --------------------------------------------------------------------------

SECRET_SUFFIXES = {".key", ".pem", ".p12", ".pfx", ".kdbx"}
SECRET_BASENAMES = {"id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"}


def is_secret_path(rel: str) -> bool:
    p = Path(rel)
    parts = {part.lower() for part in p.parts}
    name = p.name.lower()
    if ".git" in parts:
        return True
    if name.startswith(".env") or name in SECRET_BASENAMES:
        return True
    if name.endswith(tuple(SECRET_SUFFIXES)):
        return True
    return False


def resolve_within(rel: str, root: Path = None) -> Path:
    """Resolve `rel` inside `root` (default ROOT). Raises ValueError outside."""
    root = (root or ROOT).resolve()
    rel = (rel or ".").strip()
    candidate = Path(rel)
    full = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if full != root and root not in full.parents:
        raise ValueError(f"path escapes the allowed folder: {rel!r}")
    return full


DENIED_CMD_PATTERNS = [
    r"\brm\s+-[a-z]*r[a-z]*f|\brm\s+-[a-z]*f[a-z]*r",   # rm -rf / -fr (any target)
    r"\bmkfs\b", r"\bdd\s+if=", r"\bshutdown\b", r"\breboot\b",
    r"\bhalt\b", r"\bpoweroff\b", r"\binit\s+0\b",
    r"\b(chmod|chown)\b[^|;&]*\b777\b", r"\bchmod\s+-R\s+777\b",
    r"\bsudo\b", r"\bsu\s+-", r"\buseradd\b", r"\busermod\b", r"\bpasswd\b",
    r"\biptables\b", r"\bnft\s+", r"\bmount\b.*\b/sys\b",
    r"curl\b[^|]*\|\s*(sudo\s+)?(sh|bash)\b",
    r"wget\b[^|]*\|\s*(sudo\s+)?(sh|bash)\b",
    r":\(\s*\)\s*\{",                                    # fork bomb
    r">\s*/dev/(sd|nvme|mmcblk|disk)",                  # writing to raw devices
    r"\b/systemctl\s+(disable|mask)\b",
]


def command_denied(cmd: str) -> bool:
    return any(re.search(p, cmd) for p in DENIED_CMD_PATTERNS)


def truncate(text: str, limit: int = 8000) -> str:
    text = str(text)
    return text if len(text) <= limit else text[:limit] + f"\n…(truncated, {len(text)} chars total)"


def parse_llm_message(data: dict) -> dict:
    """Extract {content, tool_calls} from an OpenAI-style response JSON."""
    try:
        msg = data["choices"][0]["message"]
    except Exception:
        return {"content": "", "tool_calls": []}
    return {"content": msg.get("content") or "", "tool_calls": msg.get("tool_calls") or []}


def audit(entry: str) -> None:
    try:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
        with AUDIT_LOG.open("a", encoding="utf-8") as f:
            f.write(f"{stamp} {entry}\n")
    except OSError:
        pass

# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------

TOOLS = [
    {"type": "function", "function": {
        "name": "sysinfo",
        "description": "OS, CPU count, memory, disk usage of AGENT_ROOT, uptime. Read-only.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "list_dir",
        "description": "List entries in a folder inside the allowed project root. Read-only.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Relative folder, default '.'"}},
            "required": []}}},
    {"type": "function", "function": {
        "name": "read_file",
        "description": "Read a text file inside the allowed root (max ~20KB). Secret files (.env, keys) are blocked. Read-only.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "tail_file",
        "description": "Read the last N lines of a file inside the allowed root. Read-only.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "lines": {"type": "integer"}},
            "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "service_status",
        "description": "systemctl is-active for an allowlisted service (AGENT_SERVICES). Read-only.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"}}, "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "run_command",
        "description": "Run a shell command in the allowed root. ALWAYS requires admin confirmation via a /confirm code first; you cannot execute it directly. Destructive commands are refused outright.",
        "parameters": {"type": "object", "properties": {
            "cmd": {"type": "string"}}, "required": ["cmd"]}}},
    {"type": "function", "function": {
        "name": "write_file",
        "description": "Write a text file inside the allowed root (creates parent folders). ALWAYS requires admin /confirm code first.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "restart_service",
        "description": "Restart an allowlisted systemd service. ALWAYS requires admin /confirm code first.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"}}, "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "git_pull",
        "description": "Run `git pull --ff-only` in the allowed root. ALWAYS requires admin /confirm code first.",
        "parameters": {"type": "object", "properties": {}}}},
]

CONFIRM_TOOLS = {"run_command", "write_file", "restart_service", "git_pull"}


def _read_lines(path: Path, limit_bytes: int = 20000) -> str:
    data = path.read_bytes()[:limit_bytes]
    return data.decode("utf-8", errors="replace")


def tool_sysinfo(root: Path = None) -> str:
    root = root or ROOT
    mem = "unknown"
    try:
        info = Path("/proc/meminfo").read_text(encoding="utf-8", errors="ignore")
        m = dict(re.findall(r"^(\w+):\s+(\d+)", info, flags=re.M))
        if "MemTotal" in m:
            mem = f"RAM total {int(m['MemTotal']) // 1024} MB, available {int(m.get('MemAvailable', 0)) // 1024} MB"
    except OSError:
        pass
    up = "unknown"
    try:
        secs = int(float(Path("/proc/uptime").read_text().split()[0]))
        up = f"{secs // 86400}d {secs % 86400 // 3600}h {secs % 3600 // 60}m"
    except Exception:
        pass
    disk = shutil.disk_usage(root)
    return (
        f"OS: {sys.platform} | Python {sys.version.split()[0]}\n"
        f"CPU cores: {os.cpu_count()}\nMemory: {mem}\n"
        f"Disk at {root}: {disk.used // 2**30}G used / {disk.total // 2**30}G total "
        f"({disk.used * 100 // max(disk.total, 1)}%)\nUptime: {up}\nHostname: {os.uname().nodename if hasattr(os, 'uname') else 'n/a'}"
    )


def tool_list_dir(rel: str = ".", root: Path = None) -> str:
    full = resolve_within(rel, root)
    if not full.is_dir():
        return f"Not a folder: {rel}"
    lines = []
    for entry in sorted(full.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
        kind = "dir " if entry.is_dir() else f"{entry.stat().st_size:>9}"
        lines.append(f"{kind}  {entry.name}")
    return truncate("\n".join(lines), 6000) or "(empty)"


def tool_read_file(rel: str, root: Path = None) -> str:
    if is_secret_path(rel):
        return "Refused: secret-looking files (.env, keys, .git internals) are never read by the agent."
    full = resolve_within(rel, root)
    if not full.is_file():
        return f"Not a file: {rel}"
    return truncate(_read_lines(full), 20000)


def tool_tail_file(rel: str, lines: int = 100, root: Path = None) -> str:
    if is_secret_path(rel):
        return "Refused: secret-looking files are never read by the agent."
    full = resolve_within(rel, root)
    if not full.is_file():
        return f"Not a file: {rel}"
    text_lines = full.read_text(encoding="utf-8", errors="replace").splitlines()
    n = max(1, min(int(lines or 100), 500))
    return truncate("\n".join(text_lines[-n:]), 20000)


def tool_service_status(name: str) -> str:
    if name not in SERVICES:
        return f"Refused: {name!r} is not in the AGENT_SERVICES allowlist ({', '.join(SERVICES) or 'empty'})."
    r = subprocess.run(["systemctl", "is-active", name], capture_output=True, text=True, timeout=10)
    return f"{name}: {(r.stdout or r.stderr).strip()}"


def build_action(tool: str, args: dict):
    """Validate an action tool call into a performable action dict, or raise ValueError."""
    if tool == "run_command":
        cmd = str(args.get("cmd") or "").strip()
        if not cmd:
            raise ValueError("empty command")
        if command_denied(cmd):
            raise ValueError(
                "Refused: this command matches the destructive-command deny-list "
                "(rm -rf, sudo, shutdown, curl|sh, mkfs/dd, firewall changes, raw devices…). "
                "Do it manually in a terminal if you really mean it.")
        return {"kind": "command", "cmd": cmd}
    if tool == "write_file":
        rel = str(args.get("path") or "")
        if is_secret_path(rel):
            raise ValueError("Refused: writing secret-looking files is blocked.")
        resolve_within(rel)  # raises if outside root
        return {"kind": "write_file", "path": rel, "content": str(args.get("content") or "")}
    if tool == "restart_service":
        name = str(args.get("name") or "")
        if name not in SERVICES:
            raise ValueError(f"Refused: {name!r} is not in AGENT_SERVICES allowlist.")
        return {"kind": "restart_service", "name": name}
    if tool == "git_pull":
        return {"kind": "git_pull"}
    raise ValueError(f"unknown action tool: {tool}")


def describe_action(action: dict) -> str:
    if action["kind"] == "command":
        return f"run command:\n{action['cmd']}"
    if action["kind"] == "write_file":
        return f"write file {action['path']} ({len(action['content'])} chars)"
    if action["kind"] == "restart_service":
        return f"restart service {action['name']}"
    if action["kind"] == "git_pull":
        return "git pull --ff-only in the project root"
    return str(action["kind"])


def perform_action(action: dict) -> str:
    """Actually execute a confirmed action. Returns output text."""
    kind = action["kind"]
    try:
        if kind == "command":
            r = subprocess.run(action["cmd"], shell=True, cwd=str(ROOT),
                               capture_output=True, text=True, timeout=CMD_TIMEOUT)
            out = (r.stdout or "") + (r.stderr or "")
            return truncate(f"exit code {r.returncode}\n{out}", 8000) or "(no output)"
        if kind == "write_file":
            full = resolve_within(action["path"])
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(action["content"], encoding="utf-8")
            return f"Wrote {action['path']} ({len(action['content'])} chars)."
        if kind == "restart_service":
            r = subprocess.run(["systemctl", "restart", action["name"]],
                               capture_output=True, text=True, timeout=30)
            return truncate(f"exit code {r.returncode}\n{r.stdout}{r.stderr}".strip(), 2000) or f"restarted {action['name']}"
        if kind == "git_pull":
            r = subprocess.run(["git", "-C", str(ROOT), "pull", "--ff-only"],
                               capture_output=True, text=True, timeout=60)
            return truncate(f"exit code {r.returncode}\n{r.stdout}{r.stderr}", 8000)
    except subprocess.TimeoutExpired:
        return f"Timed out after {CMD_TIMEOUT if kind == 'command' else 60}s."
    except Exception as e:  # noqa: BLE001 - report to user, keep agent alive
        return f"Error: {type(e).__name__}: {e}"
    return "Unknown action."


def execute_tool(name: str, args: dict, chat_id: str, pending: dict) -> str:
    """Run one tool call from the model. Action tools create a pending
    confirmation instead of executing (unless already confirmed upstream)."""
    audit(f"tool chat={chat_id} {name} args={truncate(json.dumps(args, ensure_ascii=False), 300)}")
    try:
        if name == "sysinfo":
            return truncate(tool_sysinfo(), 2000)
        if name == "list_dir":
            return tool_list_dir(args.get("path") or ".")
        if name == "read_file":
            return tool_read_file(str(args.get("path") or ""))
        if name == "tail_file":
            return tool_tail_file(str(args.get("path") or ""), int(args.get("lines") or 100))
        if name == "service_status":
            return tool_service_status(str(args.get("name") or ""))
        if name in CONFIRM_TOOLS:
            action = build_action(name, args)
            code = "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(6))
            pending[code] = {"action": action, "chat_id": str(chat_id), "expires": time.time() + 120}
            return (
                "CONFIRM_REQUIRED: nothing was executed yet. "
                f"Tell the user: this will {describe_action(action)}. "
                f"To execute, send /confirm {code} within 2 minutes (or /cancel to abort)."
            )
        return f"Unknown tool: {name}"
    except ValueError as e:
        return str(e)
    except Exception as e:  # noqa: BLE001
        return f"Tool error: {type(e).__name__}: {e}"

# --------------------------------------------------------------------------
# LLM + Telegram plumbing
# --------------------------------------------------------------------------

SYSTEM_PROMPT = """You are Cineverse VM Agent, an AI assistant inside Telegram with guarded tools on this server.
Chat normally and helpfully about anything. You also help operate the project in your allowed root folder.

Rules:
- Prefer read-only tools (sysinfo, list_dir, read_file, tail_file, service_status). Use them freely.
- For run_command, write_file, restart_service, git_pull: call the tool; the system will NOT execute it immediately — it returns CONFIRM_REQUIRED with a code. Relay that to the user exactly: what will happen and the /confirm CODE. Never claim an action ran until a tool result says it did.
- Secret files (.env, keys) are blocked by tools. Never ask the user to paste secrets into chat.
- If a tool refuses (deny-list, outside root, not allowlisted), explain the refusal briefly and suggest the safe alternative.
- Be concise in Telegram. Summarise long outputs instead of dumping everything.
"""


def llm_chat(messages: list) -> dict:
    body = json.dumps({
        "model": LLM_MODEL,
        "messages": messages,
        "tools": TOOLS,
        "temperature": 0.4,
    }).encode()
    req = urllib.request.Request(
        f"{LLM_BASE_URL}/chat/completions", data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {LLM_API_KEY}"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        return json.loads(resp.read().decode())


def tg(method: str, payload: dict):
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}", data=body, method="POST",
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=40) as resp:
        return json.loads(resp.read().decode())


def tg_send(chat_id: str, text: str) -> None:
    for i in range(0, max(len(text), 1), 3900):
        chunk = text[i:i + 3900]
        try:
            tg("sendMessage", {"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True})
        except Exception as e:  # noqa: BLE001
            print(f"send failed: {e}", flush=True)


class Agent:
    def __init__(self):
        self.histories = {}   # chat_id -> [ {role, content} ]
        self.pending = {}     # code -> {action, chat_id, expires}

    def history(self, chat_id: str) -> list:
        return self.histories.setdefault(chat_id, [])

    def remember(self, chat_id: str, role: str, content: str) -> None:
        h = self.history(chat_id)
        h.append({"role": role, "content": truncate(content, 4000)})
        del h[:-MAX_HISTORY]

    def handle_confirm(self, chat_id: str, code: str) -> str:
        entry = self.pending.pop(code.strip().upper(), None)
        if not entry:
            return "No such pending action (already used, wrong code, or expired). Ask me to prepare it again."
        if entry["chat_id"] != str(chat_id):
            return "That code belongs to a different chat."
        if time.time() > entry["expires"]:
            return "That confirmation expired (2 minutes). Ask me to prepare the action again."
        audit(f"CONFIRMED chat={chat_id} action={describe_action(entry['action'])}")
        result = perform_action(entry["action"])
        self.remember(chat_id, "user", f"[system: admin confirmed and executed: {describe_action(entry['action'])}]")
        self.remember(chat_id, "assistant", truncate(result, 2000))
        return f"Done — {describe_action(entry['action'])}:\n{result}"

    def chat_turn(self, chat_id: str, text: str) -> str:
        messages = [{"role": "system", "content": SYSTEM_PROMPT + f"\nAllowed root: {ROOT}\nAllowlisted services: {', '.join(SERVICES) or '(none)'}"
                     }]
        messages += self.history(chat_id)
        messages.append({"role": "user", "content": text})
        final = ""
        for _step in range(MAX_STEPS):
            parsed = parse_llm_message(llm_chat(messages))
            tool_calls = parsed["tool_calls"]
            if not tool_calls:
                final = (parsed["content"] or "").strip()
                break
            messages.append({"role": "assistant", "content": parsed["content"] or "", "tool_calls": tool_calls})
            for call in tool_calls:
                fn = call.get("function") or {}
                tname = fn.get("name") or ""
                try:
                    targs = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    targs = {}
                result = execute_tool(tname, targs, chat_id, self.pending)
                messages.append({"role": "tool", "tool_call_id": call.get("id") or "",
                                 "content": truncate(result, 8000)})
        if not final:
            final = f"I stopped after {MAX_STEPS} tool steps. Tell me how you'd like to continue."
        self.remember(chat_id, "user", text)
        self.remember(chat_id, "assistant", final)
        return final

    def handle_message(self, msg: dict) -> None:
        chat = msg.get("chat") or {}
        chat_id = str(chat.get("id") or "")
        text = str(msg.get("text") or "")
        if not chat_id or not text:
            return
        if chat_id not in ADMIN_CHAT_IDS:
            if chat.get("type") == "private":
                self.remember_quiet(chat_id)
                tg_send(chat_id, f"Not authorised.\nYour chat id is {chat_id}.\nPut it in AGENT_ADMIN_CHAT_IDS (on the VM, in .env) to use this agent.")
            return
        if chat.get("type") != "private":
            tg_send(chat_id, "For safety this agent only works in private chat with me. Send me a DM.")
            return
        audit(f"msg chat={chat_id} len={len(text)} head={truncate(text, 120)!r}")
        try:
            low = text.strip().lower()
            if low.startswith("/confirm"):
                tg_send(chat_id, self.handle_confirm(chat_id, text.split(None, 1)[1] if len(text.split(None, 1)) > 1 else ""))
            elif low.startswith("/cancel"):
                self.pending = {k: v for k, v in self.pending.items() if v["chat_id"] != chat_id}
                tg_send(chat_id, "Pending actions for this chat cancelled.")
            elif low.startswith("/reset"):
                self.histories.pop(chat_id, None)
                tg_send(chat_id, "Memory cleared. Fresh conversation.")
            elif low in ("/start", "/help"):
                tg_send(chat_id, HELP_TEXT)
            elif low.startswith("/status"):
                tg_send(chat_id, truncate(tool_sysinfo(), 3000))
            elif text.strip().startswith("/"):
                tg_send(chat_id, "Unknown command. /help lists what I understand — or just chat normally.")
            else:
                tg_send(chat_id, self.chat_turn(chat_id, text) or "(empty reply — try again)")
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode(errors="ignore")[:300]
            except Exception:
                pass
            tg_send(chat_id, f"LLM API error (HTTP {e.code}). Check LLM_API_KEY / LLM_BASE_URL / LLM_MODEL on the VM. {detail}")
        except Exception as e:  # noqa: BLE001 - keep the agent alive
            print(f"handle_message error: {type(e).__name__}: {e}", flush=True)
            tg_send(chat_id, f"Something went wrong on my side: {type(e).__name__}: {e}")

    @staticmethod
    def remember_quiet(chat_id: str) -> None:
        pass  # no history for strangers


HELP_TEXT = (
    "I’m the Cineverse VM Agent. Chat with me normally — I’m an AI with guarded tools on this server.\n\n"
    "Commands:\n"
    "/help — this text\n/status — quick system info (no AI)\n"
    "/confirm CODE — execute a prepared action (command/file/service/git)\n"
    "/cancel — drop pending actions • /reset — forget our conversation\n\n"
    "I can inspect this project (files, logs, system info) freely. Anything that CHANGES the machine "
    "needs a /confirm CODE from you first. Secret files (.env, keys) are always off-limits to me."
)


def main() -> int:
    problems = []
    if not TELEGRAM_TOKEN:
        problems.append("TELEGRAM_BOT_TOKEN is empty")
    if not ADMIN_CHAT_IDS:
        problems.append("AGENT_ADMIN_CHAT_IDS is empty")
    if not LLM_API_KEY:
        problems.append("LLM_API_KEY is empty (needed for AI chat — examples in .env.example)")
    if not ROOT.exists():
        problems.append(f"AGENT_ROOT does not exist: {ROOT}")
    if problems:
        print("Cannot start, fix .env first:", flush=True)
        for p in problems:
            print(f"  - {p}", flush=True)
        return 2

    agent = Agent()
    print(f"Cineverse VM Agent up. Root={ROOT} model={LLM_MODEL} services={SERVICES or '(none)'}", flush=True)
    offset = 0
    while True:
        try:
            url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/getUpdates?" + urllib.parse.urlencode(
                {"timeout": 25, "offset": offset, "allowed_updates": "message"})
            with urllib.request.urlopen(url, timeout=40) as resp:
                data = json.loads(resp.read().decode())
            for update in data.get("result") or []:
                offset = max(offset, int(update.get("update_id") or 0) + 1)
                msg = update.get("message")
                if msg:
                    agent.handle_message(msg)
        except KeyboardInterrupt:
            print("Stopped.", flush=True)
            return 0
        except Exception as e:  # noqa: BLE001 - long-poll: log and retry forever
            print(f"poll error: {type(e).__name__}: {e} (retrying in 5s)", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
