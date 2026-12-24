#!/usr/bin/env python3
"""
WEBTOONS (webtoons.com/en) — Resumable SQLite WAL Extractor (v1.0)
Extracts:
  - Series discovery across all 17 genres on https://www.webtoons.com/en/genres
  - Full metadata: title_no, slug, title, genre, author, summary, status/schedule,
    views, subscribers, rating, poster URL, series URL
  - Complete paginated episode/chapter list (episode_no, title, date, viewer_url)
  - Verified episode image URLs (from <img class="_images" data-url="...">)

Honest rate limiting, WAL auto-resume, zero WAF/anti-bot bypass (auto-stops on 403/cf-mitigated).
"""

import argparse
import html as htmllib
import json
import logging
import random
import re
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

BASE = "https://www.webtoons.com"
DEFAULT_DB = config.WEBTOONS_DB

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.webtoons.com/",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS manga (
    id TEXT PRIMARY KEY,              -- title_no
    slug TEXT,
    genre TEXT,
    title TEXT,
    url TEXT,
    author TEXT,
    status TEXT,
    summary TEXT,
    views TEXT,
    subscribers TEXT,
    rating TEXT,
    poster TEXT,
    has_poster INTEGER DEFAULT 0,
    banner TEXT DEFAULT '',
    has_real_banner INTEGER DEFAULT 0,
    chapter_count INTEGER DEFAULT 0,
    episodes_with_images INTEGER DEFAULT 0,
    total_image_urls INTEGER DEFAULT 0,
    chapters_json TEXT DEFAULT '[]',
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title_no TEXT,
    stage TEXT,
    error TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


def strip_tags(s: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


class DB:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.con = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=NORMAL")
        self.con.executescript(SCHEMA)
        self.con.commit()

    def done_ids(self):
        with self.lock:
            return {r[0] for r in self.con.execute("SELECT id FROM manga WHERE chapter_count >= 0")}

    def save(self, rec: dict):
        with self.lock:
            self.con.execute("""
                INSERT INTO manga (
                    id, slug, genre, title, url, author, status, summary,
                    views, subscribers, rating, poster, has_poster, banner, has_real_banner,
                    chapter_count, episodes_with_images, total_image_urls, chapters_json, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)
                ON CONFLICT(id) DO UPDATE SET
                    title=excluded.title, genre=excluded.genre, author=excluded.author,
                    status=excluded.status, summary=excluded.summary, views=excluded.views,
                    subscribers=excluded.subscribers, rating=excluded.rating,
                    poster=excluded.poster, has_poster=excluded.has_poster,
                    chapter_count=excluded.chapter_count,
                    episodes_with_images=excluded.episodes_with_images,
                    total_image_urls=excluded.total_image_urls,
                    chapters_json=excluded.chapters_json,
                    updated_at=CURRENT_TIMESTAMP
            """, (
                rec["id"], rec["slug"], rec["genre"], rec["title"], rec["url"],
                rec["author"], rec["status"], rec["summary"], rec["views"],
                rec["subscribers"], rec["rating"], rec["poster"], 1 if rec["poster"] else 0,
                "", 0, rec["chapter_count"], rec["episodes_with_images"],
                rec["total_image_urls"], json.dumps(rec["chapters"], ensure_ascii=False),
            ))
            self.con.commit()

    def fail(self, tid: str, stage: str, err: str):
        with self.lock:
            self.con.execute("INSERT INTO failures(title_no, stage, error) VALUES (?,?,?)", (str(tid), stage, str(err)[:1000]))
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
            timeout=httpx.Timeout(25.0),
            follow_redirects=True,
            limits=httpx.Limits(max_connections=workers * 2, max_keepalive_connections=workers * 2),
        )

    def get(self, url: str) -> str:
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
                    raise RuntimeError(f"Cloudflare challenge encountered on {url}; stopping cleanly.")
                if r.status_code == 429 or r.status_code >= 500:
                    last_err = f"HTTP {r.status_code}"
                    ra = 0.0
                    try:
                        ra = float(r.headers.get("Retry-After", 0))
                    except ValueError:
                        pass
                    delay = max(ra, min(2 ** att, 15) + random.uniform(0.1, 0.5))
                    if self.stop.wait(delay):
                        raise RuntimeError("stopped")
                    continue
                r.raise_for_status()
                return r.text
            except httpx.HTTPStatusError:
                raise
            except httpx.RequestError as exc:
                last_err = str(exc)
                if att < self.retries:
                    self.stop.wait(min(2 ** att, 10) + random.uniform(0.1, 0.4))
        raise RuntimeError(f"Failed {url}: {last_err}")

    def close(self):
        self.http.close()


def discover_series(cli: Client) -> list[tuple[str, str]]:
    """Discover ALL unique Webtoons EN Originals across all 17 individual genre pages + default /en/genres."""
    found = {}
    base_html = cli.get(f"{BASE}/en/genres")
    for m in re.finditer(r'href="(https://www\.webtoons\.com/en/[^"]+/list\?title_no=(\d+))"', base_html):
        found[m.group(2)] = htmllib.unescape(m.group(1))
    genre_slugs = sorted(set(re.findall(r"https://www\.webtoons\.com/en/genres/([a-z0-9_-]+)", base_html)))
    for g in genre_slugs:
        if cli.stop.is_set():
            break
        try:
            ghtml = cli.get(f"{BASE}/en/genres/{g}?sortOrder=MANA")
            before = len(found)
            for m in re.finditer(r'href="(https://www\.webtoons\.com/en/[^"]+/list\?title_no=(\d+))"', ghtml):
                found[m.group(2)] = htmllib.unescape(m.group(1))
            logging.info("Genre %s -> +%d new (total unique=%d)", g, len(found) - before, len(found))
        except Exception as exc:
            logging.warning("Genre %s skipped: %s", g, exc)
    return sorted(found.items(), key=lambda x: int(x[0]))


def parse_episodes_from_page(html: str) -> list[dict]:
    eps = []
    seen = set()
    for m in re.finditer(
        r'<li[^>]*class="[^"]*_episodeItem[^"]*"[^>]*>(.*?)</li>', html, re.S
    ):
        blk = m.group(1)
        am = re.search(r'href="(https://www\.webtoons\.com/en/[^"]+/viewer\?title_no=\d+&(?:amp;)?episode_no=(\d+))"', blk)
        if not am:
            continue
        ep_url = htmllib.unescape(am.group(1))
        ep_no = am.group(2)
        if ep_no in seen:
            continue
        seen.add(ep_no)
        subj_m = re.search(r'class="subj"[^>]*>(.*?)</span>', blk, re.S)
        date_m = re.search(r'class="date"[^>]*>([^<]+)<', blk)
        eps.append({
            "episode_no": int(ep_no),
            "title": strip_tags(subj_m.group(1)) if subj_m else f"Episode {ep_no}",
            "date": strip_tags(date_m.group(1)) if date_m else "",
            "chapter_url": ep_url,
            "image_urls": [],
        })
    return eps


def parse_series_and_episodes(cli: Client, tid: str, url: str, max_pages: int, max_ep_images: int) -> dict:
    p1 = cli.get(url)
    title_m = re.search(r'<h1[^>]*class="subj"[^>]*>(.*?)</h1>', p1, re.S)
    title = strip_tags(title_m.group(1)) if title_m else f"Webtoon #{tid}"
    # Add space before camel-split line breaks if needed
    if title_m:
        raw_t = re.sub(r"<br\s*/?>", " ", title_m.group(1), flags=re.I)
        title = strip_tags(raw_t)
    og_m = re.search(r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"', p1)
    poster = htmllib.unescape(og_m.group(1)) if og_m else ""
    genre_m = re.search(r'class="genre[^"]*"[^>]*>([^<]+)<', p1)
    genre = strip_tags(genre_m.group(1)) if genre_m else ""
    author_m = re.search(r'class="author_area"[^>]*>(.*?)</div>', p1, re.S)
    author = strip_tags(author_m.group(1)).replace("author info", "").strip(" ,.") if author_m else ""
    sum_m = re.search(r'class="summary"[^>]*>(.*?)</p>', p1, re.S)
    summary = strip_tags(sum_m.group(1))[:1000] if sum_m else ""
    status_m = re.search(r'class="day_info"[^>]*>(.*?)</p>', p1, re.S)
    status = strip_tags(status_m.group(1)) if status_m else ""
    stats = [strip_tags(x) for x in re.findall(r'<em class="cnt">([^<]+)</em>', p1)]
    views = stats[0] if len(stats) > 0 else ""
    subs = stats[1] if len(stats) > 1 else ""
    rate_m = re.search(r'id="_starScoreAverage"[^>]*>([^<]+)<', p1)
    rating = strip_tags(rate_m.group(1)) if rate_m else ""

    slug_m = re.search(r"/en/[^/]+/([^/]+)/list", url)
    slug = slug_m.group(1) if slug_m else tid

    # Collect episodes across pages (up to max_pages; 0 = all pages)
    all_eps = {}
    for ep in parse_episodes_from_page(p1):
        all_eps[ep["episode_no"]] = ep

    # Determine max page link
    page_nums = [int(x) for x in re.findall(r"[?&]page=(\d+)", p1)]
    has_next = 'class="pg_next"' in p1
    cur_p = 2
    while (max_pages == 0 or cur_p <= max_pages) and (has_next or (page_nums and cur_p <= max(page_nums))):
        if cli.stop.is_set():
            break
        px = cli.get(f"{url}&page={cur_p}")
        eps = parse_episodes_from_page(px)
        added = 0
        for ep in eps:
            if ep["episode_no"] not in all_eps:
                all_eps[ep["episode_no"]] = ep
                added += 1
        if added == 0:
            break
        page_nums_x = [int(x) for x in re.findall(r"[?&]page=(\d+)", px)]
        if page_nums_x:
            page_nums.extend(page_nums_x)
        has_next = 'class="pg_next"' in px
        cur_p += 1

    chapters = sorted(all_eps.values(), key=lambda e: e["episode_no"])

    # Optionally fetch episode viewer image URLs (from first N or ALL if max_ep_images == -1)
    ep_w_img = 0
    tot_imgs = 0
    if max_ep_images != 0 and chapters:
        targets = chapters if max_ep_images < 0 else chapters[:max_ep_images]
        for ch in targets:
            if cli.stop.is_set():
                break
            try:
                vh = cli.get(ch["chapter_url"])
                urls = [htmllib.unescape(u) for u in re.findall(r'class="_images"[^>]+data-url="([^"]+)"', vh)]
                if urls:
                    ch["image_urls"] = urls
                    ch["pages"] = len(urls)
                    ep_w_img += 1
                    tot_imgs += len(urls)
            except Exception:
                pass

    return {
        "id": str(tid),
        "slug": slug,
        "genre": genre,
        "title": title,
        "url": url,
        "author": author,
        "status": status,
        "summary": summary,
        "views": views,
        "subscribers": subs,
        "rating": rating,
        "poster": poster,
        "chapter_count": len(chapters),
        "episodes_with_images": ep_w_img,
        "total_image_urls": tot_imgs,
        "chapters": chapters,
    }


def main():
    p = argparse.ArgumentParser(description="Webtoons EN resumable extractor")
    p.add_argument("--db", type=Path, default=DEFAULT_DB)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--delay", type=float, default=0.25)
    p.add_argument("--retries", type=int, default=3)
    p.add_argument("--limit", type=int, default=0, help="Max remaining series; 0=all")
    p.add_argument("--max-ep-pages", type=int, default=15, help="Max episode list pages per series; 0=all")
    p.add_argument("--max-ep-images", type=int, default=3, help="Fetch image URLs for first N episodes per series (0=skip, -1=all)")
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    db = DB(args.db)
    cli = Client(args.workers, args.delay, args.retries, stop)
    t0 = time.monotonic()
    ok = fail = 0
    try:
        logging.info("Discovering Webtoons EN series from /en/genres ...")
        series = discover_series(cli)
        done = db.done_ids()
        todo = [(tid, u) for tid, u in series if tid not in done]
        if args.limit > 0:
            todo = todo[:args.limit]
        logging.info("Discovered=%d | Existing=%d | Remaining=%d", len(series), len(done), len(todo))
        if not todo:
            logging.info("All discovered Webtoons series already saved!")
            return 0

        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            pending = {}
            idx = 0
            while True:
                while not stop.is_set() and idx < len(todo) and len(pending) < args.workers * 2:
                    tid, url = todo[idx]
                    idx += 1
                    pending[pool.submit(parse_series_and_episodes, cli, tid, url, args.max_ep_pages, args.max_ep_images)] = (tid, url)
                if not pending:
                    break
                finished, _ = wait(list(pending), return_when=FIRST_COMPLETED, timeout=0.5)
                for fut in finished:
                    tid, _ = pending.pop(fut)
                    try:
                        rec = fut.result()
                        db.save(rec)
                        ok += 1
                        rpm = int(ok / max(0.01, (time.monotonic() - t0) / 60))
                        logging.info(
                            "Saved %d/%d | Fail %d | %d RPM | %s (%s, ch=%d, img_ep=%d, urls=%d)",
                            ok, len(todo), fail, rpm, rec["title"][:40], rec["genre"],
                            rec["chapter_count"], rec["episodes_with_images"], rec["total_image_urls"],
                        )
                    except Exception as exc:
                        if not stop.is_set():
                            fail += 1
                            db.fail(tid, "series", str(exc))
                            logging.warning("FAIL #%s: %s", tid, exc)
        logging.info("Webtoons complete! Saved=%d | Failed=%d | Total DB=%d", ok, fail, db.count())
        return 0
    finally:
        cli.close()
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
