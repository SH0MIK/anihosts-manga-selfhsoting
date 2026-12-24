#!/usr/bin/env python3
"""
MANGADEX MISSING CHAPTER-LIST BACKFILL (v1.0)
Fills EN chapter lists + volume groupings for titles in catalog_master.db that
ALREADY have a verified non-colliding `mangadex_id` BUT currently have 0 saved chapters!

Saves into dedicated resumable SQLite WAL patch DB:
  scratch/mangadex_chapters_patch.db
(Zero lock contention with kuroiru_master.db; rebuild_unified_catalog.py merges it
automatically on every auto-sync cycle with strict zero-mixing verification!)
"""

import argparse
import collections
import json
import logging
import math
import signal
import sqlite3
import threading
import time
from pathlib import Path

import httpx

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import config  # noqa: E402

SCRATCH = config.DATA_DIR
MASTER_DB = config.CATALOG_DB
PATCH_DB = config.MD_CH_PATCH_DB


class PatchDB:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=NORMAL")
        self.con.execute("""
            CREATE TABLE IF NOT EXISTS manga_chapters (
                mangadex_id TEXT PRIMARY KEY,
                manga_id TEXT,
                chapter_count INTEGER DEFAULT 0,
                chapters_json TEXT DEFAULT '[]',
                status TEXT DEFAULT 'ok',
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        self.con.commit()

    def done_ids(self):
        return {r[0] for r in self.con.execute("SELECT mangadex_id FROM manga_chapters").fetchall()}

    def save(self, mdx_id: str, manga_id: str, chaps: list[dict], status: str = "ok"):
        self.con.execute(
            """
            INSERT INTO manga_chapters(mangadex_id, manga_id, chapter_count, chapters_json, status, updated_at)
            VALUES(?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(mangadex_id) DO UPDATE SET
                chapter_count=excluded.chapter_count,
                chapters_json=excluded.chapters_json,
                status=excluded.status,
                updated_at=CURRENT_TIMESTAMP
            """,
            (mdx_id, manga_id, len(chaps), json.dumps(chaps, ensure_ascii=False), status),
        )
        self.con.commit()

    def close(self):
        self.con.close()


def load_queue(master_db: Path, done_ids: set[str], max_chapters: int = 250):
    atsu_by_manga = {}
    atsu_p = SCRATCH / "atsu.db"
    mdot_pop = {}
    mdot_p = SCRATCH / "mangadot.db"
    if mdot_p.exists():
        try:
            dc = sqlite3.connect(f"file:{mdot_p.as_posix()}?mode=ro", uri=True, timeout=10)
            for mid, raw in dc.execute("SELECT id, metadata FROM manga WHERE status='completed'"):
                try:
                    j = json.loads(raw or "{}")
                except Exception:
                    continue
                is_pop = 1 if j.get("is_popular") else 0
                is_hot = 1 if j.get("is_hot") else 0
                rc = int(j.get("rating_count") or 0)
                if is_pop or is_hot or rc:
                    mdot_pop[str(mid)] = (is_pop, is_hot, rc)
            dc.close()
        except Exception:
            pass

    mc = sqlite3.connect(f"file:{master_db.as_posix()}?mode=ro", uri=True, timeout=30)
    dup_md = {
        r[0] for r in mc.execute(
            "SELECT mangadex_id FROM mappings WHERE mangadex_id IS NOT NULL AND mangadex_id!='' GROUP BY mangadex_id HAVING COUNT(*)>1"
        ).fetchall()
    }
    mal_map = {r[0]: r[1] for r in mc.execute("SELECT mal_id, manga_id FROM mappings WHERE mal_id IS NOT NULL AND mal_id!=''").fetchall()}
    al_map = {r[0]: r[1] for r in mc.execute("SELECT anilist_id, manga_id FROM mappings WHERE anilist_id IS NOT NULL AND anilist_id!=''").fetchall()}
    rows = mc.execute("""
        SELECT mp.mangadex_id, t.manga_id, t.title, t.has_real_wide_banner, t.score,
               t.year, t.source_count, t.total_chapters, mp.mangadot_id
        FROM mappings mp
        JOIN titles t ON t.manga_id = mp.manga_id
        WHERE mp.mangadex_id IS NOT NULL AND mp.mangadex_id != ''
          AND t.saved_chapters = 0
          AND (COALESCE(t.total_chapters, 0) = 0 OR t.total_chapters <= ?)
          AND length(mp.mangadex_id) = 36
          AND mp.mangadex_id LIKE '%-%-%-%-%'
    """, (max_chapters,)).fetchall()
    mc.close()

    if atsu_p.exists():
        try:
            ac = sqlite3.connect(f"file:{atsu_p.as_posix()}?mode=ro", uri=True, timeout=10)
            for mal_id, al_id, views in ac.execute("SELECT mal_id, anilist_id, COALESCE(views, 0) FROM manga WHERE views > 0"):
                mid = al_map.get(al_id) if al_id else None
                if not mid and mal_id:
                    mid = mal_map.get(mal_id)
                if mid and views > atsu_by_manga.get(mid, 0):
                    atsu_by_manga[mid] = int(views)
            ac.close()
        except Exception:
            pass

    seen = set()
    scored = []
    for mdx, mid, title, has_wb, score_v, year_v, src_cnt, tot_ch, mdot_id in rows:
        if mdx in done_ids or mdx in dup_md or mdx in seen:
            continue
        seen.add(mdx)
        pr = 0.0
        msig = mdot_pop.get(str(mdot_id)) if mdot_id else None
        if msig:
            is_pop, is_hot, rc = msig
            pr += (60.0 if is_pop else 0.0) + (40.0 if is_hot else 0.0) + min(35.0, math.log10(rc + 1) * 8.0)
        views = atsu_by_manga.get(mid, 0)
        if views > 0:
            pr += min(50.0, math.log10(views + 1) * 9.0)
        try:
            sc = float(score_v or 0)
            if sc > 0:
                pr += min(60.0, sc * 0.6)
        except Exception:
            pass
        try:
            yr = int(str(year_v or "")[:4]) if year_v else 0
            pr += 30.0 if yr >= 2024 else (22.0 if yr >= 2021 else (12.0 if yr >= 2017 else 0.0))
        except Exception:
            pass
        if has_wb:
            pr += 25.0
        pr += min(35.0, int(src_cnt or 0) * 5.0)
        scored.append((pr, mdx, mid, title, has_wb, score_v))

    scored.sort(key=lambda x: -x[0])
    if scored:
        top5 = " | ".join(f"{x[3][:24]} (p={x[0]:.0f}, wb={x[4]})" for x in scored[:5])
        logging.info("Top 5 priority missing-ch manga: %s", top5)
    return [(x[1], x[2], x[3], x[4], x[5]) for x in scored]


def fetch_feed(client: httpx.Client, mdx_id: str, stop: threading.Event, max_pages: int = 8) -> tuple[list[dict], str]:
    by_ch_key = {}
    offset = 0
    for _ in range(max_pages):
        if stop.is_set():
            return [], "stopped"
        url = (
            f"https://api.mangadex.org/manga/{mdx_id}/feed"
            f"?translatedLanguage[]=en&limit=500&offset={offset}"
            f"&contentRating[]=safe&contentRating[]=suggestive&contentRating[]=erotica"
            f"&order[chapter]=asc&includes[]=scanlation_group"
        )
        r = client.get(url)
        if r.status_code == 429:
            wait_s = max(5.0, float(r.headers.get("Retry-After", 12)))
            logging.warning("HTTP 429 -> sleep %.1fs", wait_s)
            if stop.wait(wait_s):
                return [], "stopped"
            r = client.get(url)
        if r.status_code in (404, 410):
            return [], f"http_{r.status_code}"
        if r.status_code != 200:
            return [], f"http_{r.status_code}"
        j = r.json()
        items = j.get("data") or []
        for it in items:
            cid = it.get("id") or ""
            attr = it.get("attributes") or {}
            pages = int(attr.get("pages") or 0)
            ext_url = attr.get("externalUrl") or ""
            # Skip pure empty external links with 0 pages (e.g. paid links w/o readable pages)
            if pages <= 0 and ext_url:
                continue
            ch_num = str(attr.get("chapter") or "0")
            vol = str(attr.get("volume") or "No Vol")
            group = ""
            for rel in (it.get("relationships") or []):
                if rel.get("type") == "scanlation_group":
                    group = (rel.get("attributes") or {}).get("name") or ""
                    if group:
                        break
            rec = {
                "md_id": cid,
                "chapter_url": f"https://mangadex.org/chapter/{cid}",
                "volume": vol,
                "chapter": ch_num,
                "title": str(attr.get("title") or ""),
                "language": "en",
                "pages": pages,
                "scanlation_group": group,
                "published_at": str(attr.get("publishAt") or attr.get("createdAt") or ""),
                "image_urls": [],
            }
            # Deduplicate per chapter number keeping highest page count
            prev = by_ch_key.get(ch_num)
            if prev is None or pages > prev["pages"]:
                by_ch_key[ch_num] = rec
        total = int(j.get("total") or 0)
        offset += 500
        if not items or offset >= total:
            break
        if stop.wait(0.3):
            break
    chaps = list(by_ch_key.values())
    return chaps, ("ok" if chaps else "empty")


def main():
    p = argparse.ArgumentParser(description="Backfill missing MangaDex EN chapter lists")
    p.add_argument("--delay", type=float, default=0.35, help="Seconds between manga feed requests")
    p.add_argument("--max-chapters", type=int, default=250, help="Skip mega-long manga exceeding N chapters (storage cap)")
    p.add_argument("--limit", type=int, default=0, help="Max manga to process (0=all)")
    p.add_argument("--timeout", type=float, default=20.0)
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())

    pdb = PatchDB(PATCH_DB)
    done = pdb.done_ids()
    queue = load_queue(MASTER_DB, done, max_chapters=args.max_chapters)
    if args.limit > 0:
        queue = queue[:args.limit]
    logging.info("Missing-ch queue ready: %d unique non-colliding mangadex_ids | already done=%d", len(queue), len(done))

    if not queue:
        pdb.close()
        return

    client = httpx.Client(
        timeout=httpx.Timeout(args.timeout),
        headers={"User-Agent": "UnifiedMangaCatalog/2.0", "Accept": "application/json"},
        follow_redirects=True,
    )

    t0 = time.monotonic()
    with_ch = empty = fail = total_ch = 0
    try:
        for i, (mdx_id, mid, title, has_wb, score) in enumerate(queue, 1):
            if stop.is_set():
                break
            try:
                chaps, st = fetch_feed(client, mdx_id, stop)
                if st == "stopped":
                    break
                pdb.save(mdx_id, mid, chaps, status=st)
                if chaps:
                    with_ch += 1
                    total_ch += len(chaps)
                elif st.startswith("http_") and st not in ("http_404", "http_410"):
                    fail += 1
                else:
                    empty += 1
            except Exception as exc:
                fail += 1
                logging.warning("ERR %s (%s): %s", mdx_id, title[:30], exc)
                stop.wait(1.5)

            if i % 50 == 0 or i == len(queue):
                rpm = i / max(0.01, (time.monotonic() - t0) / 60.0)
                logging.info(
                    "CH %d/%d | w/ch=%d empty=%d fail=%d | +EN_ch=%d | %.1f RPM | last=%s (wb=%d)",
                    i, len(queue), with_ch, empty, fail, total_ch, rpm, title[:28], has_wb,
                )
            if stop.wait(args.delay):
                break
    finally:
        client.close()
        pdb.close()
    logging.info("Finished: with_ch=%d empty=%d fail=%d total_ch=%d", with_ch, empty, fail, total_ch)


if __name__ == "__main__":
    main()
