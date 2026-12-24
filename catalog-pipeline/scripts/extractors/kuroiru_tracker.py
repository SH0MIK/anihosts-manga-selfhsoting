#!/usr/bin/env python3
"""
KUROIRU MASTER DB CRAWLER v9.3 — Python Edition
Ultra-fast async manga database crawler with 5-proxy rotation
Usage: python kuroiru.py
"""

import argparse
import asyncio
import aiohttp
import aiosqlite
import json
import csv
import time
import os
import sys
import signal
from collections import OrderedDict
from dataclasses import dataclass, field, asdict
from typing import Optional, List, Dict, Any
from datetime import datetime
from urllib.parse import quote, urlparse

# ═══════════════════════════════════════════════════════════
#  RICH TERMINAL UI (install: pip install rich)
# ═══════════════════════════════════════════════════════════
try:
    from rich.console import Console
    from rich.table import Table
    from rich.progress import (
        Progress, SpinnerColumn, BarColumn,
        TextColumn, TimeRemainingColumn, TaskProgressColumn,
    )
    from rich.live import Live
    from rich.panel import Panel
    from rich.layout import Layout
    from rich.text import Text
    from rich import box as rich_box
except ImportError:
    print("Run: pip install rich")
    sys.exit(1)

console = Console()

# ═══════════════════════════════════════════════════════════
#  CONFIGURATION
# ═══════════════════════════════════════════════════════════
CONFIG = {
    "db_file": "kuroiru_master.db",
    "output_dir": "exports",
    "proxies": [
        "https://mute-resonance-7947.anifixmaurya.workers.dev/?url=",
        "https://noisy-star-51d5.mauryadivyansh598.workers.dev/?url=",
        "https://manga.anshika-maurya5656.workers.dev/?url=",
        "https://manga.study-self7812.workers.dev/?url=",
        "https://weathered-smoke-c472.cyngcreator1234.workers.dev/?url=",
    ],
    "workers": 10,
    "max_retries": 4,
    "skip_complete": True,
    "auto_rotate": True,
    "kitsu_enabled": True,
    "chapters_enabled": True,
    "images_enabled": True,
    "max_img_chaps_per_manga": 3,  # Set to 0 to fetch image URLs for ALL chapters
    "auto_save_every": 250,
    "auto_export_every": 2000,
    "anilist_rpm": 88,
    "proxy_rps": 3.5,              # Per-proxy rate limit (5 proxies = ~17.5 RPS total)
    "proxy_rest_every": 0,         # Set >0 (e.g. 120) for periodic pool breather
    "proxy_rest_sec": 5.0,
    "mangadex_rps": 4.5,
    "kitsu_rpm": 55,
    "jikan_rpm": 55,
    "page_sleep_ms": 200,
    "request_timeout": 30,
    "proxy_key": "",               # Optional X-Proxy-Key if enabled on Cloudflare Workers
}

os.makedirs(CONFIG["output_dir"], exist_ok=True)

# ═══════════════════════════════════════════════════════════
#  LRU CACHE
# ═══════════════════════════════════════════════════════════
class LRUCache:
    def __init__(self, maxsize=10000):
        self.maxsize = maxsize
        self.data = OrderedDict()
        self.hits = 0
        self.misses = 0

    def get(self, key):
        if key not in self.data:
            self.misses += 1
            return None
        self.data.move_to_end(key)
        self.hits += 1
        return self.data[key]

    def set(self, key, value):
        if key in self.data:
            self.data.move_to_end(key)
        self.data[key] = value
        if len(self.data) > self.maxsize:
            self.data.popitem(last=False)

    def clear(self):
        self.data.clear()

    @property
    def size(self):
        return len(self.data)


api_cache = LRUCache(10000)

# ═══════════════════════════════════════════════════════════
#  ASYNC RATE LIMITER
# ═══════════════════════════════════════════════════════════
class RateLimiter:
    def __init__(self, rpm):
        self.interval = 60.0 / max(1, rpm)
        self.lock = asyncio.Lock()
        self.last_call = 0.0

    async def acquire(self):
        async with self.lock:
            now = time.monotonic()
            wait = self.last_call + self.interval - now
            if wait > 0:
                await asyncio.sleep(wait)
            self.last_call = time.monotonic()


# ═══════════════════════════════════════════════════════════
#  PROXY MANAGER
# ═══════════════════════════════════════════════════════════
@dataclass
class ProxyHealth:
    id: int
    base: str
    short_name: str
    cooldown_until: float = 0.0
    next_ok_at: float = 0.0
    blocked_hosts: set = field(default_factory=set)
    ok: int = 0
    err: int = 0
    total_req: int = 0
    avg_ms: float = 0.0
    last_ms: float = 0.0


class ProxyManager:
    def __init__(self, proxy_urls):
        self.proxies: List[ProxyHealth] = []
        self.cursor = 0
        self.cycle_reqs = 0
        self.rest_until = 0.0
        self.lock = asyncio.Lock()
        self.load(proxy_urls)

    def load(self, urls):
        self.proxies = []
        for i, url in enumerate(urls):
            url = url.strip()
            if not url or not url.startswith("http"):
                continue
            if "?url=" not in url and not url.endswith("="):
                url = url.rstrip("/") + "/?url="
            short = urlparse(url).hostname.split(".")[0][:14]
            self.proxies.append(ProxyHealth(id=i + 1, base=url, short_name=short))

    async def maybe_rest(self, stop_event, reason="Pool Rest"):
        every = CONFIG.get("proxy_rest_every", 0)
        if not every or every <= 0:
            return
        async with self.lock:
            self.cycle_reqs += 1
            if self.cycle_reqs % every != 0:
                return
            now = time.monotonic()
            if now < self.rest_until:
                return
            rest_sec = float(CONFIG.get("proxy_rest_sec", 5.0))
            self.rest_until = now + rest_sec
            for p in self.proxies:
                p.cooldown_until = max(p.cooldown_until, self.rest_until)
        console.print(f"[dim]💤 {reason} ({rest_sec:.0f}s breather)[/dim]")
        while time.monotonic() < self.rest_until and not (stop_event and stop_event.is_set()):
            await asyncio.sleep(0.4)

    async def pick(self, target_host, stop_event):
        eligible = [p for p in self.proxies if target_host not in p.blocked_hosts]
        if not eligible:
            return None

        min_interval = 1.0 / max(0.5, float(CONFIG.get("proxy_rps", 3.5)))
        for _ in range(32):
            if stop_event and stop_event.is_set():
                return None
            async with self.lock:
                now = time.monotonic()
                available = sorted(
                    [p for p in eligible if p.cooldown_until <= now and p.next_ok_at <= now],
                    key=lambda p: (p.avg_ms or 200),
                )
                if available:
                    self.cursor = (self.cursor + 1) % len(available)
                    chosen = available[self.cursor]
                    chosen.next_ok_at = now + min_interval
                    return chosen
                soonest = min(max(p.cooldown_until, p.next_ok_at) for p in eligible)
            await asyncio.sleep(min(max(0.05, soonest - time.monotonic()), 0.75))

        return eligible[0]

    def health_text(self):
        now = time.monotonic()
        parts = []
        for p in self.proxies:
            cool = "COOL" if p.cooldown_until > now else "OK"
            parts.append(
                f"P{p.id}({p.short_name}) {p.avg_ms:.0f}ms {cool} "
                f"✓{p.ok}✗{p.err}Σ{p.total_req}"
            )
        return " | ".join(parts)


proxy_mgr = ProxyManager(CONFIG["proxies"])

# ═══════════════════════════════════════════════════════════
#  HTTP CLIENT (proxy + cache + retry + rate-limit)
# ═══════════════════════════════════════════════════════════
direct_stats = {"req": 0, "ok": 0, "err": 0}

anilist_limiter = RateLimiter(CONFIG["anilist_rpm"])
mangadex_limiter = RateLimiter(CONFIG["mangadex_rps"] * 60)
kitsu_limiter = RateLimiter(CONFIG["kitsu_rpm"])
jikan_limiter = RateLimiter(CONFIG["jikan_rpm"])


async def fetch_via_proxy(session, target_url, method="GET", body=None,
                          retries=None, use_cache=True, stop_event=None,
                          extra_headers=None):
    if not proxy_mgr.proxies:
        return None

    retries = retries or CONFIG["max_retries"]
    cache_key = f"{method.upper()} {target_url}\n" + (
        json.dumps(body, sort_keys=True) if body else ""
    )

    if use_cache:
        cached = api_cache.get(cache_key)
        if cached is not None:
            return cached

    try:
        target_host = urlparse(target_url).hostname.lower()
    except Exception:
        return None

    for attempt in range(retries):
        if stop_event and stop_event.is_set():
            return None

        proxy = await proxy_mgr.pick(target_host, stop_event)
        if not proxy:
            return None

        proxy.total_req += 1
        t0 = time.monotonic()

        try:
            opts = {"timeout": aiohttp.ClientTimeout(total=CONFIG["request_timeout"])}
            req_headers = dict(extra_headers or {})
            if CONFIG.get("proxy_key"):
                req_headers["X-Proxy-Key"] = CONFIG["proxy_key"]
            if method == "POST" and body:
                opts["json"] = body
                req_headers.setdefault("Content-Type", "application/json")
                req_headers.setdefault("Accept", "application/json")
            if req_headers:
                opts["headers"] = req_headers

            async with session.request(
                method, f"{proxy.base}{quote(target_url, safe='')}", **opts
            ) as resp:
                proxy.last_ms = (time.monotonic() - t0) * 1000
                proxy.avg_ms = (
                    proxy.avg_ms * 0.7 + proxy.last_ms * 0.3
                    if proxy.avg_ms else proxy.last_ms
                )

                if resp.status == 429:
                    raw_retry = resp.headers.get("Retry-After", "")
                    try:
                        retry_after = max(1, int(raw_retry))
                    except (TypeError, ValueError):
                        retry_after = 3 + attempt * 2
                    proxy.cooldown_until = time.monotonic() + retry_after
                    proxy.err += 1
                    continue

                if resp.status == 403:
                    proxy.blocked_hosts.add(target_host)
                    continue

                if resp.status == 400:
                    proxy.err += 1
                    continue

                if resp.ok:
                    data = await resp.json()
                    proxy.ok += 1
                    if use_cache:
                        api_cache.set(cache_key, data)
                    return data

                proxy.err += 1

        except Exception:
            proxy.err += 1
            proxy.cooldown_until = time.monotonic() + 1.5

        await asyncio.sleep(0.12)

    return None


# ═══════════════════════════════════════════════════════════
#  ANILIST API
# ═══════════════════════════════════════════════════════════
MEDIA_FIELDS = """
    id idMal
    title { romaji english native }
    synonyms format countryOfOrigin status
    startDate { year }
    averageScore popularity volumes chapters
    genres tags { name isMediaSpoiler }
    coverImage { extraLarge large } bannerImage
    description(asHtml: false)
    staff(perPage: 3, sort: RELEVANCE) {
      edges { node { name { full } } }
    }
"""

PAGE_QUERY = f"""
query($page:Int,$perPage:Int,$genre:String,$country:CountryCode,$sort:[MediaSort]) {{
  Page(page:$page,perPage:$perPage) {{
    pageInfo {{ hasNextPage total }}
    media(type:MANGA,genre:$genre,countryOfOrigin:$country,sort:$sort,isAdult:false) {{
      {MEDIA_FIELDS}
    }}
  }}
}}
"""

BATCH_QUERY = f"""
query($ids:[Int]) {{
  Page(page:1,perPage:50) {{
    media(idMal_in:$ids,type:MANGA) {{
      {MEDIA_FIELDS}
    }}
  }}
}}
"""


async def post_anilist(session, query, variables, stop_event):
    url = "https://graphql.anilist.co"
    payload = {"query": query, "variables": variables}
    cache_key = f"ANILIST\n{json.dumps(payload, sort_keys=True)}"

    cached = api_cache.get(cache_key)
    if cached is not None:
        return cached

    def accept(data):
        if data and data.get("data"):
            api_cache.set(cache_key, data)
            return data
        return None

    # 1) Direct
    await anilist_limiter.acquire()
    direct_stats["req"] += 1
    try:
        async with session.post(
            url,
            json=payload,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            timeout=aiohttp.ClientTimeout(total=CONFIG["request_timeout"]),
        ) as resp:
            if resp.ok:
                direct_stats["ok"] += 1
                result = accept(await resp.json())
                if result:
                    return result
            else:
                direct_stats["err"] += 1
    except Exception:
        direct_stats["err"] += 1

    # 2) Proxy fallback
    result = accept(
        await fetch_via_proxy(session, url, method="POST", body=payload,
                             retries=3, use_cache=False, stop_event=stop_event)
    )
    if result:
        return result

    # 3) Cooldown + retry
    for wait_sec in [8, 18]:
        if stop_event.is_set():
            return None
        await asyncio.sleep(wait_sec)
        await anilist_limiter.acquire()
        direct_stats["req"] += 1
        try:
            async with session.post(
                url,
                json=payload,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                timeout=aiohttp.ClientTimeout(total=CONFIG["request_timeout"]),
            ) as resp:
                if resp.ok:
                    direct_stats["ok"] += 1
                    result = accept(await resp.json())
                    if result:
                        return result
                else:
                    direct_stats["err"] += 1
        except Exception:
            direct_stats["err"] += 1

    return None


# ═══════════════════════════════════════════════════════════
#  MANGADEX API
# ═══════════════════════════════════════════════════════════
async def mangadex_search(session, title, stop_event):
    await proxy_mgr.maybe_rest(stop_event)
    url = (
        f"https://api.mangadex.org/manga?title={quote(str(title), safe='')}"
        f"&limit=5&order[relevance]=desc&includes[]=cover_art"
    )
    return await fetch_via_proxy(session, url, retries=2, stop_event=stop_event)


async def mangadex_feed(session, md_id, offset=0, stop_event=None):
    await proxy_mgr.maybe_rest(stop_event)
    url = (
        f"https://api.mangadex.org/manga/{md_id}/feed"
        f"?translatedLanguage[]=en&order[volume]=asc&order[chapter]=asc"
        f"&limit=500&offset={offset}"
    )
    return await fetch_via_proxy(session, url, retries=2, stop_event=stop_event)


async def mangadex_images(session, md_chapter_id, stop_event=None):
    await proxy_mgr.maybe_rest(stop_event)
    url = f"https://api.mangadex.org/at-home/server/{md_chapter_id}"
    data = await fetch_via_proxy(session, url, retries=2, use_cache=False,
                                 stop_event=stop_event)
    if not data:
        return []
    base = data.get("baseUrl", "")
    ch = data.get("chapter", {})
    hash_ = ch.get("hash", "")
    files = ch.get("data", [])
    return [f"{base}/data/{hash_}/{f}" for f in files] if base and hash_ else []


# ═══════════════════════════════════════════════════════════
#  KITSU API
# ═══════════════════════════════════════════════════════════
async def fetch_kitsu_banner(session, title, stop_event=None):
    await kitsu_limiter.acquire()
    url = (
        f"https://kitsu.io/api/edge/manga?filter[text]={quote(str(title), safe='')}"
        f"&page[limit]=1"
    )
    cache_key = f"KITSU {url}"
    cached = api_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        async with session.get(
            url,
            headers={"Accept": "application/vnd.api+json"},
            timeout=aiohttp.ClientTimeout(total=CONFIG["request_timeout"]),
        ) as resp:
            if not resp.ok:
                return None
            data = await resp.json()
    except Exception:
        return None
    if not data or not data.get("data"):
        return None
    attrs = data["data"][0].get("attributes", {})
    ci = attrs.get("coverImage") or {}
    banner = ci.get("original") or ci.get("large") or None
    if banner:
        api_cache.set(cache_key, banner)
    return banner


# ═══════════════════════════════════════════════════════════
#  JIKAN API (MAL backup)
# ═══════════════════════════════════════════════════════════
async def fetch_jikan(session, mal_id, stop_event=None):
    await jikan_limiter.acquire()
    url = f"https://api.jikan.moe/v4/manga/{mal_id}"
    data = await fetch_via_proxy(session, url, retries=2, stop_event=stop_event)
    return data.get("data") if data else None


# ═══════════════════════════════════════════════════════════
#  SQLITE DATABASE
# ═══════════════════════════════════════════════════════════
DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS manga (
    id TEXT PRIMARY KEY,
    mal_id INTEGER,
    anilist_id INTEGER,
    mangadex_id TEXT,
    title TEXT,
    title_en TEXT,
    title_romaji TEXT,
    title_native TEXT,
    synonyms TEXT DEFAULT '[]',
    type TEXT DEFAULT 'Manga',
    genres TEXT DEFAULT '[]',
    tags TEXT DEFAULT '[]',
    author TEXT DEFAULT '',
    year TEXT DEFAULT '',
    status TEXT DEFAULT 'UNKNOWN',
    score REAL,
    total_volumes INTEGER DEFAULT 0,
    total_chapters INTEGER DEFAULT 0,
    poster TEXT DEFAULT '',
    banner TEXT DEFAULT '',
    banner_source TEXT DEFAULT '',
    description TEXT DEFAULT '',
    volume_breakdown TEXT DEFAULT '{}',
    kuroiru_url TEXT DEFAULT '',
    mangadex_url TEXT DEFAULT '',
    chapters_json TEXT DEFAULT '[]',
    updated_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS site_mappings (
    manga_id TEXT NOT NULL,
    source TEXT NOT NULL,
    external_id TEXT DEFAULT '',
    external_url TEXT DEFAULT '',
    extra_json TEXT DEFAULT '{}',
    updated_at TEXT DEFAULT '',
    PRIMARY KEY (manga_id, source)
);

CREATE TABLE IF NOT EXISTS crawl_state (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE INDEX IF NOT EXISTS idx_mal ON manga(mal_id);
CREATE INDEX IF NOT EXISTS idx_al ON manga(anilist_id);
CREATE INDEX IF NOT EXISTS idx_md ON manga(mangadex_id);
CREATE INDEX IF NOT EXISTS idx_map_src ON site_mappings(source);
"""


class Database:
    def __init__(self, db_path):
        self.db_path = db_path
        self.conn = None
        self.records: Dict[str, dict] = {}
        self.index: Dict[str, str] = {}
        self.dirty_ids = set()

    async def init(self):
        self.conn = await aiosqlite.connect(self.db_path)
        await self.conn.execute("PRAGMA journal_mode=WAL")
        await self.conn.execute("PRAGMA synchronous=NORMAL")
        await self.conn.executescript(DB_SCHEMA)
        await self.conn.commit()

        # Load existing records
        async with self.conn.execute("SELECT * FROM manga") as cursor:
            cols = [d[0] for d in cursor.description]
            async for row in cursor:
                rec = dict(zip(cols, row))
                rec["genres"] = json.loads(rec.get("genres") or "[]")
                rec["tags"] = json.loads(rec.get("tags") or "[]")
                rec["synonyms"] = json.loads(rec.get("synonyms") or "[]")
                rec["volume_breakdown"] = json.loads(rec.get("volume_breakdown") or "{}")
                rec["chapters"] = json.loads(rec.pop("chapters_json", None) or "[]")
                self.records[rec["id"]] = rec
                self._reindex_one(rec)

        console.print(f"[green]Loaded {len(self.records):,} records from SQLite[/green]")

    def _reindex_one(self, rec):
        if rec.get("anilist_id"):
            self.index[f"al:{rec['anilist_id']}"] = rec["id"]
        if rec.get("mal_id"):
            self.index[f"mal:{rec['mal_id']}"] = rec["id"]
        self.index[f"id:{rec['id']}"] = rec["id"]

    def find_id(self, rec):
        if rec.get("anilist_id") and f"al:{rec['anilist_id']}" in self.index:
            return self.index[f"al:{rec['anilist_id']}"]
        if rec.get("mal_id") and f"mal:{rec['mal_id']}" in self.index:
            return self.index[f"mal:{rec['mal_id']}"]
        return rec.get("id")

    def upsert(self, rec):
        rid = self.find_id(rec) or rec["id"]
        rec["id"] = rid

        if rid in self.records:
            old = self.records[rid]
            if not rec.get("chapters") and old.get("chapters"):
                rec["chapters"] = old["chapters"]
                rec["volume_breakdown"] = old.get("volume_breakdown", {})

        self.records[rid] = rec
        self._reindex_one(rec)
        self.dirty_ids.add(rid)

    async def save(self):
        if not self.dirty_ids:
            return
        rows = []
        for rid in self.dirty_ids:
            rec = self.records.get(rid)
            if not rec:
                continue
            rows.append((
                rec["id"],
                rec.get("mal_id"),
                rec.get("anilist_id"),
                rec.get("mangadex_id"),
                rec.get("title"),
                rec.get("title_en"),
                rec.get("title_romaji"),
                rec.get("title_native"),
                json.dumps(rec.get("synonyms", [])),
                rec.get("type"),
                json.dumps(rec.get("genres", [])),
                json.dumps(rec.get("tags", [])),
                rec.get("author"),
                rec.get("year"),
                rec.get("status"),
                rec.get("score"),
                rec.get("total_volumes", 0),
                rec.get("total_chapters", 0),
                rec.get("poster"),
                rec.get("banner"),
                rec.get("banner_source"),
                rec.get("description"),
                json.dumps(rec.get("volume_breakdown", {})),
                rec.get("kuroiru_url"),
                rec.get("mangadex_url"),
                json.dumps(rec.get("chapters", [])),
                rec.get("updated_at", ""),
            ))
        await self.conn.executemany(
            """INSERT OR REPLACE INTO manga (
                id, mal_id, anilist_id, mangadex_id, title, title_en,
                title_romaji, title_native, synonyms, type, genres, tags,
                author, year, status, score, total_volumes, total_chapters,
                poster, banner, banner_source, description, volume_breakdown,
                kuroiru_url, mangadex_url, chapters_json, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            rows,
        )
        await self.conn.commit()
        self.dirty_ids.clear()

    async def save_state(self, key, value):
        await self.conn.execute(
            "INSERT OR REPLACE INTO crawl_state VALUES (?,?)", (key, str(value))
        )
        await self.conn.commit()

    async def load_state(self, key):
        async with self.conn.execute(
            "SELECT value FROM crawl_state WHERE key=?", (key,)
        ) as cur:
            row = await cur.fetchone()
            return row[0] if row else None

    async def close(self):
        if self.conn:
            await self.conn.close()


# ═══════════════════════════════════════════════════════════
#  FORMATTERS
# ═══════════════════════════════════════════════════════════
def map_type(country, fmt):
    if fmt == "ONE_SHOT":
        return "One-Shot"
    if fmt == "NOVEL":
        return "Light Novel"
    if country == "KR":
        return "Manhwa"
    if country in ("CN", "TW"):
        return "Manhua"
    return "Manga"


def clean_desc(text):
    import re
    text = re.sub(r"<[^>]+>", " ", str(text or ""))
    return " ".join(text.split())[:650]


def format_anilist(m):
    title_en = m.get("title", {}).get("english") or ""
    title_ro = m.get("title", {}).get("romaji") or ""
    title_na = m.get("title", {}).get("native") or ""
    poster = (
        m.get("coverImage", {}).get("extraLarge")
        or m.get("coverImage", {}).get("large")
        or ""
    )
    banner_img = m.get("bannerImage") or ""
    has_banner = bool(banner_img)
    tags = [
        t["name"] for t in (m.get("tags") or []) if not t.get("isMediaSpoiler")
    ][:10]

    authors = []
    for e in (m.get("staff", {}).get("edges") or []):
        full = (e.get("node") or {}).get("name", {}).get("full")
        if full:
            authors.append(full)
        if len(authors) >= 2:
            break
    author = ", ".join(authors)

    return {
        "id": f"mal_{m['idMal']}" if m.get("idMal") else f"al_{m['id']}",
        "mal_id": m.get("idMal"),
        "anilist_id": m["id"],
        "mangadex_id": None,
        "kuroiru_url": (
            f"https://kuroiru.co/manga/{m['idMal']}" if m.get("idMal") else ""
        ),
        "mangadex_url": "",
        "title": title_en or title_ro or title_na or f"AniList #{m['id']}",
        "title_en": title_en,
        "title_romaji": title_ro,
        "title_native": title_na,
        "synonyms": (m.get("synonyms") or [])[:6],
        "type": map_type(m.get("countryOfOrigin"), m.get("format")),
        "genres": m.get("genres") or [],
        "tags": tags,
        "author": author,
        "year": str(m.get("startDate", {}).get("year") or ""),
        "status": m.get("status") or "UNKNOWN",
        "score": m.get("averageScore"),
        "total_volumes": m.get("volumes") or 0,
        "total_chapters": m.get("chapters") or 0,
        "poster": poster,
        "banner": banner_img or poster,
        "banner_source": (
            "AniList" if has_banner else ("PosterFallback" if poster else "")
        ),
        "description": clean_desc(m.get("description")),
        "volume_breakdown": {},
        "chapters": [],
        "updated_at": datetime.now().isoformat(),
    }


# ═══════════════════════════════════════════════════════════
#  ENRICHER
# ═══════════════════════════════════════════════════════════
async def enrich_record(session, rec, stop_event):
    # Kitsu banner
    if CONFIG["kitsu_enabled"] and rec["banner_source"] != "AniList":
        title_q = rec["title_romaji"] or rec["title_en"] or rec["title"]
        banner = await fetch_kitsu_banner(session, title_q, stop_event)
        if banner:
            rec["banner"] = banner
            rec["banner_source"] = "Kitsu"

    if not CONFIG["chapters_enabled"]:
        return

    # Skip MangaDex search/feed if chapters were already saved (backfill images directly)
    chapters = rec.get("chapters") or []
    if not chapters:
        # MangaDex search
        search_title = rec["title_romaji"] or rec["title_en"] or rec["title"]
        sj = await mangadex_search(session, search_title, stop_event)
        candidates = (sj or {}).get("data", [])
        if not candidates:
            return

        # Smart matching
        md = None
        for c in candidates:
            links = (c.get("attributes") or {}).get("links") or {}
            if rec.get("anilist_id") and str(links.get("al")) == str(rec["anilist_id"]):
                md = c
                break
            if rec.get("mal_id") and str(links.get("mal")) == str(rec["mal_id"]):
                md = c
                break
        if not md:
            rt = search_title.strip().lower()
            for c in candidates:
                attrs = (c.get("attributes") or {})
                titles = attrs.get("title") or {}
                cand_titles = [
                    str(v).strip().lower() for v in titles.values() if v
                ]
                for alt in (attrs.get("altTitles") or []):
                    if isinstance(alt, dict):
                        cand_titles.extend(str(v).strip().lower() for v in alt.values() if v)
                if rt and rt in cand_titles:
                    md = c
                    break
        if not md:
            # Never blindly fall back to candidates[0] — prevents cross-manga chapter mixing!
            return

        md_id = md["id"]
        rec["mangadex_id"] = md_id
        rec["mangadex_url"] = f"https://mangadex.org/title/{md_id}"

        # Cover art poster fallback
        if not rec["poster"]:
            for rel in md.get("relationships", []):
                if rel["type"] == "cover_art":
                    fn = (rel.get("attributes") or {}).get("fileName")
                    if fn:
                        rec["poster"] = f"https://uploads.mangadex.org/covers/{md_id}/{fn}"
                        if not rec["banner"]:
                            rec["banner"] = rec["poster"]
                            rec["banner_source"] = "MangaDexCover"
                        break

        # Fetch chapters
        raw = []
        offset = 0
        while offset < 3000 and not stop_event.is_set():
            fj = await mangadex_feed(session, md_id, offset, stop_event)
            batch = (fj or {}).get("data", [])
            if not batch:
                break
            for ch in batch:
                a = ch.get("attributes", {})
                raw.append({
                    "md_id": ch["id"],
                    "chapter_url": f"https://mangadex.org/chapter/{ch['id']}",
                    "volume": a.get("volume") or "No Vol",
                    "chapter": a.get("chapter") or "0",
                    "title": a.get("title") or "",
                    "pages": a.get("pages") or 0,
                    "image_urls": [],
                })
            offset += 500
            total = (fj or {}).get("total", 0)
            if offset >= total:
                break

        # Deduplicate
        dedup = {}
        for c in raw:
            k = f"{c['volume']}::{c['chapter']}"
            if k not in dedup or c["pages"] > dedup[k]["pages"]:
                dedup[k] = c

        def sort_key(c):
            try:
                v = float(c["volume"])
            except (ValueError, TypeError):
                v = 0
            try:
                ch = float(c["chapter"])
            except (ValueError, TypeError):
                ch = 0
            return (v if v else 9999, ch)

        chapters = sorted(dedup.values(), key=sort_key)

        # Preserve old images
        old_chapters = rec.get("chapters", [])
        old_map = {
            c["md_id"]: c["image_urls"]
            for c in old_chapters
            if c.get("image_urls")
        }
        for c in chapters:
            if c["md_id"] in old_map:
                c["image_urls"] = old_map[c["md_id"]]

        # Volume breakdown
        vol_break = {}
        vols = set()
        for c in chapters:
            vol_break[c["volume"]] = vol_break.get(c["volume"], 0) + 1
            if c["volume"] and c["volume"] != "No Vol":
                vols.add(c["volume"])

        rec["chapters"] = chapters
        rec["volume_breakdown"] = vol_break
        rec["total_volumes"] = max(rec.get("total_volumes", 0), len(vols))
        rec["total_chapters"] = max(rec.get("total_chapters", 0), len(chapters))

    # Fetch chapter image URLs (MangaDex @at-home)
    if CONFIG["images_enabled"] and chapters:
        limit = CONFIG.get("max_img_chaps_per_manga", 3)
        targets = chapters if (not limit or limit <= 0) else chapters[:limit]
        for c in targets:
            if stop_event.is_set():
                break
            if c.get("image_urls"):
                continue
            imgs = await mangadex_images(session, c["md_id"], stop_event)
            if imgs:
                c["image_urls"] = imgs


# ═══════════════════════════════════════════════════════════
#  AUTO-ROTATE SLICES
# ═══════════════════════════════════════════════════════════
def build_slices(genre, country, sort, start_page, auto_rotate):
    base = {"genre": genre, "country": country, "sort": sort, "start_page": start_page}
    if not auto_rotate:
        return [base]

    slices = [base]
    for s in ["POPULARITY_DESC", "SCORE_DESC", "TRENDING_DESC", "UPDATED_AT_DESC"]:
        for c in ["ALL", "JP", "KR", "CN"]:
            if s == sort and c == country:
                continue
            slices.append({"genre": genre, "country": c, "sort": s, "start_page": 1})

    if genre == "ALL":
        for g in ["Action", "Fantasy", "Romance", "Comedy", "Drama", "Sci-Fi",
                  "Mystery", "Slice of Life", "Horror", "Supernatural",
                  "Psychological", "Thriller", "Sports", "Mecha", "Music",
                  "Adventure", "Ecchi", "Mahou Shoujo"]:
            slices.append({"genre": g, "country": "ALL",
                           "sort": "POPULARITY_DESC", "start_page": 1})

    return slices


# ═══════════════════════════════════════════════════════════
#  MAIN CRAWLER ENGINE
# ═══════════════════════════════════════════════════════════
async def run_crawl():
    db = Database(CONFIG["db_file"])
    stop_event = asyncio.Event()

    def graceful_stop(*_):
        console.print("\n[yellow]Stopping gracefully...[/yellow]")
        stop_event.set()

    signal.signal(signal.SIGINT, graceful_stop)
    if hasattr(signal, "SIGTERM"):
        try:
            signal.signal(signal.SIGTERM, graceful_stop)
        except (ValueError, OSError):
            pass

    os.makedirs(CONFIG["output_dir"], exist_ok=True)

    try:
        await db.init()

        concurrency = CONFIG["workers"]
        skip_complete = CONFIG["skip_complete"]
        auto_save = CONFIG["auto_save_every"]
        auto_export = CONFIG["auto_export_every"]

        slices = build_slices("ALL", "ALL", "POPULARITY_DESC", 1, CONFIG["auto_rotate"])

        state = {
            "done": 0,
            "ok": 0,
            "fail": 0,
            "skip": 0,
            "new": 0,
            "target": 0,
            "task": "Starting...",
            "current_title": "",
            "start_time": time.monotonic(),
        }

        console.print(Panel(
            f"[bold red]KUROIRU MASTER DB[/bold red] v9.3 Python\n"
            f"Proxies: {len(proxy_mgr.proxies)} | Workers: {concurrency}\n"
            f"Slices: {len(slices)} | Skip Complete: {skip_complete}\n"
            f"DB: {CONFIG['db_file']} | Loaded: {len(db.records):,}",
            title="⚡ ULTRA-FAST CRAWLER",
            border_style="red",
        ))

        # Semaphore for concurrency
        sem = asyncio.Semaphore(concurrency)
        dirty_count = 0
        last_export_count = len(db.records)
        connector = aiohttp.TCPConnector(limit=max(32, concurrency * 4), ttl_dns_cache=300)

        async with aiohttp.ClientSession(connector=connector) as session:
            for si, sl in enumerate(slices):
                if stop_event.is_set():
                    break

                page = sl["start_page"]
                pending = None
                empty_retries = 0

                state["task"] = (
                    f"{sl['sort'].replace('_DESC','')}/"
                    f"{sl['country']}/{sl['genre']} "
                    f"({si+1}/{len(slices)})"
                )
                console.print(
                    f"[cyan]Slice {si+1}/{len(slices)}: "
                    f"{sl['sort']} | {sl['country']} | {sl['genre']} @ p{page}[/cyan]"
                )

                try:
                    while not stop_event.is_set():
                        # Build fetch
                        def fetch_p(p, sl=sl):
                            return post_anilist(
                                session, PAGE_QUERY,
                                {
                                    "page": p,
                                    "perPage": 50,
                                    "sort": [sl["sort"]],
                                    **({"genre": sl["genre"]} if sl["genre"] != "ALL" else {}),
                                    **({"country": sl["country"]} if sl["country"] != "ALL" else {}),
                                },
                                stop_event,
                            )

                        if pending:
                            json_data = await pending
                            pending = None
                        else:
                            json_data = await fetch_p(page)

                        page_obj = (json_data or {}).get("data", {}).get("Page", {})
                        media_list = page_obj.get("media", [])

                        if not media_list:
                            empty_retries += 1
                            if empty_retries < 2:
                                await asyncio.sleep(1.5)
                                continue
                            console.print(f"[dim]Slice end at page {page}[/dim]")
                            break

                        empty_retries = 0
                        total = page_obj.get("pageInfo", {}).get("total", 0)
                        if total:
                            state["target"] = max(state["target"], total)

                        has_next = bool(page_obj.get("pageInfo", {}).get("hasNextPage"))

                        # True background prefetch of next page
                        if has_next and not stop_event.is_set():
                            pending = asyncio.create_task(fetch_p(page + 1))

                        # Parallel enrichment
                        async def process_one(m):
                            async with sem:
                                if stop_event.is_set():
                                    return
                                try:
                                    rec = format_anilist(m)
                                    existing_id = db.find_id(rec)
                                    existing = db.records.get(existing_id) if existing_id else None

                                    has_images = (
                                        not CONFIG["images_enabled"]
                                        or any(c.get("image_urls") for c in (existing.get("chapters") or []))
                                    ) if existing else False
                                    if (
                                        skip_complete
                                        and existing
                                        and existing.get("chapters")
                                        and existing.get("banner")
                                        and existing.get("description")
                                        and has_images
                                    ):
                                        state["done"] += 1
                                        state["skip"] += 1
                                        return

                                    # Preserve existing chapters so only missing image_urls are fetched
                                    if existing and existing.get("chapters"):
                                        rec["chapters"] = existing["chapters"]
                                        rec["volume_breakdown"] = existing.get("volume_breakdown", {})
                                        if existing.get("mangadex_id") and not rec.get("mangadex_id"):
                                            rec["mangadex_id"] = existing["mangadex_id"]
                                            rec["mangadex_url"] = existing.get("mangadex_url", "")

                                    state["current_title"] = rec["title"]
                                    await enrich_record(session, rec, stop_event)

                                    is_new = existing_id not in db.records
                                    db.upsert(rec)
                                    state["done"] += 1
                                    state["ok"] += 1
                                    if is_new:
                                        state["new"] += 1
                                except Exception as exc:
                                    state["fail"] += 1
                                    console.print(f"[red]Error processing item: {exc}[/red]")

                        tasks = [asyncio.create_task(process_one(m)) for m in media_list]
                        await asyncio.gather(*tasks)

                        # Batch save
                        dirty_count += len(media_list)
                        if dirty_count >= auto_save:
                            await db.save()
                            dirty_count = 0

                        # Live page progress line
                        elapsed_now = max(0.001, time.monotonic() - state["start_time"])
                        rpm_now = state["done"] / (elapsed_now / 60)
                        console.print(
                            f"[dim]p{page} | DB: {len(db.records):,} (+{state['new']:,}) | "
                            f"OK: {state['ok']:,} Skip: {state['skip']:,} Fail: {state['fail']:,} | "
                            f"{rpm_now:.0f} RPM | Cache: {api_cache.hits:,}[/dim]"
                        )

                        # Auto export
                        if len(db.records) - last_export_count >= auto_export:
                            last_export_count = len(db.records)
                            export_json(db, f"checkpoint_{len(db.records)}")
                            export_csv(db, f"checkpoint_{len(db.records)}")

                        if not has_next:
                            break

                        page += 1
                        await asyncio.sleep(CONFIG["page_sleep_ms"] / 1000.0)
                finally:
                    if pending and not pending.done():
                        pending.cancel()
                        try:
                            await pending
                        except (asyncio.CancelledError, Exception):
                            pass

            # Final save
            await db.save()
            state["task"] = "Completed" if not stop_event.is_set() else "Stopped"

        # Print final stats
        elapsed = time.monotonic() - state["start_time"]
        speed_rpm = state["done"] / (elapsed / 60) if elapsed > 0 else 0
        console.print()
        console.print(Panel(
            f"[bold green]✅ CRAWL COMPLETE[/bold green]\n\n"
            f"  Total Records: [bold]{len(db.records):,}[/bold]\n"
            f"  New Added:     [bold]{state['new']:,}[/bold]\n"
            f"  Processed:     [bold]{state['done']:,}[/bold]\n"
            f"  Skipped:       [bold]{state['skip']:,}[/bold]\n"
            f"  Failed:        [bold]{state['fail']:,}[/bold]\n"
            f"  Cache Hits:    [bold]{api_cache.hits:,}[/bold]\n"
            f"  Time:          [bold]{elapsed:.1f}s ({elapsed/60:.1f}min)[/bold]\n"
            f"  Speed:         [bold]{speed_rpm:.0f} RPM[/bold]\n\n"
            f"  Proxy: {proxy_mgr.health_text()}\n"
            f"  Direct: {direct_stats}",
            title="🏁 RESULTS",
            border_style="green",
        ))

        # Final export
        export_json(db, "complete")
        export_csv(db, "complete")
    finally:
        await db.close()


# ═══════════════════════════════════════════════════════════
#  EXPORT FUNCTIONS
# ═══════════════════════════════════════════════════════════
def export_csv(db, tag="full"):
    records = list(db.records.values())
    if not records:
        console.print("[red]No records to export[/red]")
        return

    fn = os.path.join(CONFIG["output_dir"], f"kuroiru_{tag}_{len(records)}.csv")
    headers = [
        "ID", "MAL_ID", "AniList_ID", "MangaDex_ID", "Title",
        "Title_En", "Title_Romaji", "Title_Native", "Synonyms",
        "Type", "Genres", "Tags", "Author", "Year", "Status", "Score",
        "Volumes", "Chapters_Count", "Chapters_With_Images", "Chapter_Image_URLs_Count",
        "Poster", "Banner", "Banner_Source",
        "Kuroiru_URL", "MangaDex_URL", "Description",
        "Volume_Breakdown", "Chapters_JSON",
    ]

    with open(fn, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, quoting=csv.QUOTE_ALL)
        w.writerow(headers)
        for m in records:
            chaps = m.get("chapters", [])
            ch_with_img = sum(1 for c in chaps if c.get("image_urls"))
            img_count = sum(len(c.get("image_urls") or []) for c in chaps)
            w.writerow([
                m.get("id", ""),
                m.get("mal_id", ""),
                m.get("anilist_id", ""),
                m.get("mangadex_id", ""),
                m.get("title", ""),
                m.get("title_en", ""),
                m.get("title_romaji", ""),
                m.get("title_native", ""),
                ", ".join(str(x.get("name", "") if isinstance(x, dict) else x) for x in (m.get("synonyms") or []) if x),
                m.get("type", ""),
                ", ".join(str(x.get("name", "") if isinstance(x, dict) else x) for x in (m.get("genres") or []) if x),
                ", ".join(str(x.get("name", "") if isinstance(x, dict) else x) for x in (m.get("tags") or []) if x),
                m.get("author", ""),
                m.get("year", ""),
                m.get("status", ""),
                m.get("score", ""),
                m.get("total_volumes", 0),
                len(chaps),
                ch_with_img,
                img_count,
                m.get("poster", ""),
                m.get("banner", ""),
                m.get("banner_source", ""),
                m.get("kuroiru_url", ""),
                m.get("mangadex_url", ""),
                m.get("description", ""),
                json.dumps(m.get("volume_breakdown", {}), ensure_ascii=False),
                json.dumps(chaps, ensure_ascii=False),
            ])

    console.print(f"[green]CSV: {fn} ({len(records):,} records)[/green]")


def export_json(db, tag="full"):
    records = list(db.records.values())
    if not records:
        console.print("[red]No records to export[/red]")
        return

    fn = os.path.join(CONFIG["output_dir"], f"kuroiru_{tag}_{len(records)}.json")
    with open(fn, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=1)

    size_mb = os.path.getsize(fn) / 1024 / 1024
    console.print(f"[green]JSON: {fn} ({len(records):,} records, {size_mb:.1f}MB)[/green]")


# ═══════════════════════════════════════════════════════════
#  TARGETED BACKFILL MODE (banners / mappings / images / export)
# ═══════════════════════════════════════════════════════════
async def run_backfill(mode: str):
    db = Database(CONFIG["db_file"])
    stop_event = asyncio.Event()

    def graceful_stop(*_):
        console.print("\n[yellow]Stopping gracefully...[/yellow]")
        stop_event.set()

    signal.signal(signal.SIGINT, graceful_stop)
    if hasattr(signal, "SIGTERM"):
        try:
            signal.signal(signal.SIGTERM, graceful_stop)
        except (ValueError, OSError):
            pass

    os.makedirs(CONFIG["output_dir"], exist_ok=True)
    try:
        await db.init()
        if mode == "export":
            export_csv(db, "master_complete")
            export_json(db, "master_complete")
            return

        if mode == "backfill-banners":
            targets = [r for r in db.records.values() if r.get("banner_source") not in ("AniList", "Kitsu")]
        elif mode == "backfill-mappings":
            targets = [r for r in db.records.values() if not r.get("mangadex_id") or not r.get("chapters")]
        elif mode == "backfill-images":
            targets = [
                r for r in db.records.values()
                if (r.get("chapters") or []) and not any(c.get("image_urls") for c in r.get("chapters") or [])
            ]
        else:
            console.print(f"[red]Unknown mode: {mode}[/red]")
            return

        console.print(Panel(
            f"Mode: [bold]{mode}[/bold] | Targets: [bold]{len(targets):,}[/bold] / {len(db.records):,}\n"
            f"Proxies: {len(proxy_mgr.proxies)} ({CONFIG['proxy_rps']} RPS each) | Workers: {CONFIG['workers']}",
            title="⚡ BACKFILL ENGINE",
            border_style="cyan",
        ))
        if not targets:
            console.print("[green]Nothing left to backfill![/green]")
            return

        done = 0
        updated = 0
        t0 = time.monotonic()
        sem = asyncio.Semaphore(CONFIG["workers"])
        connector = aiohttp.TCPConnector(limit=max(40, CONFIG["workers"] * 4), ttl_dns_cache=300)

        async with aiohttp.ClientSession(connector=connector) as session:
            async def work(rec):
                nonlocal done, updated
                async with sem:
                    if stop_event.is_set():
                        return
                    try:
                        changed = False
                        if mode == "backfill-banners":
                            title_q = rec.get("title_romaji") or rec.get("title_en") or rec.get("title")
                            banner = await fetch_kitsu_banner(session, title_q, stop_event)
                            if banner:
                                rec["banner"] = banner
                                rec["banner_source"] = "Kitsu"
                                changed = True
                        elif mode == "backfill-mappings":
                            old_md = rec.get("mangadex_id")
                            old_ch = len(rec.get("chapters") or [])
                            prev_img = CONFIG["images_enabled"]
                            CONFIG["images_enabled"] = False
                            try:
                                await enrich_record(session, rec, stop_event)
                            finally:
                                CONFIG["images_enabled"] = prev_img
                            if rec.get("mangadex_id") != old_md or len(rec.get("chapters") or []) > old_ch:
                                changed = True
                        elif mode == "backfill-images":
                            chaps = rec.get("chapters") or []
                            limit = CONFIG.get("max_img_chaps_per_manga", 3)
                            pick = chaps if (not limit or limit <= 0) else chaps[:limit]
                            for c in pick:
                                if stop_event.is_set():
                                    break
                                if c.get("image_urls") or not c.get("md_id"):
                                    continue
                                imgs = await mangadex_images(session, c["md_id"], stop_event)
                                if imgs:
                                    c["image_urls"] = imgs
                                    changed = True
                        if changed:
                            rec["updated_at"] = datetime.now().isoformat()
                            db.upsert(rec)
                            updated += 1
                    except Exception as exc:
                        console.print(f"[red]Backfill error ({rec.get('id')}): {exc}[/red]")
                    finally:
                        done += 1
                        if done % 100 == 0 or done == len(targets):
                            elapsed = max(0.001, time.monotonic() - t0)
                            console.print(
                                f"[dim]{mode} | {done:,}/{len(targets):,} | Updated: {updated:,} | "
                                f"{done/(elapsed/60):.0f} RPM | {proxy_mgr.health_text()}[/dim]"
                            )
                        if done % CONFIG["auto_save_every"] == 0:
                            await db.save()

            # Process in chunks to keep memory/cancellation snappy
            chunk = 200
            for i in range(0, len(targets), chunk):
                if stop_event.is_set():
                    break
                await asyncio.gather(*(work(r) for r in targets[i:i + chunk]))
                await db.save()

        await db.save()
        export_csv(db, f"{mode}_complete")
        console.print(f"[bold green]Done! Updated {updated:,}/{done:,} records.[/bold green]")
    finally:
        await db.close()


# ═══════════════════════════════════════════════════════════
#  ENTRY POINT
# ═══════════════════════════════════════════════════════════
def main():
    parser = argparse.ArgumentParser(description="Kuroiru Master DB Crawler v9.4 (per-proxy + multi-site ready)")
    parser.add_argument("--db", default=CONFIG["db_file"], help="SQLite DB file path")
    parser.add_argument("--output-dir", default=CONFIG["output_dir"], help="Export folder path")
    parser.add_argument(
        "--mode",
        choices=["full", "backfill-banners", "backfill-mappings", "backfill-images", "export"],
        default="full",
        help="Run mode",
    )
    parser.add_argument("--workers", type=int, default=CONFIG["workers"], help="Concurrent workers")
    parser.add_argument("--proxy-rps", type=float, default=CONFIG["proxy_rps"], help="Max requests/sec per proxy")
    parser.add_argument("--max-img-chaps", type=int, default=CONFIG["max_img_chaps_per_manga"], help="0 = ALL chapters")
    parser.add_argument("--no-kitsu", action="store_true", help="Disable Kitsu banner lookup")
    parser.add_argument("--no-images", action="store_true", help="Disable chapter image URL fetching")
    args = parser.parse_args()

    CONFIG["db_file"] = args.db
    CONFIG["output_dir"] = args.output_dir
    CONFIG["workers"] = max(1, args.workers)
    CONFIG["proxy_rps"] = max(0.5, args.proxy_rps)
    CONFIG["max_img_chaps_per_manga"] = args.max_img_chaps
    if args.no_kitsu:
        CONFIG["kitsu_enabled"] = False
    if args.no_images:
        CONFIG["images_enabled"] = False

    os.makedirs(CONFIG["output_dir"], exist_ok=True)

    console.print(Panel(
        "[bold red]KUROIRU MASTER DB CRAWLER[/bold red]\n"
        "[bold]v9.4 — Per-Proxy Async + Multi-Site Ready[/bold]\n\n"
        f"Mode: {args.mode}\n"
        f"Proxies: {len(CONFIG['proxies'])} ({CONFIG['proxy_rps']} RPS each)\n"
        f"Workers: {CONFIG['workers']}\n"
        f"Kitsu Banners: {CONFIG['kitsu_enabled']} | Images: {CONFIG['images_enabled']} (cap={CONFIG['max_img_chaps_per_manga']})\n"
        f"DB: {CONFIG['db_file']}\n"
        f"Output: {CONFIG['output_dir']}/\n\n"
        "[dim]Press Ctrl+C to stop gracefully[/dim]",
        title="⚡ STARTUP",
        border_style="red",
    ))

    try:
        if args.mode == "full":
            asyncio.run(run_crawl())
        else:
            asyncio.run(run_backfill(args.mode))
    except KeyboardInterrupt:
        console.print("\n[yellow]Stopped by user[/yellow]")
    except Exception as e:
        console.print(f"[red]Fatal error: {e}[/red]")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    main()