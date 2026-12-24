#!/usr/bin/env python3
"""MangaDot public metadata extractor (single-file CLI, SQLite WAL resumable)."""

import argparse
import json
import logging
import random
import re
import signal
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

import httpx


BASE = "https://mangadot.net"
DEFAULT_DB = Path("data/mangadot.db")

SITEMAPS = [
    "/sitemaps/titles-1.xml",
    "/sitemaps/titles-2.xml",
    "/sitemaps/titles-3.xml",
    "/sitemaps/titles-18-1.xml",
    "/sitemaps/titles-18-2.xml",
    "/sitemaps/titles-18-3.xml",
]


# ============================================================
# Svelte/devalue decoder
# ============================================================

def decode_svelte(raw):
    if isinstance(raw, dict):
        return raw

    cache = {}

    def resolve(value):
        if value == -5:
            return None
        if value == -1:
            return float("nan")
        if value == -2:
            return float("inf")
        if value == -3:
            return float("-inf")
        if value == -4:
            return -0.0

        if isinstance(value, bool) or not isinstance(value, int):
            return value

        if value in cache:
            return cache[value]

        if value < 0 or value >= len(raw):
            return value

        node = raw[value]

        if isinstance(node, list):
            result = []
            cache[value] = result
            result.extend(resolve(item) for item in node)
            return result

        if isinstance(node, dict):
            result = {}
            cache[value] = result

            for key, val in node.items():
                if re.fullmatch(r"_\d+", key):
                    actual_key = resolve(int(key[1:]))
                    result[str(actual_key)] = resolve(val)
                else:
                    result[key] = resolve(val)

            return result

        return node

    return resolve(0)


def extract_manga(response, expected_id):
    # Handle SvelteKit NDJSON multi-line .data responses cleanly
    text = response.text.strip()
    first_line = next((ln for ln in text.splitlines() if ln.strip()), "")
    if not first_line:
        raise ValueError("Empty response body")
    decoded = decode_svelte(json.loads(first_line))

    try:
        manga = decoded["pages/MangaDetailPage"]["data"]["mangaData"]["manga"]
    except (KeyError, TypeError) as exc:
        raise ValueError("Manga metadata path not found") from exc

    if not isinstance(manga, dict):
        raise ValueError("Manga metadata is not a dictionary")

    try:
        actual_id = int(manga.get("id", -1))
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid manga ID in metadata") from exc

    if actual_id != expected_id:
        raise ValueError(
            f"Manga ID mismatch: expected {expected_id}, got {actual_id}"
        )

    return manga


# ============================================================
# SQLite database
# ============================================================

class Database:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

        self.lock = threading.Lock()
        self.con = sqlite3.connect(
            self.path,
            check_same_thread=False,
            timeout=30,
        )

        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=NORMAL")
        self.con.execute("PRAGMA busy_timeout=30000")

        self.con.executescript(
            """
            CREATE TABLE IF NOT EXISTS manga (
                id INTEGER PRIMARY KEY,
                title TEXT,
                metadata TEXT,
                status TEXT DEFAULT 'pending',
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS failures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                manga_id INTEGER,
                stage TEXT,
                error TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        self.con.commit()

    def save_manga(self, manga):
        payload = json.dumps(manga, ensure_ascii=False)
        title = str(manga.get("title") or manga.get("name") or "")

        with self.lock:
            self.con.execute(
                """
                INSERT INTO manga(id, title, metadata, status)
                VALUES(?, ?, ?, 'completed')
                ON CONFLICT(id) DO UPDATE SET
                    title=excluded.title,
                    metadata=excluded.metadata,
                    status='completed',
                    updated_at=CURRENT_TIMESTAMP
                """,
                (int(manga["id"]), title, payload),
            )
            self.con.commit()

    def completed_ids(self):
        with self.lock:
            rows = self.con.execute(
                "SELECT id FROM manga WHERE status='completed'"
            ).fetchall()
            return {row[0] for row in rows}

    def failure(self, manga_id, stage, error):
        with self.lock:
            self.con.execute(
                """
                INSERT INTO failures(manga_id, stage, error)
                VALUES(?, ?, ?)
                """,
                (manga_id, stage, str(error)[:2000]),
            )
            self.con.commit()

    def count(self):
        with self.lock:
            return self.con.execute(
                "SELECT COUNT(*) FROM manga"
            ).fetchone()[0]

    def export_json(self, path):
        with self.lock:
            rows = self.con.execute(
                "SELECT id, title, metadata FROM manga ORDER BY id"
            ).fetchall()

        data = []
        for manga_id, title, raw_metadata in rows:
            try:
                metadata = json.loads(raw_metadata) if raw_metadata else None
            except (TypeError, json.JSONDecodeError):
                metadata = {"raw": raw_metadata}
            data.append({"id": manga_id, "title": title, "metadata": metadata})

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(path)

    def close(self):
        with self.lock:
            self.con.close()


# ============================================================
# HTTP crawler: rate limiting, retries, backoff
# ============================================================

class Crawler:
    def __init__(self, workers, delay, retries, timeout, stop_event):
        self.delay = delay
        self.retries = retries
        self.stop = stop_event

        self.rate_lock = threading.Lock()
        self.last_request = 0.0

        self.client = httpx.Client(
            base_url=BASE,
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Accept": "*/*",
            },
            limits=httpx.Limits(
                max_connections=workers,
                max_keepalive_connections=workers,
            ),
        )

    def rate_limit(self):
        with self.rate_lock:
            if self.stop.is_set():
                raise RuntimeError("Stopped")

            wait_for = self.delay - (time.monotonic() - self.last_request)
            if wait_for > 0 and self.stop.wait(wait_for):
                raise RuntimeError("Stopped")
            self.last_request = time.monotonic()

    def get(self, url):
        last_error = "unknown error"

        for attempt in range(self.retries + 1):
            if self.stop.is_set():
                raise RuntimeError("Stopped")

            response = None
            try:
                self.rate_limit()
                response = self.client.get(url)

                if response.headers.get("cf-mitigated", "").lower() == "challenge":
                    self.stop.set()
                    raise RuntimeError(f"Cloudflare challenge encountered on {url}; stopping cleanly.")

                if response.status_code == 429 or response.status_code >= 500:
                    last_error = RuntimeError(f"HTTP {response.status_code}")
                else:
                    response.raise_for_status()
                    return response

            except httpx.HTTPStatusError:
                raise
            except httpx.RequestError as exc:
                last_error = exc

            if attempt >= self.retries:
                break

            delay = min(2 ** attempt, 15) + random.uniform(0, 0.5)
            if response is not None:
                try:
                    delay = max(delay, float(response.headers.get("Retry-After", 0)))
                except (TypeError, ValueError):
                    pass

            logging.warning(
                "Retry %d/%d %s: %s",
                attempt + 1, self.retries, url, last_error,
            )
            if self.stop.wait(delay):
                raise RuntimeError("Stopped")

        raise RuntimeError(f"Request failed after retries: {url}: {last_error}")

    def close(self):
        self.client.close()


# ============================================================
# Discovery and processing
# ============================================================

def discover(crawler, include_18=False):
    ids = set()
    sitemaps = SITEMAPS if include_18 else [s for s in SITEMAPS if "-18-" not in s]

    for sitemap in sitemaps:
        if crawler.stop.is_set():
            break

        try:
            response = crawler.get(sitemap)
            root = ET.fromstring(response.content)
        except Exception as exc:
            logging.warning("Sitemap %s failed: %s", sitemap, exc)
            continue

        for node in root.iter():
            if not isinstance(node.tag, str):
                continue
            if node.tag.rsplit("}", 1)[-1] != "loc":
                continue

            location = (node.text or "").strip()
            match = re.search(r"/manga/(\d+)/?(?:$|[?#])", location)
            if match:
                ids.add(int(match.group(1)))

        logging.info("%s completed; discovered IDs=%d", sitemap, len(ids))

    return sorted(ids)


def process_one(crawler, db, manga_id):
    if crawler.stop.is_set():
        return None

    try:
        response = crawler.get(f"/manga/{manga_id}.data")
        manga = extract_manga(response, manga_id)
        db.save_manga(manga)
        logging.debug("Saved %s: %s", manga_id, manga.get("title") or "")
        return manga
    except Exception as exc:
        if not crawler.stop.is_set():
            db.failure(manga_id, "metadata", exc)
            logging.error("FAILED %s: %s", manga_id, exc)
        return None


def run_queue(crawler, db, queue, initial_done, total, workers):
    attempted = 0
    succeeded = 0
    failed = 0
    max_inflight = workers * 2

    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = {}
        next_index = 0

        while True:
            while (
                not crawler.stop.is_set()
                and next_index < len(queue)
                and len(pending) < max_inflight
            ):
                manga_id = queue[next_index]
                next_index += 1
                future = pool.submit(process_one, crawler, db, manga_id)
                pending[future] = manga_id

            if not pending:
                break

            done, _ = wait(
                list(pending),
                return_when=FIRST_COMPLETED,
                timeout=0.5,
            )

            for future in done:
                manga_id = pending.pop(future)
                attempted += 1
                try:
                    manga = future.result()
                except Exception as exc:
                    failed += 1
                    logging.error("Worker error %s: %s", manga_id, exc)
                else:
                    if manga is not None:
                        succeeded += 1
                    elif not crawler.stop.is_set():
                        failed += 1

                done_count = initial_done + attempted
                saved = db.count()
                percentage = done_count / total if total else 0
                print(
                    f"\rProcessed {done_count:,}/{total:,} | "
                    f"Saved {saved:,} | {percentage:.2%}",
                    end="",
                    flush=True,
                )

    print()
    logging.info(
        "Queue ended: attempted=%d succeeded=%d failed=%d",
        attempted, succeeded, failed,
    )
    return succeeded, failed


# ============================================================
# CLI
# ============================================================

def parse_args():
    parser = argparse.ArgumentParser(description="MangaDot public metadata extractor")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--delay", type=float, default=0.8)
    parser.add_argument("--retries", type=int, default=4)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--include-18", action="store_true", help="Include 18+ sitemaps")
    parser.add_argument("--retry-failed", action="store_true", help="Retry IDs from DB failures table without fetching sitemaps")
    parser.add_argument("--id-range", nargs=2, type=int, metavar=("START", "END"), default=None, help="Crawl numeric manga ID range directly without sitemaps")
    parser.add_argument("--export", type=Path, default=None)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    if not 1 <= args.workers <= 8:
        parser.error("--workers must be between 1 and 8")
    if args.delay < 0.1:
        parser.error("--delay must be at least 0.1 seconds")
    if not 0 <= args.retries <= 10:
        parser.error("--retries must be between 0 and 10")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if args.limit < 0:
        parser.error("--limit cannot be negative")
    return args


def main():
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )

    stop_event = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop_event.set())

    db = None
    crawler = None
    try:
        db = Database(args.db)
        crawler = Crawler(
            workers=args.workers,
            delay=args.delay,
            retries=args.retries,
            timeout=args.timeout,
            stop_event=stop_event,
        )

        completed = db.completed_ids()
        if args.retry_failed:
            with db.lock:
                fail_rows = db.con.execute(
                    "SELECT DISTINCT manga_id FROM failures WHERE manga_id IS NOT NULL ORDER BY manga_id"
                ).fetchall()
            ids = [int(r[0]) for r in fail_rows if int(r[0]) not in completed]
            logging.info("Loaded %d distinct failed IDs (skipping sitemaps)", len(ids))
        elif args.id_range:
            s_id, e_id = args.id_range
            ids = [i for i in range(s_id, e_id + 1)]
            logging.info("Using ID range %d..%d (%d IDs, skipping sitemaps)", s_id, e_id, len(ids))
        else:
            logging.info("Discovering catalogue...")
            ids = discover(crawler, include_18=args.include_18)
            if not ids:
                if stop_event.is_set():
                    return 130
                logging.error("No manga IDs discovered. Check sitemap/response.")
                return 1

        remaining = [item for item in ids if item not in completed]
        initial_done = len(ids) - len(remaining)
        if args.limit:
            remaining = remaining[: args.limit]
        total = initial_done + len(remaining)

        logging.info(
            "Discovered=%d existing=%d remaining=%d",
            len(ids), initial_done, len(remaining),
        )

        failed = 0
        if remaining:
            _, failed = run_queue(
                crawler=crawler, db=db, queue=remaining,
                initial_done=initial_done, total=total, workers=args.workers,
            )
        else:
            logging.info("All discovered IDs already completed.")

        if args.export:
            db.export_json(args.export)
            logging.info("JSON export saved: %s", args.export)

        logging.info("Database=%s | saved=%d", db.path, db.count())
        if stop_event.is_set():
            logging.warning("Stopped by user.")
            return 130
        return 1 if failed else 0

    except KeyboardInterrupt:
        stop_event.set()
        return 130
    except Exception as exc:
        logging.exception("Fatal error: %s", exc)
        return 1
    finally:
        if crawler is not None:
            crawler.close()
        if db is not None:
            db.close()


if __name__ == "__main__":
    raise SystemExit(main())
