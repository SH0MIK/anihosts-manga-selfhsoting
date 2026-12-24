#!/usr/bin/env python3
"""
MANGADOT CHAPTER LISTS EXTRACTOR (Phase 2)
Reads completed MangaDot IDs from scratch/mangadot.db and calls the open JSON API:
  GET https://mangadot.net/api/manga/{id}/chapters/list
Saves deduplicated English chapters (best scanlator upload w/ highest page_count per chapter_number)
including real volume_number into scratch/mangadot_chapters.db.

NOTE: Image file bytes on mangadot.net/chapters/*.webp return HTTP 403 cf='challenge',
      so chapters are explicitly tagged cf_gated_bytes=1 (metadata/volume/chapter coverage only).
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

BASE = "https://mangadot.net"
DEFAULT_MANGADOT_DB = config.MANGADOT_DB
DEFAULT_OUT_DB = config.MANGADOT_CH_DB

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Origin": BASE,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS manga_ch_status (
    mangadot_id INTEGER PRIMARY KEY,
    total_uploads INTEGER DEFAULT 0,
    en_unique_chapters INTEGER DEFAULT 0,
    volume_count INTEGER DEFAULT 0,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS chapters (
    mangadot_id INTEGER NOT NULL,
    chapter_id TEXT NOT NULL,
    volume TEXT,
    chapter_number TEXT NOT NULL,
    title TEXT,
    language TEXT,
    pages INTEGER DEFAULT 0,
    scanlator TEXT,
    published_at TEXT,
    cf_gated_bytes INTEGER DEFAULT 1,
    PRIMARY KEY (mangadot_id, chapter_number)
);
CREATE INDEX IF NOT EXISTS idx_mdch_id ON chapters(mangadot_id);
"""


class DB:
    def __init__(self, path: Path):
        self.lock = threading.Lock()
        self.con = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=NORMAL")
        self.con.executescript(SCHEMA)
        self.con.commit()

    def done_ids(self):
        with self.lock:
            return {r[0] for r in self.con.execute("SELECT mangadot_id FROM manga_ch_status")}

    def save(self, mid: int, total_up: int, ch_rows: list[tuple], vol_cnt: int):
        with self.lock:
            if ch_rows:
                self.con.executemany(
                    "INSERT OR REPLACE INTO chapters VALUES (?,?,?,?,?,?,?,?,?,?)", ch_rows
                )
            self.con.execute(
                "INSERT OR REPLACE INTO manga_ch_status VALUES (?,?,?,?,CURRENT_TIMESTAMP)",
                (mid, total_up, len(ch_rows), vol_cnt),
            )
            self.con.commit()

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

    def get_chapters(self, mid: int):
        url = f"{BASE}/api/manga/{mid}/chapters/list"
        for att in range(self.retries + 1):
            if self.stop.is_set():
                raise RuntimeError("stopped")
            with self.rlock:
                w = self.delay - (time.monotonic() - self.last)
                if w > 0 and self.stop.wait(w):
                    raise RuntimeError("stopped")
                self.last = time.monotonic()
            try:
                r = self.http.get(url, headers={"Referer": f"{BASE}/manga/{mid}"})
                if r.status_code == 403 and "challenge" in (r.headers.get("cf-mitigated", "").lower()):
                    self.stop.set()
                    raise RuntimeError("Cloudflare challenge hit on MangaDot API; stopping cleanly.")
                if r.status_code == 404:
                    return []
                if r.status_code == 429 or r.status_code >= 500:
                    if self.stop.wait(min(2 ** att, 15) + random.uniform(0.1, 0.5)):
                        raise RuntimeError("stopped")
                    continue
                r.raise_for_status()
                data = r.json()
                return data if isinstance(data, list) else []
            except httpx.HTTPStatusError:
                raise
            except Exception:
                if att < self.retries:
                    self.stop.wait(min(2 ** att, 10))
        return None

    def close(self):
        self.http.close()


def fetch_one(cli: Client, mid: int):
    raw = cli.get_chapters(mid)
    if raw is None:
        return None
    # Deduplicate English uploads: keep upload with highest page_count per chapter_number
    best = {}
    vols = set()
    for ch in raw:
        lang = str(ch.get("language") or "en").lower()
        if lang != "en":
            continue
        cn = str(ch.get("chapter_number") if ch.get("chapter_number") is not None else "0")
        pg = int(ch.get("page_count") or 0)
        vol = str(ch.get("volume_number")) if ch.get("volume_number") not in (None, "") else "No Vol"
        if vol != "No Vol":
            vols.add(vol)
        prev = best.get(cn)
        if prev is None or pg > prev[6]:
            best[cn] = (
                mid,
                str(ch.get("id") or ""),
                vol,
                cn,
                str(ch.get("chapter_title") or ""),
                lang,
                pg,
                str(ch.get("group_name") or ch.get("scanlator_name") or ""),
                str(ch.get("date_added") or ""),
                1,
            )
    return (mid, len(raw), list(best.values()), len(vols))


def main():
    p = argparse.ArgumentParser(description="MangaDot open chapter-list extractor")
    p.add_argument("--source-db", type=Path, default=DEFAULT_MANGADOT_DB)
    p.add_argument("--db", type=Path, default=DEFAULT_OUT_DB)
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--delay", type=float, default=0.35)
    p.add_argument("--retries", type=int, default=3)
    p.add_argument("--limit", type=int, default=0)
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    src = sqlite3.connect(f"file:{args.source_db.as_posix()}?mode=ro", uri=True)
    all_ids = [r[0] for r in src.execute("SELECT id FROM manga WHERE status='completed' ORDER BY id")]
    src.close()

    db = DB(args.db)
    done = db.done_ids()
    todo = [x for x in all_ids if x not in done]
    if args.limit > 0:
        todo = todo[:args.limit]
    logging.info("Source=%d | Done=%d | Remaining=%d", len(all_ids), len(done), len(todo))
    if not todo:
        db.close()
        return 0

    cli = Client(args.workers, args.delay, args.retries, stop)
    t0 = time.monotonic()
    ok = fail = tot_ch = 0
    try:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            pending = {}
            idx = 0
            while True:
                while not stop.is_set() and idx < len(todo) and len(pending) < args.workers * 2:
                    mid = todo[idx]
                    idx += 1
                    pending[pool.submit(fetch_one, cli, mid)] = mid
                if not pending:
                    break
                finished, _ = wait(list(pending), return_when=FIRST_COMPLETED, timeout=0.5)
                for fut in finished:
                    mid = pending.pop(fut)
                    try:
                        res = fut.result()
                        if res:
                            m_id, up, rows, vc = res
                            db.save(m_id, up, rows, vc)
                            ok += 1
                            tot_ch += len(rows)
                            if ok % 25 == 0 or ok <= 5:
                                rpm = int(ok / max(0.01, (time.monotonic() - t0) / 60))
                                logging.info("Saved %d/%d | Fail %d | %d RPM | EN ch total=%d (last #%d: %d ch, %d vols)", ok, len(todo), fail, rpm, tot_ch, m_id, len(rows), vc)
                        else:
                            fail += 1
                    except Exception as exc:
                        if not stop.is_set():
                            fail += 1
                            if fail <= 10 or fail % 25 == 0:
                                logging.warning("FAIL #%d: %s", mid, exc)
        logging.info("MangaDot chapters done! Saved=%d | Failed=%d | EN chapters=%d", ok, fail, tot_ch)
        return 0
    finally:
        cli.close()
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
