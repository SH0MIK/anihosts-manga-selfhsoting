#!/usr/bin/env python3
"""
ANIWORKS.NET — Fast Sitemap-Driven Async Python Extractor
Discovers ALL manga via /sitemap/manga-0.xml..manga-8.xml and fetches detail pages for:
  - High-res poster & real 1920px wide banner
  - Cross-site mapping IDs (MAL, AniList, MangaDex, Kitsu, MangaUpdates)
  - Title, description, type, status, year, genres
  - Chapter list & chapter count
Stores everything persistently in SQLite WAL with automatic resume & graceful Ctrl+C.
"""

import argparse
import asyncio
import csv
import html as html_lib
import json
import logging
import re
import signal
import sqlite3
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

import aiohttp

BASE = "https://aniworks.net"
SITEMAP_INDEX = f"{BASE}/sitemap.xml"

ANTI_BOT_RE = re.compile(
    r"(cf-turnstile|challenges\.cloudflare\.com|hcaptcha|g-recaptcha|verify you are human|just a moment\.\.\.)",
    re.IGNORECASE,
)

TITLE_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.IGNORECASE | re.DOTALL)
HTML_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
META_DESC_RE = re.compile(
    r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']', re.IGNORECASE
)
OG_DESC_RE = re.compile(
    r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']', re.IGNORECASE
)
COVER_RE = re.compile(
    r'https://img\.aniworks\.net/(?:w/\d+/)?records/uploads/images/manga_cover/[^"\'\s\\]+',
    re.IGNORECASE,
)
BANNER_RE = re.compile(
    r'https://img\.aniworks\.net/(?:w/\d+/)?records/uploads/images/manga_banner/[^"\'\s\\]+',
    re.IGNORECASE,
)
CH_LINK_RE = re.compile(
    r'href=["\'](/manga/\d+/[^"\']*/chapter/[^"\'?#]+)["\']',
    re.IGNORECASE,
)
MAL_RE = re.compile(r"myanimelist\.net/manga/(\d+)", re.IGNORECASE)
AL_RE = re.compile(r"anilist\.co/manga/(\d+)", re.IGNORECASE)
MD_RE = re.compile(r"mangadex\.org/title/([0-9a-fA-F-]{10,64})", re.IGNORECASE)
KITSU_RE = re.compile(r"kitsu\.(?:io|app)/manga/([^/?#\"'\s\\]+)", re.IGNORECASE)
MU_RE = re.compile(r"mangaupdates\.com/series/([^/?#\"'\s\\]+)", re.IGNORECASE)
YEAR_RE = re.compile(r"\b(19\d{2}|20[0-3]\d)\b")
TAG_RE = re.compile(r"<[^>]+>")
SLUG_ID_RE = re.compile(r"/manga/(\d+)/?([^/?#]*)")

SCHEMA = """
CREATE TABLE IF NOT EXISTS manga (
    id TEXT PRIMARY KEY,
    url TEXT,
    title TEXT,
    poster TEXT DEFAULT '',
    banner TEXT DEFAULT '',
    has_poster INTEGER DEFAULT 0,
    has_real_banner INTEGER DEFAULT 0,
    type TEXT DEFAULT '',
    status TEXT DEFAULT '',
    year TEXT DEFAULT '',
    genres_json TEXT DEFAULT '[]',
    tags_json TEXT DEFAULT '[]',
    description TEXT DEFAULT '',
    mal_id INTEGER,
    anilist_id INTEGER,
    mangadex_id TEXT DEFAULT '',
    kitsu_id TEXT DEFAULT '',
    mangaupdates_id TEXT DEFAULT '',
    chapter_count INTEGER DEFAULT 0,
    chapters_json TEXT DEFAULT '[]',
    slices_json TEXT DEFAULT '[]',
    hydrated INTEGER DEFAULT 1,
    updated_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT,
    stage TEXT,
    error TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_aw_url ON manga(url);
CREATE INDEX IF NOT EXISTS idx_aw_mal ON manga(mal_id);
CREATE INDEX IF NOT EXISTS idx_aw_al ON manga(anilist_id);
CREATE INDEX IF NOT EXISTS idx_aw_updated ON manga(updated_at);
"""


def clean_text(s) -> str:
    if not s:
        return ""
    return " ".join(html_lib.unescape(TAG_RE.sub(" ", str(s))).split()).strip()


def pick_best_img(urls: list, prefer_w="1920") -> str:
    if not urls:
        return ""
    uniq = list(dict.fromkeys(u.rstrip(").,;\"'") for u in urls))
    for u in uniq:
        if f"/w/{prefer_w}/" in u:
            return u
    for u in uniq:
        if "/large/" in u:
            return u
    for u in uniq:
        if "/w/1280/" in u or "/w/960/" in u:
            return u
    return uniq[0]


def parse_detail_html(manga_id: str, url: str, body: str) -> dict:
    # Title (prefer clean <title> over multi-span <h1>)
    title = ""
    m_t = HTML_TITLE_RE.search(body)
    if m_t:
        title = clean_text(m_t.group(1)).split("|")[0].strip()
    if not title:
        m_h1 = TITLE_RE.search(body)
        if m_h1:
            title = clean_text(m_h1.group(1))
    if not title:
        title = url.rstrip("/").split("/")[-1].replace("_", " ")

    # Poster & real 1920px wide banner (NEVER copy portrait poster into banner!)
    poster = pick_best_img(COVER_RE.findall(body), prefer_w="640")
    banner = pick_best_img(BANNER_RE.findall(body), prefer_w="1920")
    has_poster = 1 if poster else 0
    has_real_banner = 1 if (banner and banner != poster and "/manga_banner/" in banner) else 0
    if not has_real_banner:
        banner = ""

    # Description
    m_desc = META_DESC_RE.search(body) or OG_DESC_RE.search(body)
    desc = clean_text(m_desc.group(1))[:650] if m_desc else ""

    # Cross-site mapping IDs
    mal_m = MAL_RE.search(body)
    al_m = AL_RE.search(body)
    md_m = MD_RE.search(body)
    ki_m = KITSU_RE.search(body)
    mu_m = MU_RE.search(body)

    # Chapters
    ch_paths = list(dict.fromkeys(CH_LINK_RE.findall(body)))
    chapters = []
    for p in ch_paths:
        ch_num = p.rstrip("/").split("/")[-1]
        chapters.append({"chapter": ch_num, "title": f"Chapter {ch_num}", "url": urljoin(BASE, p)})

    # Type & Status heuristic from page snippet
    mtype = ""
    for cand in ("Manhwa", "Manhua", "Light Novel", "One-shot", "Manga"):
        if re.search(rf">\s*{cand}\s*<", body, re.IGNORECASE):
            mtype = cand
            break
    status = ""
    for cand in ("Releasing", "Finished", "Completed", "Hiatus", "Cancelled", "Ongoing"):
        if re.search(rf">\s*{cand}\s*<", body, re.IGNORECASE):
            status = cand
            break
    year_m = re.search(r"(?:Published|Released|Year)[^0-9]{0,20}(19\d{2}|20[0-3]\d)", body, re.IGNORECASE)
    year = year_m.group(1) if year_m else ""

    return {
        "id": str(manga_id),
        "url": url,
        "title": title,
        "poster": poster,
        "banner": banner,
        "has_poster": has_poster,
        "has_real_banner": has_real_banner,
        "type": mtype,
        "status": status,
        "year": year,
        "description": desc,
        "mal_id": int(mal_m.group(1)) if mal_m else None,
        "anilist_id": int(al_m.group(1)) if al_m else None,
        "mangadex_id": md_m.group(1) if md_m else "",
        "kitsu_id": ki_m.group(1) if ki_m else "",
        "mangaupdates_id": mu_m.group(1) if mu_m else "",
        "chapter_count": len(chapters),
        "chapters": chapters,
    }


class AniWorksDB:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), timeout=30)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        # Ensure new columns exist if upgrading an older aniworks.db
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(manga)")}
        for col, cdef in [
            ("mal_id", "INTEGER"),
            ("anilist_id", "INTEGER"),
            ("mangadex_id", "TEXT DEFAULT ''"),
            ("kitsu_id", "TEXT DEFAULT ''"),
            ("mangaupdates_id", "TEXT DEFAULT ''"),
        ]:
            if col not in cols:
                self.conn.execute(f"ALTER TABLE manga ADD COLUMN {col} {cdef}")
        self.conn.commit()

    def completed_ids(self) -> set:
        return {str(r[0]) for r in self.conn.execute("SELECT id FROM manga")}

    def save(self, rec: dict):
        now_iso = datetime.now().isoformat()
        self.conn.execute(
            """INSERT OR REPLACE INTO manga (
                id, url, title, poster, banner, has_poster, has_real_banner,
                type, status, year, genres_json, tags_json, description,
                mal_id, anilist_id, mangadex_id, kitsu_id, mangaupdates_id,
                chapter_count, chapters_json, slices_json, hydrated, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                rec["id"], rec["url"], rec["title"], rec["poster"], rec["banner"],
                rec["has_poster"], rec["has_real_banner"], rec["type"], rec["status"],
                rec["year"], "[]", "[]", rec["description"],
                rec["mal_id"], rec["anilist_id"], rec["mangadex_id"],
                rec["kitsu_id"], rec["mangaupdates_id"],
                rec["chapter_count"], json.dumps(rec["chapters"], ensure_ascii=False),
                '["sitemap"]', 1, now_iso,
            ),
        )
        self.conn.commit()

    def failure(self, url: str, stage: str, error: str):
        self.conn.execute(
            "INSERT INTO failures(url, stage, error) VALUES (?,?,?)",
            (url, stage, str(error)[:1000]),
        )
        self.conn.commit()

    def count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM manga").fetchone()[0]

    def export_csv(self, out_path: Path):
        rows = self.conn.execute(
            "SELECT id, title, url, has_poster, has_real_banner, mal_id, anilist_id, "
            "mangadex_id, kitsu_id, mangaupdates_id, chapter_count, type, status, year, "
            "poster, banner, description FROM manga ORDER BY CAST(id AS INTEGER)"
        ).fetchall()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, quoting=csv.QUOTE_ALL)
            w.writerow([
                "AniWorks_ID", "Title", "URL", "Has_Poster", "Has_Real_Banner",
                "MAL_ID", "AniList_ID", "MangaDex_ID", "Kitsu_ID", "MangaUpdates_ID",
                "Chapter_Count", "Type", "Status", "Year", "Poster_URL", "Banner_URL", "Description",
            ])
            for r in rows:
                w.writerow([
                    r[0], r[1], r[2], "YES" if r[3] else "NO", "YES" if r[4] else "NO",
                    r[5] or "", r[6] or "", r[7], r[8], r[9], r[10], r[11], r[12], r[13],
                    r[14], r[15], r[16],
                ])
        logging.info("CSV saved: %s (%d rows)", out_path, len(rows))

    def close(self):
        self.conn.close()


async def discover_manga_urls(session: aiohttp.ClientSession, stop_event: asyncio.Event) -> list:
    items = {}  # id -> url
    async with session.get(SITEMAP_INDEX) as r:
        r.raise_for_status()
        idx_xml = await r.text(errors="replace")
    root = ET.fromstring(idx_xml)
    manga_maps = [
        node.text.strip()
        for node in root.iter()
        if isinstance(node.tag, str) and node.tag.rsplit("}", 1)[-1] == "loc" and node.text and "/manga-" in node.text
    ]
    logging.info("Found %d manga sitemaps", len(manga_maps))

    for sm_url in manga_maps:
        if stop_event.is_set():
            break
        try:
            async with session.get(sm_url) as r:
                if not r.ok:
                    logging.warning("Sitemap %s HTTP %d", sm_url, r.status)
                    continue
                sm_xml = await r.text(errors="replace")
            sm_root = ET.fromstring(sm_xml)
            for node in sm_root.iter():
                if isinstance(node.tag, str) and node.tag.rsplit("}", 1)[-1] == "loc" and node.text:
                    loc = node.text.strip()
                    m = SLUG_ID_RE.search(loc)
                    if m:
                        items[m.group(1)] = loc
            logging.info("%s -> discovered=%d", sm_url.split("/")[-1], len(items))
        except Exception as exc:
            logging.warning("Sitemap %s failed: %s", sm_url, exc)
    return sorted(items.items(), key=lambda x: int(x[0]))


async def run(args):
    db = AniWorksDB(args.db)
    stop_event = asyncio.Event()
    signal.signal(signal.SIGINT, lambda *_: stop_event.set())

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    connector = aiohttp.TCPConnector(limit=max(16, args.workers * 4), ttl_dns_cache=300)
    timeout = aiohttp.ClientTimeout(total=args.timeout)

    rate_lock = asyncio.Lock()
    last_req = [0.0]

    async def rate_limit():
        async with rate_lock:
            wait = args.delay - (time.monotonic() - last_req[0])
            if wait > 0:
                await asyncio.sleep(wait)
            last_req[0] = time.monotonic()

    try:
        async with aiohttp.ClientSession(headers=headers, connector=connector, timeout=timeout) as session:
            logging.info("Discovering AniWorks manga catalogue...")
            discovered = await discover_manga_urls(session, stop_event)
            if not discovered:
                logging.error("No AniWorks manga URLs discovered!")
                return 1

            existing = db.completed_ids()
            queue = [(mid, url) for mid, url in discovered if mid not in existing]
            initial_done = len(discovered) - len(queue)
            if args.limit > 0:
                queue = queue[: args.limit]
            total = initial_done + len(queue)
            logging.info("Discovered=%d existing=%d remaining=%d", len(discovered), initial_done, len(queue))

            done = 0
            ok = 0
            fail = 0
            t0 = time.monotonic()
            sem = asyncio.Semaphore(args.workers)
            anti_bot_hit = asyncio.Event()

            async def worker(mid, url):
                nonlocal done, ok, fail
                async with sem:
                    if stop_event.is_set() or anti_bot_hit.is_set():
                        return
                    for attempt in range(args.retries + 1):
                        if stop_event.is_set() or anti_bot_hit.is_set():
                            return
                        try:
                            await rate_limit()
                            async with session.get(url) as resp:
                                if resp.status == 429 or resp.status >= 500:
                                    if attempt < args.retries:
                                        await asyncio.sleep(min(2 ** attempt, 12))
                                        continue
                                    raise RuntimeError(f"HTTP {resp.status}")
                                if resp.status in (404, 410):
                                    raise RuntimeError(f"HTTP {resp.status}")
                                body = await resp.text(errors="replace")
                                if ANTI_BOT_RE.search(body):
                                    anti_bot_hit.set()
                                    db.failure(url, "anti_bot", f"Anti-bot/CAPTCHA gate (HTTP {resp.status})")
                                    logging.error("STOPPED: Anti-bot/CAPTCHA detected at %s", url)
                                    return
                                rec = parse_detail_html(mid, url, body)
                                db.save(rec)
                                ok += 1
                                done += 1
                                if done % 20 == 0 or done <= 5 or done == len(queue):
                                    elapsed = max(0.001, time.monotonic() - t0)
                                    logging.info(
                                        "Processed %d/%d | Saved %d | Fail %d | %.0f RPM | %s (B=%d Ch=%d MAL=%s AL=%s)",
                                        initial_done + done, total, db.count(), fail,
                                        done / (elapsed / 60), rec["title"][:40],
                                        rec["has_real_banner"], rec["chapter_count"],
                                        rec["mal_id"], rec["anilist_id"],
                                    )
                                return
                        except Exception as exc:
                            if attempt >= args.retries:
                                fail += 1
                                done += 1
                                db.failure(url, "detail", str(exc))
                                logging.warning("FAILED %s: %s", mid, exc)
                                return
                            await asyncio.sleep(min(2 ** attempt, 8))

            # Process in clean chunks to keep memory tiny & Ctrl+C responsive
            chunk_size = max(20, args.workers * 10)
            for i in range(0, len(queue), chunk_size):
                if stop_event.is_set() or anti_bot_hit.is_set():
                    break
                await asyncio.gather(*(worker(m, u) for m, u in queue[i:i + chunk_size]))

            if args.export_csv:
                db.export_csv(args.export_csv)
            logging.info("AniWorks complete | ok=%d fail=%d total_db=%d", ok, fail, db.count())
            return 2 if anti_bot_hit.is_set() else 0
    finally:
        db.close()


def main():
    p = argparse.ArgumentParser(description="AniWorks.net sitemap async extractor")
    p.add_argument("--base-url", default=BASE, help="Base URL (unused; uses https://aniworks.net)")
    p.add_argument("--db", type=Path, default=Path("aniworks.db"))
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--delay", type=float, default=0.25, help="Minimum seconds between request starts")
    p.add_argument("--retries", type=int, default=3)
    p.add_argument("--timeout", type=float, default=25)
    p.add_argument("--limit", type=int, default=0, help="0 = all discovered titles")
    p.add_argument("--export-csv", type=Path, default=None)
    args = p.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
