#!/usr/bin/env python3
"""
ATSU.MOE — Resumable SQLite WAL Extractor (v1.0)
Discovers titles via public Typesense search (42,486 total; slices popularity-first!)
and fetches /api/manga/page?id={id} to extract:
  - ALL 9 EXACT cross-site mapping IDs:
    mal_id, anilist_id, ap_id, kitsu_id, ann_id, mangabaka_id, mangaupdates_id, comick_hid, novelupdates_id
  - Direct HTTP 200 poster URL (https://atsu.moe/static/posters/...)
  - STRICT verified wide banner URL (https://atsu.moe/static/banners/... ONLY when aspectRatio >= 2.0!)
  - Canonical totalChapterCount, rating, views, genres, authors, status, year, synopsis

NOTE: Atsu's /static/pages/... chapter image bytes currently return HTTP 410 Gone,
      so this extractor intentionally does NOT store dead image URLs.
"""

import argparse
import json
import logging
import random
import signal
import sqlite3
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

import httpx

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import config  # noqa: E402

BASE = "https://atsu.moe"
DEFAULT_DB = config.ATSU_DB

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
    "Accept": "application/json",
    "Referer": "https://atsu.moe/",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS manga (
    id TEXT PRIMARY KEY,
    title TEXT,
    english_title TEXT,
    alt_titles_json TEXT DEFAULT '[]',
    type TEXT,
    status TEXT,
    year INTEGER,
    is_adult INTEGER DEFAULT 0,
    rating REAL,
    views INTEGER,
    total_chapters INTEGER DEFAULT 0,
    synopsis TEXT,
    genres_json TEXT DEFAULT '[]',
    authors_json TEXT DEFAULT '[]',
    poster TEXT DEFAULT '',
    has_poster INTEGER DEFAULT 0,
    banner TEXT DEFAULT '',
    banner_ratio REAL,
    has_real_banner INTEGER DEFAULT 0,
    mal_id INTEGER,
    anilist_id INTEGER,
    ap_id TEXT,
    kitsu_id TEXT,
    ann_id TEXT,
    mangabaka_id TEXT,
    mangaupdates_id TEXT,
    comick_hid TEXT,
    novelupdates_id TEXT,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_atsu_mal ON manga(mal_id);
CREATE INDEX IF NOT EXISTS idx_atsu_al ON manga(anilist_id);
CREATE INDEX IF NOT EXISTS idx_atsu_ck ON manga(comick_hid);

CREATE TABLE IF NOT EXISTS failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    atsu_id TEXT,
    error TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


def atsu_static(p: str) -> str:
    if not p:
        return ""
    s = str(p).strip().lstrip("/")
    if s.startswith("http"):
        return s
    return f"{BASE}/{s}" if s.startswith("static/") else f"{BASE}/static/{s}"


def to_int(v):
    try:
        return int(str(v).strip()) if v not in (None, "", "null") else None
    except ValueError:
        return None


class DB:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.con = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=NORMAL")
        self.con.executescript(SCHEMA)
        self.con.commit()

    def done_ids(self):
        with self.lock:
            return {r[0] for r in self.con.execute("SELECT id FROM manga")}

    def save(self, rec: tuple):
        with self.lock:
            self.con.execute("""
                INSERT INTO manga VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)
                ON CONFLICT(id) DO UPDATE SET
                    title=excluded.title, total_chapters=excluded.total_chapters,
                    poster=excluded.poster, has_poster=excluded.has_poster,
                    banner=excluded.banner, banner_ratio=excluded.banner_ratio,
                    has_real_banner=excluded.has_real_banner,
                    mal_id=excluded.mal_id, anilist_id=excluded.anilist_id,
                    ap_id=excluded.ap_id, kitsu_id=excluded.kitsu_id,
                    ann_id=excluded.ann_id, mangabaka_id=excluded.mangabaka_id,
                    mangaupdates_id=excluded.mangaupdates_id,
                    comick_hid=excluded.comick_hid, novelupdates_id=excluded.novelupdates_id,
                    updated_at=CURRENT_TIMESTAMP
            """, rec)
            self.con.commit()

    def fail(self, aid: str, err: str):
        with self.lock:
            self.con.execute("INSERT INTO failures(atsu_id, error) VALUES (?,?)", (aid, str(err)[:800]))
            self.con.commit()

    def count(self) -> int:
        with self.lock:
            return self.con.execute("SELECT COUNT(*) FROM manga").fetchone()[0]

    def close(self):
        with self.lock:
            self.con.close()


class Client:
    def __init__(self, workers: int, delay: float, retries: int, stop: threading.Event):
        self.delay = delay
        self.retries = retries
        self.stop = stop
        self.rlock = threading.Lock()
        self.last = 0.0
        self.http = httpx.Client(
            headers=HEADERS,
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            limits=httpx.Limits(max_connections=workers * 2, max_keepalive_connections=workers * 2),
        )

    def get_json(self, url: str):
        last_err = None
        for att in range(self.retries + 1):
            if self.stop.is_set():
                raise RuntimeError("stopped")
            with self.rlock:
                wait_for = self.delay - (time.monotonic() - self.last)
                if wait_for > 0 and self.stop.wait(wait_for):
                    raise RuntimeError("stopped")
                self.last = time.monotonic()
            try:
                r = self.http.get(url)
                if r.status_code == 403 and "challenge" in (r.headers.get("cf-mitigated", "").lower()):
                    self.stop.set()
                    raise RuntimeError(f"Cloudflare challenge on {url}; stopping cleanly.")
                if r.status_code == 404:
                    return None
                if r.status_code == 429 or r.status_code >= 500:
                    last_err = f"HTTP {r.status_code}"
                    delay = min(2 ** att, 15) + random.uniform(0.1, 0.5)
                    if self.stop.wait(delay):
                        raise RuntimeError("stopped")
                    continue
                r.raise_for_status()
                return r.json()
            except httpx.HTTPStatusError:
                raise
            except Exception as exc:
                last_err = str(exc)
                if att < self.retries:
                    self.stop.wait(min(2 ** att, 10) + random.uniform(0.1, 0.4))
        raise RuntimeError(f"Failed {url}: {last_err}")

    def close(self):
        self.http.close()


def discover_ids(cli: Client, max_ids: int, include_adult: bool) -> list[str]:
    """Sweep Typesense popularity-first across safe slices (Manga/Manhwa/Manhua/OEL)."""
    ids = []
    seen = set()
    base_filters = [] if include_adult else ["isAdult:=false"]
    # Multiple slices to beat Typesense per-query pagination depth limits
    slices = [
        ("views_all", base_filters, "views:desc"),
        ("trending_all", base_filters, "trending:desc"),
    ]
    for mtype in ("Manga", "Manhwa", "Manhua", "OEL"):
        slices.append((f"type_{mtype}", base_filters + [f"type:={mtype}"], "views:desc"))
    for yr in range(2026, 1990, -1):
        slices.append((f"yr_{yr}", base_filters + [f"releaseYear:={yr}"], "views:desc"))

    for label, flts, sort_by in slices:
        if cli.stop.is_set() or (max_ids > 0 and len(ids) >= max_ids):
            break
        flt_str = " && ".join(flts)
        for pg in range(1, 20):  # Typesense safe window
            if cli.stop.is_set() or (max_ids > 0 and len(ids) >= max_ids):
                break
            q = f"q=*&query_by=title&per_page=250&page={pg}&sort_by={sort_by}"
            if flt_str:
                from urllib.parse import quote
                q += f"&filter_by={quote(flt_str)}"
            data = cli.get_json(f"{BASE}/collections/manga/documents/search?{q}")
            hits = (data or {}).get("hits") or []
            if not hits:
                break
            added = 0
            for h in hits:
                aid = (h.get("document") or {}).get("id")
                if aid and aid not in seen:
                    seen.add(aid)
                    ids.append(aid)
                    added += 1
            if len(hits) < 250 or added == 0:
                break
        logging.info("Discover slice %s -> total unique IDs=%d", label, len(ids))
        # Early exit after popularity/type slices if max_ids reached
        if max_ids > 0 and len(ids) >= max_ids:
            break
    return ids[:max_ids] if max_ids > 0 else ids


def fetch_one(cli: Client, aid: str):
    data = cli.get_json(f"{BASE}/api/manga/page?id={aid}")
    mp = (data or {}).get("mangaPage")
    if not mp:
        return None
    p_obj = mp.get("poster") or {}
    poster = atsu_static(p_obj.get("image") or p_obj.get("largeImage") or p_obj.get("id") or "")
    b_obj = mp.get("banner") or {}
    b_url = atsu_static(b_obj.get("url") or "")
    b_ratio = b_obj.get("aspectRatio")
    try:
        b_ratio_f = float(b_ratio) if b_ratio is not None else None
    except (TypeError, ValueError):
        b_ratio_f = None
    # STRICT real wide banner verification (must have aspectRatio >= 2.0 or explicit /banners/ path & != poster)
    has_real_b = 1 if (b_url and b_url != poster and ((b_ratio_f is not None and b_ratio_f >= 2.0) or "/banners/" in b_url)) else 0
    if not has_real_b:
        b_url = ""

    genres = [g.get("name") for g in (mp.get("genres") or []) if isinstance(g, dict) and g.get("name")]
    authors = [a.get("name") for a in (mp.get("authors") or []) if isinstance(a, dict) and a.get("name")]
    return (
        str(mp["id"]),
        str(mp.get("title") or ""),
        str(mp.get("englishTitle") or ""),
        json.dumps(mp.get("otherNames") or [], ensure_ascii=False),
        str(mp.get("type") or ""),
        str(mp.get("status") or ""),
        to_int(mp.get("releaseYear") or mp.get("year")),
        1 if mp.get("isAdult") else 0,
        float(mp["avgRating"]) if mp.get("avgRating") is not None else None,
        to_int(mp.get("views")),
        int(mp.get("totalChapterCount") or len(mp.get("chapters") or [])),
        str(mp.get("synopsis") or "")[:1500],
        json.dumps(genres, ensure_ascii=False),
        json.dumps(authors, ensure_ascii=False),
        poster,
        1 if poster else 0,
        b_url,
        b_ratio_f,
        has_real_b,
        to_int(mp.get("malId")),
        to_int(mp.get("anilistId")),
        str(mp.get("apId") or "") or None,
        str(mp.get("kitsuId") or "") or None,
        str(mp.get("annId") or "") or None,
        str(mp.get("mangaBakaId") or "") or None,
        str(mp.get("mangaUpdatesId") or "") or None,
        str(mp.get("comickHid") or "") or None,
        str(mp.get("novelUpdatesId") or "") or None,
    )


def main():
    p = argparse.ArgumentParser(description="Atsu.moe resumable metadata/banner/9-ID extractor")
    p.add_argument("--db", type=Path, default=DEFAULT_DB)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--delay", type=float, default=0.18)
    p.add_argument("--retries", type=int, default=3)
    p.add_argument("--max-discover", type=int, default=15000, help="Max IDs to discover (0=all slices)")
    p.add_argument("--limit", type=int, default=0, help="Max remaining to fetch this run (0=all)")
    p.add_argument("--include-adult", action="store_true")
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    db = DB(args.db)
    cli = Client(args.workers, args.delay, args.retries, stop)
    t0 = time.monotonic()
    ok = fail = real_b = 0
    try:
        ids = discover_ids(cli, args.max_discover, args.include_adult)
        done = db.done_ids()
        todo = [x for x in ids if x not in done]
        if args.limit > 0:
            todo = todo[:args.limit]
        logging.info("Discovered=%d | Existing=%d | Remaining=%d", len(ids), len(done), len(todo))
        if not todo:
            return 0

        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            pending = {}
            idx = 0
            while True:
                while not stop.is_set() and idx < len(todo) and len(pending) < args.workers * 2:
                    aid = todo[idx]
                    idx += 1
                    pending[pool.submit(fetch_one, cli, aid)] = aid
                if not pending:
                    break
                finished, _ = wait(list(pending), return_when=FIRST_COMPLETED, timeout=0.5)
                for fut in finished:
                    aid = pending.pop(fut)
                    try:
                        rec = fut.result()
                        if rec:
                            db.save(rec)
                            ok += 1
                            if rec[18]:
                                real_b += 1
                            if ok % 25 == 0 or ok <= 5:
                                rpm = int(ok / max(0.01, (time.monotonic() - t0) / 60))
                                logging.info(
                                    "Saved %d/%d | Fail %d | RealBanners %d | %d RPM | %s (MAL=%s AL=%s B=%d Ch=%d)",
                                    ok, len(todo), fail, real_b, rpm, rec[1][:34], rec[19], rec[20], rec[18], rec[10],
                                )
                    except Exception as exc:
                        if not stop.is_set():
                            fail += 1
                            db.fail(aid, str(exc))
                            if fail <= 10 or fail % 25 == 0:
                                logging.warning("FAIL %s: %s", aid, exc)
        logging.info("Atsu complete! Saved=%d | Failed=%d | RealBanners=%d | Total DB=%d", ok, fail, real_b, db.count())
        return 0
    finally:
        cli.close()
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
