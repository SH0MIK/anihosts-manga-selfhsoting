#!/usr/bin/env python3
"""
MANGADEX GOLD IMAGE BACKFILL (v1.0)
Fetches verified full-quality chapter image URLs from MangaDex's official public API:
  GET https://api.mangadex.org/at-home/server/{chapter_id}
Saves into a dedicated, resumable SQLite WAL patch DB:
  scratch/mangadex_images_patch.db
(Zero lock contention with kuroiru_master.db; rebuild_unified_catalog.py merges it
automatically on every auto-sync cycle with full zero-mixing hash verification!)

Priority order:
  1. SILVER_COMPLETE + Real Wide Banner (1,337 prime GOLD_READY candidates!) — smallest first
  2. All remaining SILVER_COMPLETE titles — smallest first
  3. PARTIAL_GAPS titles w/ real wide banner
"""

import argparse
import json
import logging
import math
import signal
import sqlite3
import sys
import threading
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import config  # noqa: E402

SCRATCH = config.DATA_DIR
MASTER_DB = config.CATALOG_DB
PATCH_DB = config.MD_IMG_PATCH_DB


class PatchDB:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=NORMAL")
        self.con.execute("""
            CREATE TABLE IF NOT EXISTS chapter_images (
                chapter_id TEXT PRIMARY KEY,
                manga_id TEXT,
                image_count INTEGER DEFAULT 0,
                image_urls_json TEXT DEFAULT '[]',
                status TEXT DEFAULT 'ok',
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        self.con.execute("CREATE INDEX IF NOT EXISTS idx_mip_manga ON chapter_images(manga_id)")
        self.con.commit()

    def done_ids(self):
        return {r[0] for r in self.con.execute("SELECT chapter_id FROM chapter_images").fetchall()}

    def save(self, chapter_id: str, manga_id: str, urls: list[str], status: str = "ok"):
        self.con.execute(
            """
            INSERT INTO chapter_images(chapter_id, manga_id, image_count, image_urls_json, status, updated_at)
            VALUES(?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(chapter_id) DO UPDATE SET
                image_count=excluded.image_count,
                image_urls_json=excluded.image_urls_json,
                status=excluded.status,
                updated_at=CURRENT_TIMESTAMP
            """,
            (chapter_id, manga_id, len(urls), json.dumps(urls), status),
        )
        self.con.commit()

    def close(self):
        self.con.close()


def load_popularity_signals():
    """Load real views/popularity/hot/rating_count signals from atsu.db & mangadot.db."""
    atsu_views = {}
    atsu_p = SCRATCH / "atsu.db"
    if atsu_p.exists():
        try:
            ac = sqlite3.connect(f"file:{atsu_p.as_posix()}?mode=ro", uri=True, timeout=10)
            for aid, views in ac.execute("SELECT id, COALESCE(views, 0) FROM manga WHERE views > 0"):
                atsu_views[str(aid)] = int(views)
            ac.close()
        except Exception as exc:
            logging.warning("Warn: atsu popularity load failed: %s", exc)

    mdot_pop = {}
    mdot_p = SCRATCH / "mangadot.db"
    if mdot_p.exists():
        try:
            mc = sqlite3.connect(f"file:{mdot_p.as_posix()}?mode=ro", uri=True, timeout=10)
            for mid, raw in mc.execute("SELECT id, metadata FROM manga WHERE status='completed'"):
                try:
                    j = json.loads(raw or "{}")
                except Exception:
                    continue
                is_pop = 1 if j.get("is_popular") else 0
                is_hot = 1 if j.get("is_hot") else 0
                rc = int(j.get("rating_count") or 0)
                cc = int(j.get("comment_count") or 0)
                if is_pop or is_hot or rc or cc:
                    mdot_pop[str(mid)] = (is_pop, is_hot, rc, cc)
            mc.close()
        except Exception as exc:
            logging.warning("Warn: mangadot popularity load failed: %s", exc)
    return atsu_views, mdot_pop


def compute_priority(score_v, year_v, has_wb, src_cnt, saved_ch, views, mdot_sig):
    p = 0.0
    if mdot_sig:
        is_pop, is_hot, rc, cc = mdot_sig
        if is_pop:
            p += 60.0
        if is_hot:
            p += 40.0
        if rc > 0:
            p += min(35.0, math.log10(rc + 1) * 8.0)
        if cc > 0:
            p += min(10.0, math.log10(cc + 1) * 3.0)
    if views > 0:
        p += min(50.0, math.log10(views + 1) * 9.0)
    try:
        sc = float(score_v or 0)
        if sc > 0:
            p += min(60.0, sc * 0.6)
    except Exception:
        pass
    try:
        yr = int(str(year_v or "")[:4]) if year_v else 0
        if yr >= 2024:
            p += 30.0
        elif yr >= 2021:
            p += 22.0
        elif yr >= 2017:
            p += 12.0
    except Exception:
        pass
    if has_wb:
        p += 25.0
    p += min(35.0, int(src_cnt or 0) * 5.0)
    # Slight efficiency bonus for smaller complete titles (more finished titles per GB!)
    if saved_ch <= 50:
        p += 5.0
    elif saved_ch <= 120:
        p += 2.0
    return p


def load_queue(master_db: Path, done_ids: set[str], include_partial: bool = False, max_chapters: int = 250):
    atsu_views, mdot_pop = load_popularity_signals()
    mc = sqlite3.connect(f"file:{master_db.as_posix()}?mode=ro", uri=True, timeout=30)
    tier_filter = "('SILVER_COMPLETE','PARTIAL_GAPS')" if include_partial else "('SILVER_COMPLETE')"
    rows = mc.execute(f"""
        SELECT c.chapter_id, c.manga_id, t.title, t.has_real_wide_banner, cc.catalog_tier,
               t.saved_chapters, t.score, t.year, t.source_count,
               mp.mangadot_id, t.sources
        FROM chapters c
        JOIN chapter_completeness cc ON cc.manga_id = c.manga_id
        JOIN titles t ON t.manga_id = c.manga_id
        LEFT JOIN mappings mp ON mp.manga_id = c.manga_id
        WHERE c.source = 'mangadex'
          AND c.has_images = 0
          AND cc.catalog_tier IN {tier_filter}
          AND t.saved_chapters BETWEEN 1 AND ?
          AND length(c.chapter_id) = 36
          AND c.chapter_id LIKE '%-%-%-%-%'
    """, (max_chapters,)).fetchall()
    mc.close()

    # Optional: load atsu_id -> manga_id map via atsu.db MAL/AL IDs
    atsu_by_manga = {}
    atsu_p = SCRATCH / "atsu.db"
    if atsu_p.exists() and atsu_views:
        try:
            mc2 = sqlite3.connect(f"file:{master_db.as_posix()}?mode=ro", uri=True, timeout=10)
            mal_map = {r[0]: r[1] for r in mc2.execute("SELECT mal_id, manga_id FROM mappings WHERE mal_id IS NOT NULL AND mal_id!=''").fetchall()}
            al_map = {r[0]: r[1] for r in mc2.execute("SELECT anilist_id, manga_id FROM mappings WHERE anilist_id IS NOT NULL AND anilist_id!=''").fetchall()}
            mc2.close()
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

    prio_cache = {}
    filtered = []
    for cid, mid, title, has_wb, tier, saved_ch, score_v, year_v, src_cnt, mdot_id, srcs in rows:
        if cid in done_ids:
            continue
        if mid not in prio_cache:
            tier_bonus = 1000.0 if tier == "SILVER_COMPLETE" else 0.0
            views = atsu_by_manga.get(mid, 0)
            msig = mdot_pop.get(str(mdot_id)) if mdot_id else None
            prio_cache[mid] = tier_bonus + compute_priority(score_v, year_v, has_wb, src_cnt, saved_ch, views, msig)
        filtered.append((prio_cache[mid], cid, mid, title, has_wb, tier, saved_ch))

    # Sort highest popularity/rating/latest/views FIRST (tie-break by manga_id so each title finishes cleanly!)
    filtered.sort(key=lambda x: (-x[0], x[2], x[1]))
    top_preview = []
    seen_p = set()
    for pr, _cid, mid, title, has_wb, tier, saved_ch in filtered:
        if mid in seen_p:
            continue
        seen_p.add(mid)
        top_preview.append(f"{title[:26]} (p={pr:.0f}, {saved_ch}ch, wb={has_wb})")
        if len(top_preview) >= 5:
            break
    if top_preview:
        logging.info("Top 5 priority titles: %s", " | ".join(top_preview))
    return [(x[1], x[2], x[3], x[4], x[5], x[6]) for x in filtered]


def main():
    p = argparse.ArgumentParser(description="Backfill MangaDex chapter image URLs (GOLD_READY first)")
    p.add_argument("--delay", type=float, default=1.55, help="Seconds between at-home requests (~38 RPM safe limit)")
    p.add_argument("--max-chapters", type=int, default=250, help="Skip mega-long manga exceeding N chapters (storage cap)")
    p.add_argument("--limit", type=int, default=0, help="Max chapters to fetch (0=all)")
    p.add_argument("--include-partial", action="store_true", help="Also backfill PARTIAL_GAPS after SILVER_COMPLETE")
    p.add_argument("--timeout", type=float, default=20.0)
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())

    pdb = PatchDB(PATCH_DB)
    done = pdb.done_ids()
    queue = load_queue(MASTER_DB, done, include_partial=args.include_partial, max_chapters=args.max_chapters)
    if args.limit > 0:
        queue = queue[:args.limit]

    gold_cands = len({r[1] for r in queue if r[4] == "SILVER_COMPLETE" and r[3] == 1})
    silver_cands = len({r[1] for r in queue if r[4] == "SILVER_COMPLETE"})
    logging.info(
        "Queue ready: %d chapters across %d SILVER manga (%d prime GOLD bannered candidates) | already patched=%d",
        len(queue), silver_cands, gold_cands, len(done),
    )

    if not queue:
        pdb.close()
        return

    client = httpx.Client(
        timeout=httpx.Timeout(args.timeout),
        headers={"User-Agent": "UnifiedMangaCatalog/2.0", "Accept": "application/json"},
        follow_redirects=True,
    )

    t0 = time.monotonic()
    ok = empty = fail = total_urls = 0
    try:
        for i, (cid, mid, title, has_wb, tier, saved_ch) in enumerate(queue, 1):
            if stop.is_set():
                break
            url = f"https://api.mangadex.org/at-home/server/{cid}"
            try:
                r = client.get(url)
                if r.status_code == 429:
                    wait_s = max(5.0, float(r.headers.get("Retry-After", 15)))
                    logging.warning("HTTP 429 -> sleeping %.1fs", wait_s)
                    if stop.wait(wait_s):
                        break
                    r = client.get(url)
                if r.status_code in (404, 410):
                    pdb.save(cid, mid, [], status=f"http_{r.status_code}")
                    empty += 1
                    continue
                if r.status_code != 200:
                    fail += 1
                    logging.warning("HTTP %s on %s (%s)", r.status_code, cid, title[:30])
                    stop.wait(2.0)
                    continue
                data = r.json()
                base = (data.get("baseUrl") or "").rstrip("/")
                ch = data.get("chapter") or {}
                ch_hash = ch.get("hash") or ""
                files = ch.get("data") or ch.get("dataSaver") or []
                mode = "data" if ch.get("data") else "data-saver"
                urls = [f"{base}/{mode}/{ch_hash}/{fn}" for fn in files] if (base and ch_hash and files) else []
                pdb.save(cid, mid, urls, status="ok" if urls else "empty")
                if urls:
                    ok += 1
                    total_urls += len(urls)
                else:
                    empty += 1
                # Respect remaining header proactively
                rem = r.headers.get("X-RateLimit-Remaining")
                if rem is not None and rem.isdigit() and int(rem) <= 2:
                    ra = r.headers.get("X-RateLimit-Retry-After")
                    extra = 4.0
                    if ra and ra.isdigit():
                        extra = max(1.0, min(30.0, int(ra) - time.time() + 1.0))
                    stop.wait(extra)
            except Exception as exc:
                fail += 1
                logging.warning("ERR %s (%s): %s", cid, title[:30], exc)
                stop.wait(2.0)

            if i % 25 == 0 or i == len(queue):
                rpm = i / max(0.01, (time.monotonic() - t0) / 60.0)
                logging.info(
                    "IMG %d/%d | OK=%d empty=%d fail=%d | URLs=%d | %.1f RPM | last=%s (%s, %dch, wb=%d)",
                    i, len(queue), ok, empty, fail, total_urls, rpm, title[:28], tier, saved_ch, has_wb,
                )
            if stop.wait(args.delay):
                break
    finally:
        client.close()
        pdb.close()
    logging.info("Finished: ok=%d empty=%d fail=%d total_urls=%d", ok, empty, fail, total_urls)


if __name__ == "__main__":
    main()
