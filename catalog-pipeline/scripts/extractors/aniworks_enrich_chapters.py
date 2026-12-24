#!/usr/bin/env python3
"""
ANIWORKS CHAPTER IMAGE URL ENRICHER
Why? aniworks.net/manga/{id}/{slug}/chapter/{n} is a DISCUSSION page — AniWorks does NOT host
chapter page images. Instead, AniWorks gives us:
  - High-res Poster URL (img.aniworks.net/records/uploads/images/manga_cover/...)
  - Real 1920px Wide Banner URL (img.aniworks.net/w/1920/records/uploads/images/manga_banner/...)
  - Exact MAL_ID + AniList_ID

This script enriches every AniWorks manga with REAL chapter image URLs:
  1. First checks your local FINAL_MANGA_DATASET / kuroiru_master.db (instant, zero API calls,
     strictly zero-mixing verified chapters!).
  2. For missing titles, queries MangaDex via ALL 5 Cloudflare Worker proxies in parallel
     (STRICT exact al/mal link match ONLY — NEVER blind candidates[0]!).
  3. Saves everything cleanly into aniworks_enriched.db + optional clean CSV/JSON exports.
"""

import argparse
import asyncio
import csv
import json
import logging
import signal
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from config import INPUT_DIR
from urllib.parse import quote

import aiohttp

DEFAULT_PROXIES = [
    "https://mute-resonance-7947.anifixmaurya.workers.dev/?url=",
    "https://noisy-star-51d5.mauryadivyansh598.workers.dev/?url=",
    "https://manga.anshika-maurya5656.workers.dev/?url=",
    "https://manga.study-self7812.workers.dev/?url=",
    "https://weathered-smoke-c472.cyngcreator1234.workers.dev/?url=",
]

OUT_SCHEMA = """
CREATE TABLE IF NOT EXISTS aniworks_full (
    aniworks_id TEXT PRIMARY KEY,
    title TEXT,
    aniworks_url TEXT,
    poster_url TEXT,
    banner_url TEXT,
    has_real_banner INTEGER DEFAULT 0,
    mal_id INTEGER,
    anilist_id INTEGER,
    mangadex_id TEXT DEFAULT '',
    type TEXT DEFAULT '',
    status TEXT DEFAULT '',
    year TEXT DEFAULT '',
    description TEXT DEFAULT '',
    chapter_count INTEGER DEFAULT 0,
    chapters_with_images INTEGER DEFAULT 0,
    image_url_count INTEGER DEFAULT 0,
    chapters_json TEXT DEFAULT '[]',
    source_chapters TEXT DEFAULT '',
    updated_at TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_awf_md ON aniworks_full(mangadex_id);
CREATE INDEX IF NOT EXISTS idx_awf_al ON aniworks_full(anilist_id);
CREATE INDEX IF NOT EXISTS idx_awf_mal ON aniworks_full(mal_id);
"""


@dataclass
class ProxyNode:
    id: int
    base: str
    cooldown_until: float = 0.0
    next_ok_at: float = 0.0
    ok: int = 0
    err: int = 0
    avg_ms: float = 0.0


class ProxyPool:
    def __init__(self, urls, rps_each=3.5, proxy_key=""):
        self.nodes = [ProxyNode(i + 1, u.strip()) for i, u in enumerate(urls) if u.strip().startswith("http")]
        self.min_interval = 1.0 / max(0.5, float(rps_each))
        self.proxy_key = proxy_key
        self.cursor = 0
        self.lock = asyncio.Lock()

    async def pick(self, stop_event):
        for _ in range(30):
            if stop_event.is_set():
                return None
            async with self.lock:
                now = time.monotonic()
                avail = sorted(
                    [n for n in self.nodes if n.cooldown_until <= now and n.next_ok_at <= now],
                    key=lambda n: n.avg_ms or 200,
                )
                if avail:
                    self.cursor = (self.cursor + 1) % len(avail)
                    chosen = avail[self.cursor]
                    chosen.next_ok_at = now + self.min_interval
                    return chosen
                soonest = min(max(n.cooldown_until, n.next_ok_at) for n in self.nodes)
            await asyncio.sleep(min(max(0.05, soonest - time.monotonic()), 0.75))
        return None

    async def get_json(self, session, target_url, stop_event, retries=3):
        headers = {}
        if self.proxy_key:
            headers["X-Proxy-Key"] = self.proxy_key
        encoded = quote(target_url, safe="")
        for attempt in range(retries):
            if stop_event.is_set():
                return None
            node = await self.pick(stop_event)
            if not node:
                return None
            t0 = time.monotonic()
            try:
                async with session.get(
                    f"{node.base}{encoded}",
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=20),
                ) as resp:
                    ms = (time.monotonic() - t0) * 1000
                    node.avg_ms = node.avg_ms * 0.7 + ms * 0.3 if node.avg_ms else ms
                    if resp.status == 429:
                        try:
                            wait_s = max(2, int(resp.headers.get("Retry-After", 4)))
                        except ValueError:
                            wait_s = 4
                        node.cooldown_until = time.monotonic() + wait_s
                        node.err += 1
                        continue
                    if resp.ok:
                        node.ok += 1
                        return await resp.json()
                    node.err += 1
            except Exception:
                node.err += 1
                node.cooldown_until = time.monotonic() + 1.5
            await asyncio.sleep(0.1)
        return None


def load_local_verified(final_db: Path):
    """Load strictly verified zero-mixing (al/mal -> chapters + mangadex_id) from FINAL_MANGA_DATASET."""
    if not final_db or not final_db.exists():
        return {}, {}, {}
    logging.info("Loading local verified chapters from %s ...", final_db)
    by_al, by_mal, ch_data = {}, {}, {}
    c = sqlite3.connect(f"file:{final_db.as_posix()}?mode=ro", uri=True)
    for mid, al, mal, md in c.execute("SELECT manga_id, anilist_id, mal_id, mangadex_id FROM mappings"):
        if al:
            by_al[int(al)] = (mid, md or "")
        if mal:
            by_mal[int(mal)] = (mid, md or "")
    imgs_by_ch = {}
    for mid, cid, url in c.execute("SELECT manga_id, chapter_id, image_url FROM chapter_images ORDER BY chapter_id, page_no"):
        imgs_by_ch.setdefault((mid, cid), []).append(url)
    for mid, cid, curl, vol, cnum, title, lang, pages in c.execute(
        "SELECT manga_id, chapter_id, chapter_url, volume, chapter_number, title, language, pages FROM chapters"
    ):
        imgs = imgs_by_ch.get((mid, cid), [])
        ch_data.setdefault(mid, []).append({
            "md_id": cid,
            "chapter_url": curl or "",
            "volume": vol or "No Vol",
            "chapter": cnum or "0",
            "title": title or "",
            "language": lang or "en",
            "pages": int(pages or len(imgs) or 0),
            "image_urls": imgs,
        })
    c.close()
    logging.info("Loaded local verified index: AL=%d MAL=%d manga_with_chapters=%d", len(by_al), len(by_mal), len(ch_data))
    return by_al, by_mal, ch_data


async def fetch_mangadex_verified(session, pool, title, mal_id, al_id, max_img_chaps, stop_event):
    """STRICT exact al/mal link match on MangaDex — NEVER guesses candidates[0]!"""
    if not title:
        return "", []
    s_url = (
        f"https://api.mangadex.org/manga?title={quote(title, safe='')}"
        f"&limit=10&order[relevance]=desc"
    )
    sj = await pool.get_json(session, s_url, stop_event)
    matched_md = None
    for cand in (sj or {}).get("data") or []:
        links = ((cand.get("attributes") or {}).get("links") or {})
        if al_id and str(links.get("al")) == str(al_id):
            matched_md = cand["id"]
            break
        if mal_id and str(links.get("mal")) == str(mal_id):
            matched_md = cand["id"]
            break
    if not matched_md:
        return "", []

    f_url = (
        f"https://api.mangadex.org/manga/{matched_md}/feed"
        f"?translatedLanguage[]=en&order[volume]=asc&order[chapter]=asc&limit=500&offset=0"
    )
    fj = await pool.get_json(session, f_url, stop_event)
    batch = (fj or {}).get("data") or []
    dedup = {}
    for ch in batch:
        a = ch.get("attributes") or {}
        vol = str(a.get("volume") or "No Vol")
        cnum = str(a.get("chapter") or "0")
        key = f"{vol}::{cnum}"
        pages = int(a.get("pages") or 0)
        if key not in dedup or pages > dedup[key]["pages"]:
            dedup[key] = {
                "md_id": ch["id"],
                "chapter_url": f"https://mangadex.org/chapter/{ch['id']}",
                "volume": vol,
                "chapter": cnum,
                "title": a.get("title") or "",
                "language": "en",
                "pages": pages,
                "image_urls": [],
            }

    def sort_key(c):
        try:
            v = float(c["volume"])
        except ValueError:
            v = 9999.0
        try:
            ch_n = float(c["chapter"])
        except ValueError:
            ch_n = 0.0
        return (v if v else 9999.0, ch_n)

    chapters = sorted(dedup.values(), key=sort_key)
    targets = chapters if (not max_img_chaps or max_img_chaps <= 0) else chapters[:max_img_chaps]
    for c in targets:
        if stop_event.is_set():
            break
        ah = await pool.get_json(session, f"https://api.mangadex.org/at-home/server/{c['md_id']}", stop_event, retries=2)
        if not ah:
            continue
        base = ah.get("baseUrl") or ""
        ch_obj = ah.get("chapter") or {}
        h = ch_obj.get("hash") or ""
        files = ch_obj.get("data") or []
        if base and h and files:
            c["image_urls"] = [f"{base}/data/{h}/{fn}" for fn in files]
            c["pages"] = len(c["image_urls"])
    return matched_md, chapters


async def run(args):
    stop_event = asyncio.Event()
    signal.signal(signal.SIGINT, lambda *_: stop_event.set())

    by_al, by_mal, local_ch = load_local_verified(args.final_db)
    pool = ProxyPool(DEFAULT_PROXIES, rps_each=args.proxy_rps, proxy_key=args.proxy_key)

    out_db = sqlite3.connect(str(args.out_db), timeout=30)
    out_db.execute("PRAGMA journal_mode=WAL")
    out_db.execute("PRAGMA synchronous=NORMAL")
    out_db.executescript(OUT_SCHEMA)
    out_db.commit()

    already = {str(r[0]) for r in out_db.execute("SELECT aniworks_id FROM aniworks_full WHERE chapters_with_images > 0")}

    src = sqlite3.connect(f"file:{args.aniworks_db.as_posix()}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    rows = [
        dict(r) for r in src.execute(
            "SELECT id, title, url, poster, banner, has_real_banner, mal_id, anilist_id, type, status, year, description "
            "FROM manga ORDER BY CAST(id AS INTEGER)"
        )
        if str(r["id"]) not in already
    ]
    src.close()

    if args.limit > 0:
        rows = rows[: args.limit]
    logging.info("To enrich: %d AniWorks titles (already enriched with images: %d)", len(rows), len(already))

    local_hits = 0
    proxy_hits = 0
    img_urls_saved = 0
    done = 0
    t0 = time.monotonic()

    connector = aiohttp.TCPConnector(limit=max(32, args.workers * 4), ttl_dns_cache=300)
    sem = asyncio.Semaphore(args.workers)

    async with aiohttp.ClientSession(connector=connector) as session:
        async def work(r):
            nonlocal local_hits, proxy_hits, img_urls_saved, done
            async with sem:
                if stop_event.is_set():
                    return
                aw_id = str(r["id"])
                al_id = r["anilist_id"]
                mal_id = r["mal_id"]
                md_id = ""
                chapters = []
                source_ch = ""

                # 1) Instant FREE local verified lookup first (zero API calls, zero mixing!)
                hit = None
                if al_id and int(al_id) in by_al:
                    hit = by_al[int(al_id)]
                elif mal_id and int(mal_id) in by_mal:
                    hit = by_mal[int(mal_id)]

                if hit and hit[0] in local_ch:
                    md_id = hit[1]
                    chapters = local_ch[hit[0]]
                    source_ch = "local_verified"
                    local_hits += 1

                    # Optionally top up missing chapter image URLs via P1-P5 proxies
                    if args.fetch_missing_images and not any(c.get("image_urls") for c in chapters):
                        targets = chapters if args.max_img_chaps <= 0 else chapters[: args.max_img_chaps]
                        for c in targets:
                            if stop_event.is_set():
                                break
                            ah = await pool.get_json(
                                session, f"https://api.mangadex.org/at-home/server/{c['md_id']}", stop_event, retries=2
                            )
                            if ah and ah.get("baseUrl") and (ah.get("chapter") or {}).get("hash"):
                                base = ah["baseUrl"]
                                h = ah["chapter"]["hash"]
                                files = ah["chapter"].get("data") or []
                                if files:
                                    c["image_urls"] = [f"{base}/data/{h}/{fn}" for fn in files]
                                    c["pages"] = len(c["image_urls"])
                        if any(c.get("image_urls") for c in chapters):
                            source_ch = "local+mangadex_proxy"
                            proxy_hits += 1
                elif not args.local_only:
                    # 2) Strict exact al/mal lookup via 5 Cloudflare Worker proxies
                    md_id, chapters = await fetch_mangadex_verified(
                        session, pool, r["title"], mal_id, al_id, args.max_img_chaps, stop_event
                    )
                    if chapters:
                        source_ch = "mangadex_proxy"
                        proxy_hits += 1

                ch_w_img = sum(1 for c in chapters if c.get("image_urls"))
                i_cnt = sum(len(c.get("image_urls") or []) for c in chapters)
                img_urls_saved += i_cnt

                out_db.execute(
                    """INSERT OR REPLACE INTO aniworks_full VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        aw_id, r["title"], r["url"], r["poster"], r["banner"], r["has_real_banner"],
                        mal_id, al_id, md_id, r["type"], r["status"], r["year"], r["description"],
                        len(chapters), ch_w_img, i_cnt,
                        json.dumps(chapters, ensure_ascii=False), source_ch, datetime.now().isoformat(),
                    ),
                )
                done += 1
                if done % 50 == 0 or done == len(rows):
                    out_db.commit()
                    elapsed = max(0.001, time.monotonic() - t0)
                    logging.info(
                        "%d/%d | local=%d proxy=%d | img_urls=%d | %.0f RPM",
                        done, len(rows), local_hits, proxy_hits, img_urls_saved, done / (elapsed / 60),
                    )

        for i in range(0, len(rows), 200):
            if stop_event.is_set():
                break
            await asyncio.gather(*(work(r) for r in rows[i:i + 200]))
            out_db.commit()

    out_db.commit()
    if args.export_csv:
        with open(args.export_csv, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, quoting=csv.QUOTE_ALL)
            w.writerow([
                "AniWorks_ID", "Title", "AniWorks_URL", "Poster_URL", "Banner_URL", "Has_Real_Banner",
                "MAL_ID", "AniList_ID", "MangaDex_ID", "Type", "Status", "Year",
                "Chapters_Count", "Chapters_With_Images", "Image_URL_Count", "Chapter_Source", "Chapters_JSON",
            ])
            for r in out_db.execute(
                "SELECT aniworks_id, title, aniworks_url, poster_url, banner_url, has_real_banner, "
                "mal_id, anilist_id, mangadex_id, type, status, year, chapter_count, "
                "chapters_with_images, image_url_count, source_chapters, chapters_json "
                "FROM aniworks_full ORDER BY CAST(aniworks_id AS INTEGER)"
            ):
                w.writerow(list(r))
        logging.info("Exported CSV: %s", args.export_csv)

    out_db.close()
    logging.info("Done! Total processed=%d | local=%d | proxy=%d | img_urls=%d", done, local_hits, proxy_hits, img_urls_saved)


def main():
    p = argparse.ArgumentParser(description="Enrich AniWorks with REAL chapter image URLs (local verified + P1-P5 proxies)")
    p.add_argument("--aniworks-db", type=Path, required=True)
    p.add_argument("--final-db", type=Path, default=INPUT_DIR / "FINAL_MANGA_DATASET" / "manga_master_final.db")
    p.add_argument("--out-db", type=Path, required=True)
    p.add_argument("--export-csv", type=Path, default=None)
    p.add_argument("--workers", type=int, default=10)
    p.add_argument("--proxy-rps", type=float, default=3.5)
    p.add_argument("--proxy-key", default="")
    p.add_argument("--max-img-chaps", type=int, default=3, help="0 = ALL chapters per manga")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--local-only", action="store_true", help="Instant local match only (no API calls)")
    p.add_argument("--fetch-missing-images", action="store_true", help="Also fetch missing images for local-matched chapters")
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
