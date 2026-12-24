#!/usr/bin/env python3
"""
MANGA PIPELINE — ek hi script, poora automation
================================================

Tum bas din me EK baar ye chalao:
    python3 manga_pipeline.py
Uske baad sab apne aap hota hai:

  1. SAARE SOURCES se pichle extractor runs ke titles.json padhta hai
     (Baetoon, LunarX, MangaFire, yaoi.me — aur aage jitne add karo).
  2. Har source ko COMMON SCHEMA me normalize karta hai.
  3. Poster + chapter images DOWNLOAD karta hai, WebP me convert karta hai
     (imgdb essentially-free transformations ke saath size ~85% kam).
  4. Images imgdb.xyz par BULK upload karta hai (stable vanity alias URLs
     ke saath, taaki URLs kabhi change na hon), manifest (SQLite) me har
     upload record karta hai — dobara run = sirf nayi images upload hongi.
  5. Title/chapter/image metadata Cloudflare D1 me UPSERT karta hai
     (SQL file bhi banti hai: pehle full load ke liye `wrangler d1 execute`).
  6. Agar API_WEBHOOK_URL set hai to tumhare Worker API ko sync ping bhejta
     hai (cache purge / revalidate ke liye). Warna skip.

Setup (sirf pehli baar):
  cp config.example.env .env   aur .env me apni keys daalo:
    IMGDB_API_KEY      imgdb partner key (imgdb.xyz/partner se — chat me mat daalna)
    CF_API_TOKEN / CF_ACCOUNT_ID / D1_DATABASE_ID   (D1 REST upsert ke liye)
    CF2_API_TOKEN / CF2_ACCOUNT_ID / D1_DATABASE_ID_2  (optional dusra Cloudflare
    account — free quota double karne ke liye. SOURCE_ACCOUNT_MAP se decide hota
    hai kaunsi source kis account me jayegi, e.g. SOURCE_ACCOUNT_MAP=yaoi=1,baetoon=1,mangafire=2,lunarx=2)
    API_WEBHOOK_URL    (optional) tumhare Worker ka revalidate endpoint
  pip install pillow requests     (dono aam taur par pehle se hote hain)

D1 SCHEMA MAPPING (sabse important):
  Neeche D1_SCHEMA dict me table/column mapping hai. Apni asal D1 tables se
  match karke edit karo (schema.example.sql ek ready-made example hai).
  Pehle `--dry-run` chala ke generated SQL check karo, phir asal run.

Usage:
  python3 manga_pipeline.py                      # daily sync (sab sources, nayi images hi)
  python3 manga_pipeline.py --dry-run            # kuch upload/write nahi — sirf plan + SQL preview
  python3 manga_pipeline.py --source yaoi,mangafire
  python3 manga_pipeline.py --limit-titles 5     # test run
  python3 manga_pipeline.py --chapter-mode latest   # sirf latest chapter ki images (default: JSON me jo hai wahi)
  python3 manga_pipeline.py --no-alias           # vanity alias URLs mat banao, native id URLs rakho
  python3 manga_pipeline.py --d1 sqlfile         # sirf .sql file banao (wrangler se lagao), REST nahi
  python3 manga_pipeline.py --d1 rest            # sirf Cloudflare REST API se upsert
  python3 manga_pipeline.py --d1 off             # D1 skip (sirf images upload)
"""

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

# --------------------------------------------------------------------------- #
# CONFIG — yahi section apne setup se match karke edit karna hai
# --------------------------------------------------------------------------- #
# Har source ka extractor output (titles.json) kahan hai. Env var <SOURCE>_JSON
# se override kar sakte ho, e.g. BAETOON_JSON=/abs/path/titles.json
SOURCE_FILES = {
    "baetoon":   "../baetoon-automation/output/titles.json",
    "lunarx":    "../lunarx-automation/output/titles.json",
    "mangafire": "../mangafire-automation/output/titles.json",
    "yaoi":      "../yaoi-automation/output/titles.json",
    # Naya source add karna hai? (1) yahan file path daalo (2) neeche adapter
    # function likho adapt_<source>(rec) -> common record (3) ADAPTERS me register.
}
SOURCE_CODES = {"baetoon": "bt", "lunarx": "lx", "mangafire": "mf", "yaoi": "ya"}
SOURCE_HEADERS = {
    "baetoon":   {"User-Agent": UA, "Referer": "https://baetoon.com/"},
    "lunarx":    {"User-Agent": UA, "Referer": "https://lunarx.cz/"},
    "mangafire": {"User-Agent": UA, "Referer": "https://mangafire.to/"},
    "yaoi":      {"User-Agent": UA, "Referer": "https://yaoi.me/"},
}

# D1 mapping — APNI tables ke hisaab se badlo. Default schema.example.sql jaisa hai.
D1_SCHEMA = {
    "series_table": "series",
    "chapter_table": "chapters",
    "image_table": "chapter_images",
    # conflict targets (unique keys) — schema.example.sql me CREATE TABLE dekho
    "series_conflict": "(source, source_id)",
    "chapter_conflict": "(source, source_series_id, source_chapter_id)",
    "image_conflict": "(source, source_series_id, source_chapter_id, page_index)",
}

IMGDB_BASE_DEFAULT = "https://imgdb.xyz"
IMGDB_MAX_BYTES = 1_950_000
BULK_TYPE_CODE = {"image/jpeg": 1, "image/png": 2, "image/webp": 3, "image/avif": 4}


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def load_env(path=None):
    """Tiny .env loader (KEY=VALUE), env vars pehle se set hon to wahi rehte hain."""
    p = Path(path or HERE / ".env")
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def cfg(key, default=""):
    return os.environ.get(key, default)


def load_cf_accounts():
    """Multi-account D1 registry (.env se): {'1': {...}, '2': {...}}.
    Account 1 = CF_API_TOKEN/CF_ACCOUNT_ID/D1_DATABASE_ID (default),
    Account 2 = CF2_API_TOKEN/CF2_ACCOUNT_ID/D1_DATABASE_ID_2."""
    accounts = {}
    for key, tk, ak, dk in (("1", "CF_API_TOKEN", "CF_ACCOUNT_ID", "D1_DATABASE_ID"),
                            ("2", "CF2_API_TOKEN", "CF2_ACCOUNT_ID", "D1_DATABASE_ID_2")):
        if cfg(tk) and cfg(ak) and cfg(dk):
            accounts[key] = {"token": cfg(tk), "account_id": cfg(ak), "db_id": cfg(dk)}
    return accounts


def source_account_map():
    """SOURCE_ACCOUNT_MAP env, e.g. 'yaoi=2,mangafire=2,baetoon=1' -> {src: acc} """
    m = {}
    for part in cfg("SOURCE_ACCOUNT_MAP").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            k, v = k.strip(), v.strip()
            if k and v:
                m[k] = v
    return m


# --------------------------------------------------------------------------- #
# SOURCE ADAPTERS — har extractor ke titles.json ko common schema me laao
# Common record:
# {source, source_id, slug, title, alt_titles[], type, publication_status,
#  content_rating, year, score, popularity_rank, follows, author, genres[],
#  tags[], synopsis, poster_src, chapters:[{source_chapter_id,
#  chapter_series_id, number, volume, subtitle, label, language,
#  listed_pages, images:[{index, url}]}]}
# --------------------------------------------------------------------------- #
def _pub_status(rec):
    v = rec.get("publicationStatus") or rec.get("publication_status")
    if isinstance(v, str) and v:
        return v.lower()
    v = rec.get("status")
    return v.lower() if isinstance(v, str) and v else None


def _img_list(images):
    out = []
    for i, im in enumerate(images or [], start=1):
        if isinstance(im, str):
            out.append({"index": i, "url": im})
        elif isinstance(im, dict) and (im.get("url") or im.get("readerUrl")):
            out.append({"index": int(im.get("index") or i), "url": im.get("url") or im.get("readerUrl")})
    return out


def adapt_baetoon(t):
    chapters = []
    for c in t.get("chapters") or []:
        chapters.append({
            "source_chapter_id": str(c.get("chapterId")),
            "chapter_series_id": str(t.get("titleId")),
            "number": _to_float(c.get("number")), "volume": None,
            "subtitle": None, "label": c.get("label"),
            "language": (c.get("lang") or "").lower() or None,
            "listed_pages": c.get("pagesCountFromTitlePage"),
            "images": _img_list(c.get("images")),
        })
    return {
        "source": "baetoon", "source_id": str(t.get("titleId")), "slug": t.get("slug"),
        "title": t.get("title"), "alt_titles": t.get("alternateTitles") or [],
        "type": None, "publication_status": _pub_status(t),
        "content_rating": None, "year": None, "score": None, "popularity_rank": None,
        "follows": None, "author": None, "genres": t.get("genres") or [], "tags": [],
        "synopsis": (t.get("description") or "")[:4000],
        "poster_src": t.get("posterUrl"), "chapters": chapters,
    }


def adapt_lunarx(t):
    chapters = []
    for c in t.get("chapters") or []:
        num = c.get("chapterSubnumber")
        number = float(c.get("chapterNumber")) if c.get("chapterNumber") is not None else None
        if number is not None and num:
            try:
                number = number + float(num) / 10 ** len(str(num).split(".")[-1]) if "." in str(num) else number
            except Exception:
                pass
        # LunarX sample me chapter images degraded (API unauth) theen — images
        # sirf tab aayengi jab extractor live mode se nikle. coverUrl poster
        # nahi hai, use image mat banao.
        chapters.append({
            "source_chapter_id": f"{c.get('chapter')}|{c.get('language')}",
            "chapter_series_id": str(t.get("titleId") or t.get("mangaId")),
            "number": number, "volume": None,
            "subtitle": _clean_sub(c.get("chapterTitle"), c.get("chapter")),
            "label": c.get("chapterTitle"),
            "language": (c.get("language") or "").lower() or None,
            "listed_pages": None,
            "images": _img_list(c.get("images") or c.get("pages")),
        })
    return {
        "source": "lunarx", "source_id": str(t.get("titleId") or t.get("mangaId")),
        "slug": t.get("slug"), "title": (t.get("title") or "").strip(),
        "alt_titles": t.get("alternativeTitles") or [],
        "type": t.get("originalLanguage"), "publication_status": _pub_status(t),
        "content_rating": None, "year": None, "score": _to_float(t.get("rating")),
        "popularity_rank": None, "follows": None,
        "author": t.get("author"), "genres": t.get("genres") or [], "tags": [],
        "synopsis": (t.get("description") or "")[:4000],
        "poster_src": t.get("posterUrl"), "chapters": chapters,
    }


def adapt_mangafire(t):
    chapters = []
    for c in t.get("chapters") or []:
        chapters.append({
            "source_chapter_id": str(c.get("chapterId")),
            "chapter_series_id": str(t.get("titleId")),
            "number": _to_float(c.get("number")), "volume": _to_float(c.get("volume")),
            "subtitle": c.get("name"), "label": c.get("name"),
            "language": (c.get("language") or "").lower() or None,
            "listed_pages": c.get("imageCount") or None,
            "images": _img_list(c.get("images")),
        })
    return {
        "source": "mangafire", "source_id": str(t.get("titleId")), "slug": t.get("slug"),
        "title": t.get("title"), "alt_titles": t.get("altTitles") or [],
        "type": t.get("type"), "publication_status": _pub_status(t),
        "content_rating": t.get("contentRating"), "year": t.get("year"),
        "score": _to_float(t.get("ratedAvg") or t.get("ratingAverage")),
        "popularity_rank": t.get("rank"), "follows": t.get("follows"),
        "author": ";".join(t.get("authors") or []) or None,
        "genres": t.get("genres") or [], "tags": t.get("tags") or [],
        "synopsis": (t.get("synopsis") or "")[:4000],
        "poster_src": t.get("posterUrl"), "chapters": chapters,
    }


def adapt_yaoi(t):
    chapters = []
    for c in t.get("chapters") or []:
        chapters.append({
            "source_chapter_id": str(c.get("chapterId")),
            "chapter_series_id": str(c.get("chapterSeriesId") or t.get("seriesId")),
            "number": _to_float(c.get("number")), "volume": _to_float(c.get("volume")),
            "subtitle": c.get("subtitle"), "label": c.get("label"),
            "language": (c.get("language") or "").lower() or None,
            "listed_pages": c.get("listedPages"),
            "images": _img_list(c.get("images")),
        })
    return {
        "source": "yaoi", "source_id": str(t.get("seriesId")), "slug": t.get("slug"),
        "title": t.get("title"),
        "alt_titles": [t["altTitle"]] if t.get("altTitle") else [],
        "type": (t.get("type") or "").lower() or None,
        "publication_status": _pub_status(t),
        "content_rating": t.get("contentRating"), "year": t.get("year"),
        "score": _to_float(t.get("score")), "popularity_rank": t.get("popularityRank"),
        "follows": t.get("savedCount"), "author": t.get("author"),
        "genres": t.get("genres") or [], "tags": t.get("tags") or [],
        "synopsis": (t.get("synopsis") or "")[:4000],
        "poster_src": t.get("posterUrl"), "chapters": chapters,
    }


ADAPTERS = {
    "baetoon": adapt_baetoon,
    "lunarx": adapt_lunarx,
    "mangafire": adapt_mangafire,
    "yaoi": adapt_yaoi,
}


def _to_float(v):
    try:
        f = float(v)
        return int(f) if f == int(f) and isinstance(v, (int, float)) else f
    except (TypeError, ValueError):
        return None


def _clean_sub(title, chapter):
    if not title:
        return None
    t = str(title).strip()
    if chapter and t.lower().startswith("chapter " + str(chapter).lower()):
        rest = t[len("chapter " + str(chapter)):].strip(" :-.–—")
        return rest or None
    return t


def load_source(source):
    env_key = source.upper() + "_JSON"
    rel = cfg(env_key) or SOURCE_FILES[source]
    path = Path(rel)
    if not path.is_absolute():
        path = (HERE / rel).resolve()
    if not path.exists():
        raise FileNotFoundError(f"{source}: titles.json nahi mila: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    titles = data.get("titles") or []
    adapter = ADAPTERS[source]
    return [adapter(t) for t in titles]


# --------------------------------------------------------------------------- #
# MANIFEST (SQLite) — kya upload ho chuka hai, dobara mat karo
# --------------------------------------------------------------------------- #
class Manifest:
    def __init__(self, db_path):
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self._lock = threading.Lock()
        self.db.execute("""CREATE TABLE IF NOT EXISTS uploads(
            source TEXT, series_id TEXT, chapter_id TEXT, page_index INTEGER,
            kind TEXT, src_url TEXT, src_sha256 TEXT,
            imgdb_id TEXT, imgdb_url TEXT, alias TEXT,
            width INTEGER, height INTEGER, size_bytes INTEGER, created_at TEXT,
            UNIQUE(source, series_id, chapter_id, page_index, kind))""")
        self.db.commit()

    def get(self, source, series_id, chapter_id, page_index, kind):
        with self._lock:
            return self._get_locked(source, series_id, chapter_id, page_index, kind)

    def _get_locked(self, source, series_id, chapter_id, page_index, kind):
        cur = self.db.execute(
            "SELECT imgdb_id, imgdb_url, alias, src_url FROM uploads "
            "WHERE source=? AND series_id=? AND chapter_id=? AND page_index=? AND kind=?",
            (source, series_id, chapter_id, page_index, kind))
        row = cur.fetchone()
        if not row:
            return None
        return {"imgdb_id": row[0], "imgdb_url": row[1], "alias": row[2], "src_url": row[3]}

    def put(self, source, series_id, chapter_id, page_index, kind, src_url, sha, imgdb_id, imgdb_url, alias, w, h, size):
        with self._lock:
            self._put_locked(source, series_id, chapter_id, page_index, kind, src_url, sha, imgdb_id, imgdb_url, alias, w, h, size)

    def _put_locked(self, source, series_id, chapter_id, page_index, kind, src_url, sha, imgdb_id, imgdb_url, alias, w, h, size):
        self.db.execute(
            """INSERT INTO uploads(source, series_id, chapter_id, page_index, kind,
               src_url, src_sha256, imgdb_id, imgdb_url, alias, width, height, size_bytes, created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(source, series_id, chapter_id, page_index, kind)
               DO UPDATE SET src_url=excluded.src_url, src_sha256=excluded.src_sha256,
                 imgdb_id=excluded.imgdb_id, imgdb_url=excluded.imgdb_url, alias=excluded.alias,
                 width=excluded.width, height=excluded.height, size_bytes=excluded.size_bytes""",
            (source, series_id, chapter_id, page_index, kind, src_url, sha,
             imgdb_id, imgdb_url, alias, w, h, size, now_iso()))
        self.db.commit()

    def close(self):
        self.db.close()


# --------------------------------------------------------------------------- #
# IMAGE DOWNLOAD + WEBP CONVERT
# --------------------------------------------------------------------------- #
def download_bytes(url, headers, timeout=60, retries=3):
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"download failed after {retries}: {url} ({last})")


def to_webp(raw, quality=82):
    """Bytes -> (webp_bytes, width, height). Size limit enforce karta hai."""
    from PIL import Image

    im = Image.open(io.BytesIO(raw))
    im.load()
    w, h = im.size
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, im).convert("RGB")
    elif im.mode != "RGB":
        im = im.convert("RGB")
    q = quality
    while True:
        buf = io.BytesIO()
        im.save(buf, "WEBP", quality=q, method=4)
        data = buf.getvalue()
        if len(data) <= IMGDB_MAX_BYTES or q <= 45:
            break
        q -= 12
    if len(data) > IMGDB_MAX_BYTES and im.width > 800:
        # extreme case: width kam karo
        scale = 1600 / im.width
        im2 = im.resize((1600, max(1, int(im.height * scale))), Image.LANCZOS)
        buf = io.BytesIO()
        im2.save(buf, "WEBP", quality=70, method=4)
        data = buf.getvalue()
        w, h = im2.size
    return data, w, h


# --------------------------------------------------------------------------- #
# IMGDB CLIENT — bulk framing, aliases, rate pacing, /account limits
# --------------------------------------------------------------------------- #
class ImgdbClient:
    def __init__(self, base, api_key, rate_per_minute=200):
        self.base = base.rstrip("/")
        self.key = api_key
        self.rate_per_minute = rate_per_minute
        self.max_bulk = 10
        self._send_times = deque()

    def _headers(self, ctype=None):
        h = {"Authorization": f"Bearer {self.key}"}
        if ctype:
            h["Content-Type"] = ctype
        return h

    def _request(self, method, path, body=None, ctype=None, timeout=120):
        url = self.base + path
        last = None
        for attempt in range(5):
            req = urllib.request.Request(url, data=body, method=method,
                                         headers=self._headers(ctype))
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    self._send_times.append(time.time())
                    return r.status, json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                payload = e.read().decode("utf-8", "ignore") if e.fp else ""
                if e.code == 429:
                    wait = int(e.headers.get("Retry-After", "5")) if e.headers else 5
                    time.sleep(min(wait, 60) + 1)
                    last = e
                    continue
                last = RuntimeError(f"HTTP {e.code} {method} {path}: {payload[:200]}")
                if e.code in (400, 401, 403, 404, 413, 415):
                    raise last
                time.sleep(2 ** attempt)
            except (urllib.error.URLError, TimeoutError) as e:
                last = e
                time.sleep(2 ** attempt)
        raise RuntimeError(f"imgdb request failed {method} {path}: {last}")

    def pace(self, files_count):
        """Rate limit respect: pichle 60s me bheje files <= rate_per_minute."""
        now = time.time()
        while self._send_times and self._send_times[0] < now - 60:
            self._send_times.popleft()
        sent = sum(1 for _ in self._send_times)  # requests count approx as files batches tracked by caller increments
        # Caller records per-file via note_sent(); yahan sirf wait logic hai.
        if len(self._send_times) >= self.rate_per_minute:
            sleep_s = 60 - (now - self._send_times[0]) + 0.5
            if sleep_s > 0:
                time.sleep(sleep_s)

    def note_sent(self, n_files):
        now = time.time()
        while self._send_times and self._send_times[0] < now - 60:
            self._send_times.popleft()
        for _ in range(n_files):
            self._send_times.append(now)

    def load_account(self):
        try:
            _, data = self._request("GET", "/account")
            limits = data.get("limits") or {}
            if limits.get("rateLimitPerMinute"):
                self.rate_per_minute = int(limits["rateLimitPerMinute"])
            if limits.get("maxBulkFiles"):
                self.max_bulk = int(limits["maxBulkFiles"])
            return data
        except Exception as e:
            print(f"[imgdb] /account nahi mila ({e}) — defaults use honge", flush=True)
            return None

    def upload_single(self, data_bytes, content_type="image/webp"):
        if len(data_bytes) > IMGDB_MAX_BYTES:
            raise RuntimeError(f"image too large: {len(data_bytes)} > {IMGDB_MAX_BYTES}")
        self.pace(1)
        status, js = self._request("POST", "/i", body=data_bytes, ctype=content_type)
        self.note_sent(1)
        return js

    def upload_bulk(self, files):
        """files: [{name, bytes}] (webp). Returns results list aligned by index."""
        if not files:
            return []
        if len(files) == 1:
            try:
                js = self.upload_single(files[0]["bytes"])
                return [{"index": 0, "name": files[0]["name"], "ok": True,
                         "id": js.get("id"), "url": js.get("url"), "size": js.get("size")}]
            except Exception as e:
                return [{"index": 0, "name": files[0]["name"], "ok": False, "error": str(e)}]
        parts = []
        for f in files:
            name_b = f["name"].encode("utf-8")
            data = f["bytes"]
            head = struct.pack("<B", BULK_TYPE_CODE["image/webp"]) + struct.pack("<I", len(name_b)) + name_b + struct.pack("<I", len(data))
            parts.append(head)
            parts.append(data)
        body = b"".join(parts)
        self.pace(len(files))
        try:
            _, js = self._request("POST", "/i/bulk", body=body, ctype="application/x-bulk-raw")
            self.note_sent(len(files))
            return js.get("results") or []
        except Exception:
            # bulk fail -> one-by-one fallback
            out = []
            for f in files:
                try:
                    js = self.upload_single(f["bytes"])
                    out.append({"ok": True, "id": js.get("id"), "url": js.get("url"), "size": js.get("size")})
                except Exception as e:
                    out.append({"ok": False, "error": str(e)})
            return out

    def create_aliases(self, items):
        """items: [{target, alias}] max 25 per call. Returns {target: alias_url}."""
        out = {}
        for i in range(0, len(items), 25):
            batch = items[i:i + 25]
            payload = json.dumps({"items": batch}).encode("utf-8")
            try:
                _, js = self._request("POST", "/i/alias", body=payload, ctype="application/json")
                for r in js.get("results") or []:
                    if r.get("url"):
                        out[r.get("target")] = r["url"]
            except Exception as e:
                print(f"[imgdb] alias batch fail ({e}) — native URLs rakhe jayenge", flush=True)
        return out


def make_alias(source, series_id, chapter_id, page_index, kind):
    code = SOURCE_CODES.get(source) or re.sub(r"[^a-z0-9]", "", source.lower())[:2] or "x"
    if kind == "poster":
        raw = f"{code}-{series_id}-cover"
    else:
        raw = f"{code}-{series_id}-{chapter_id}-p{page_index}"
    alias = re.sub(r"[^A-Za-z0-9_-]", "-", str(raw)).strip("-")
    if len(alias) < 3 or len(alias) > 64:
        return None
    # native id patterns (0-..., g-...) se collision na ho — alias game-day safe hai kyunki prefix letter se shuru
    return alias


# --------------------------------------------------------------------------- #
# D1 SQL GENERATION + EXECUTION
# --------------------------------------------------------------------------- #
def sql_literal(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def series_upsert(rec, poster_url, banner_url):
    t = D1_SCHEMA["series_table"]
    cols = ["source", "source_id", "slug", "title", "alt_titles", "type",
            "publication_status", "content_rating", "year", "score",
            "popularity_rank", "follows", "author", "genres", "tags",
            "synopsis", "poster_url", "banner_url", "chapter_count",
            "created_at", "updated_at"]
    vals = [rec["source"], str(rec["source_id"]), rec.get("slug"), rec.get("title"),
            json.dumps(rec.get("alt_titles") or [], ensure_ascii=False),
            rec.get("type"), rec.get("publication_status"), rec.get("content_rating"),
            rec.get("year"), _to_float(rec.get("score")), rec.get("popularity_rank"),
            rec.get("follows"), rec.get("author"),
            json.dumps(rec.get("genres") or [], ensure_ascii=False),
            json.dumps(rec.get("tags") or [], ensure_ascii=False),
            rec.get("synopsis"), poster_url, banner_url, len(rec.get("chapters") or [])]
    placeholders = ", ".join("?" for _ in vals)
    updates = ", ".join(f"{c}=excluded.{c}" for c in cols if c not in ("source", "source_id", "created_at"))
    sql = (f"INSERT INTO {t} ({', '.join(cols)}) VALUES({placeholders}, datetime('now'), datetime('now')) "
           f"ON CONFLICT{D1_SCHEMA['series_conflict']} DO UPDATE SET {updates}, updated_at=datetime('now')")
    return sql, vals


def chapter_upsert(rec, ch):
    t = D1_SCHEMA["chapter_table"]
    cols = ["source", "source_series_id", "source_chapter_id", "chapter_series_id",
            "number", "volume", "subtitle", "label", "language", "listed_pages",
            "sort_order", "created_at", "updated_at"]
    vals = [rec["source"], str(rec["source_id"]), str(ch["source_chapter_id"]),
            str(ch.get("chapter_series_id") or rec["source_id"]),
            ch.get("number"), _to_float(ch.get("volume")), ch.get("subtitle"),
            ch.get("label"), ch.get("language"), ch.get("listed_pages"),
            ch.get("number")]
    placeholders = ", ".join("?" for _ in vals)
    updates = ", ".join(f"{c}=excluded.{c}" for c in cols
                        if c not in ("source", "source_series_id", "source_chapter_id", "created_at"))
    sql = (f"INSERT INTO {t} ({', '.join(cols)}) VALUES({placeholders}, datetime('now'), datetime('now')) "
           f"ON CONFLICT{D1_SCHEMA['chapter_conflict']} DO UPDATE SET {updates}, updated_at=datetime('now')")
    return sql, vals


def image_upsert(rec, ch, im, man_row):
    t = D1_SCHEMA["image_table"]
    cols = ["source", "source_series_id", "source_chapter_id", "page_index",
            "imgdb_id", "url", "alias", "width", "height", "size_bytes", "created_at", "updated_at"]
    vals = [rec["source"], str(rec["source_id"]), str(ch["source_chapter_id"]),
            int(im["index"]), man_row["imgdb_id"], man_row["imgdb_url"],
            man_row.get("alias"), man_row.get("width"), man_row.get("height"),
            man_row.get("size_bytes")]
    placeholders = ", ".join("?" for _ in vals)
    updates = ", ".join(f"{c}=excluded.{c}" for c in cols
                        if c not in ("source", "source_series_id", "source_chapter_id", "page_index", "created_at"))
    sql = (f"INSERT INTO {t} ({', '.join(cols)}) VALUES({placeholders}, datetime('now'), datetime('now')) "
           f"ON CONFLICT{D1_SCHEMA['image_conflict']} DO UPDATE SET {updates}, updated_at=datetime('now')")
    return sql, vals


def stmt_to_sqlfile(sql, params):
    """? placeholders ko literals se bharo (.sql file ke liye)."""
    parts = sql.split("?")
    if len(parts) - 1 != len(params):
        raise ValueError("placeholder count mismatch")
    out = parts[0]
    for v, tail in zip(params, parts[1:]):
        out += sql_literal(v) + tail
    return out + ";"


class D1Rest:
    def __init__(self, account_id, database_id, token):
        self.url = (f"https://api.cloudflare.com/client/v4/accounts/{account_id}"
                    f"/d1/database/{database_id}/query")
        self.token = token

    def execute(self, sql, params):
        body = json.dumps({"sql": sql, "params": params}).encode("utf-8")
        req = urllib.request.Request(self.url, data=body, method="POST", headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            js = json.loads(r.read().decode("utf-8"))
        if not js.get("success"):
            raise RuntimeError(f"D1 error: {json.dumps(js.get('errors'))[:300]}")
        return js


# --------------------------------------------------------------------------- #
# PIPELINE
# --------------------------------------------------------------------------- #
class Pipeline:
    def __init__(self, args):
        load_env()
        self.args = args
        self.out_dir = Path(args.out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.manifest = Manifest(str(self.out_dir / "pipeline_state.sqlite"))
        self.failures = []
        self.stats = {"titles": 0, "chapters": 0, "images_planned": 0,
                      "images_uploaded": 0, "images_skipped": 0,
                      "posters_uploaded": 0, "d1_statements": 0, "d1_errors": 0}
        self.imgdb_base = cfg("IMGDB_BASE", IMGDB_BASE_DEFAULT)
        self.client = None
        if cfg("IMGDB_API_KEY"):
            self.client = ImgdbClient(self.imgdb_base, cfg("IMGDB_API_KEY"))
        self.cf_accounts = load_cf_accounts()
        self.src_accounts = source_account_map()
        self.d1_rests = {k: D1Rest(v["account_id"], v["db_id"], v["token"])
                         for k, v in self.cf_accounts.items()}
        if self.src_accounts:
            print(f"[d1] source->account map: {self.src_accounts}", flush=True)

    # ---- image jobs ----
    def build_jobs(self, rec, chapter_mode):
        jobs = []
        sid = str(rec["source_id"])
        if rec.get("poster_src"):
            jobs.append({"source": rec["source"], "series_id": sid, "chapter_id": "",
                         "page_index": 0, "kind": "poster", "url": rec["poster_src"]})
        chapters = rec.get("chapters") or []
        if chapter_mode == "latest" and chapters:
            # JSON me chapters newest-first order me hain (extractors aise hi likhte hain);
            # number max wala latest mana jayega.
            def numkey(c):
                n = c.get("number")
                return -1 if n is None else float(n)
            chapters = [max(chapters, key=numkey)]
        for ch in chapters:
            for im in ch.get("images") or []:
                if not im.get("url"):
                    continue
                jobs.append({"source": rec["source"], "series_id": sid,
                             "chapter_id": str(ch["source_chapter_id"]),
                             "page_index": int(im["index"]), "kind": "page",
                             "url": im["url"]})
        return jobs

    def process_job_download(self, job):
        """Download + convert. Returns job with webp bytes attached (or error)."""
        headers = SOURCE_HEADERS.get(job["source"], {"User-Agent": UA})
        raw = download_bytes(job["url"], headers)
        sha = hashlib.sha256(raw).hexdigest()
        existing = self.manifest.get(job["source"], job["series_id"], job["chapter_id"],
                                     job["page_index"], job["kind"])
        if existing and existing["src_url"] == job["url"]:
            job["skip"] = True
            job["existing"] = existing
            job["sha256"] = sha
            return job
        data, w, h = to_webp(raw, quality=self.args.webp_quality)
        job.update({"bytes": data, "width": w, "height": h, "sha256": sha})
        return job

    def run_images(self, all_jobs):
        """Chunked: download+convert (parallel) -> bulk upload -> alias -> manifest."""
        uploaded_map = {}  # (source,series,chapter,page,kind) -> manifest row dict
        chunk_size = 50
        for start in range(0, len(all_jobs), chunk_size):
            chunk = all_jobs[start:start + chunk_size]
            download_jobs = []
            for job in chunk:
                ex = self.manifest.get(job["source"], job["series_id"], job["chapter_id"],
                                       job["page_index"], job["kind"])
                if ex and ex["src_url"] == job["url"]:
                    uploaded_map[self._jkey(job)] = {**ex, "width": None, "height": None, "size_bytes": None}
                    self.stats["images_skipped"] += 1
                    continue
                download_jobs.append(job)
            if not download_jobs:
                continue
            with ThreadPoolExecutor(max_workers=self.args.workers) as ex:
                done = list(ex.map(self._safe_download, download_jobs))
            ready = [j for j in done if j.get("bytes") is not None]
            # bulk upload in batches
            batch_size = max(1, getattr(self.client, "max_bulk", 10) if self.client else 10)
            alias_items = []
            for bstart in range(0, len(ready), batch_size):
                batch = ready[bstart:bstart + batch_size]
                files = [{"name": f"{j['series_id']}-{j['chapter_id']}-{j['page_index']}.webp",
                          "bytes": j["bytes"]} for j in batch]
                results = self.client.upload_bulk(files) if self.client else []
                for job, res in zip(batch, results):
                    if not res or not res.get("ok"):
                        self._fail(job, "upload", (res or {}).get("error", "no result"))
                        continue
                    imgdb_id = res.get("id")
                    imgdb_url = res.get("url")
                    alias = None
                    if not self.args.no_alias:
                        alias = make_alias(job["source"], job["series_id"], job["chapter_id"],
                                           job["page_index"], job["kind"])
                        if alias:
                            alias_items.append({"target": imgdb_id, "alias": alias})
                    self.manifest.put(job["source"], job["series_id"], job["chapter_id"],
                                      job["page_index"], job["kind"], job["url"], job["sha256"],
                                      imgdb_id, imgdb_url, alias, job["width"], job["height"], len(job["bytes"]))
                    uploaded_map[self._jkey(job)] = {"imgdb_id": imgdb_id, "imgdb_url": imgdb_url,
                                                     "alias": alias, "width": job["width"],
                                                     "height": job["height"], "size_bytes": len(job["bytes"])}
                    if job["kind"] == "poster":
                        self.stats["posters_uploaded"] += 1
                    else:
                        self.stats["images_uploaded"] += 1
            if alias_items and self.client:
                alias_urls = self.client.create_aliases(alias_items)
                for job in ready:
                    row = uploaded_map.get(self._jkey(job))
                    if not row:
                        continue
                    aurl = alias_urls.get(row["imgdb_id"])
                    if aurl:
                        row["imgdb_url"] = aurl
                        self.manifest.put(job["source"], job["series_id"], job["chapter_id"],
                                          job["page_index"], job["kind"], job["url"], job["sha256"],
                                          row["imgdb_id"], aurl, row["alias"], row["width"],
                                          row["height"], row["size_bytes"])
            done_count = start + len(chunk)
            print(f"  [images] {done_count}/{len(all_jobs)} processed "
                  f"(uploaded={self.stats['images_uploaded']} skipped={self.stats['images_skipped']} "
                  f"posters={self.stats['posters_uploaded']} fails={len(self.failures)})", flush=True)
        return uploaded_map

    def _safe_download(self, job):
        try:
            return self.process_job_download(job)
        except Exception as e:
            self._fail(job, "download/convert", str(e)[:300])
            return job

    @staticmethod
    def _jkey(job):
        return (job["source"], job["series_id"], job["chapter_id"], job["page_index"], job["kind"])

    def _fail(self, job, stage, error):
        self.failures.append({"stage": stage, "source": job.get("source"),
                              "series_id": job.get("series_id"), "chapter_id": job.get("chapter_id"),
                              "page_index": job.get("page_index"), "kind": job.get("kind"),
                              "url": job.get("url"), "error": error})
        print(f"  [FAIL] {stage} {job.get('source')}/{job.get('series_id')}/{job.get('chapter_id')} "
              f"p{job.get('page_index')}: {error}", flush=True)

    # ---- D1 ----
    def account_for(self, source):
        return self.src_accounts.get(source, "1")

    def build_d1_grouped(self, records, uploaded_map):
        """Statements ko account ke hisaab se group karo: {acc: [(sql, params), ...]}"""
        groups = {}
        for rec in records:
            bucket = groups.setdefault(self.account_for(rec["source"]), [])
            sid = str(rec["source_id"])
            poster_row = uploaded_map.get((rec["source"], sid, "", 0, "poster"))
            poster_url = poster_row["imgdb_url"] if poster_row else rec.get("poster_src")
            banner_url = poster_url  # poster hi banner hai (sab sources me)
            bucket.append(series_upsert(rec, poster_url, banner_url))
            for ch in rec.get("chapters") or []:
                bucket.append(chapter_upsert(rec, ch))
                for im in ch.get("images") or []:
                    row = uploaded_map.get((rec["source"], sid, str(ch["source_chapter_id"]),
                                            int(im["index"]), "page"))
                    if row:
                        bucket.append(image_upsert(rec, ch, im, row))
        return groups

    def build_d1_statements(self, records, uploaded_map):
        groups = self.build_d1_grouped(records, uploaded_map)
        flat = []
        for acc in sorted(groups):
            flat.extend(groups[acc])
        return flat

    def write_sql_file(self, stmts, path):
        with open(path, "w", encoding="utf-8") as f:
            f.write("-- manga_pipeline D1 upserts (generated)\n")
            f.write("-- Lagane ke liye: wrangler d1 execute <DB> --file d1_upsert.sql\n\n")
            for sql, params in stmts:
                f.write(stmt_to_sqlfile(sql, params) + "\n")

    def exec_d1_rest(self, stmts, rest=None, label=""):
        rest = rest or self.d1_rests.get("1")
        if not rest:
            print(f"[d1{label}] CF creds (.env) nahi mile — REST skip. SQL file dekho.", flush=True)
            return
        for i, (sql, params) in enumerate(stmts, 1):
            try:
                rest.execute(sql, params)
                self.stats["d1_statements"] += 1
            except Exception as e:
                self.stats["d1_errors"] += 1
                print(f"[d1] statement {i} fail: {str(e)[:200]}", flush=True)
                if self.stats["d1_errors"] > 20:
                    print("[d1] bahut zyada errors — REST band kar diya, SQL file use karo.", flush=True)
                    break

    # ---- API notify ----
    def notify_api(self):
        url = cfg("API_WEBHOOK_URL")
        if not url:
            return
        payload = json.dumps({"event": "pipeline.sync", "at": now_iso(),
                              "stats": self.stats}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        tok = cfg("API_WEBHOOK_TOKEN")
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        try:
            req = urllib.request.Request(url, data=payload, method="POST", headers=headers)
            with urllib.request.urlopen(req, timeout=30) as r:
                print(f"[api] webhook {r.status} {url}", flush=True)
        except Exception as e:
            print(f"[api] webhook fail ({e}) — D1 upsert ho chuka hai, API khud fresh data dega.", flush=True)

    # ---- main ----
    def run(self):
        t0 = time.time()
        args = self.args
        sources = [s.strip() for s in args.source.split(",") if s.strip()] if args.source else list(SOURCE_FILES.keys())
        records = []
        for src in sources:
            try:
                recs = load_source(src)
            except Exception as e:
                print(f"[{src}] SKIP — {e}", flush=True)
                continue
            if args.limit_titles:
                recs = recs[:args.limit_titles]
            print(f"[{src}] {len(recs)} titles loaded", flush=True)
            records.extend(recs)
        self.stats["titles"] = len(records)

        # dry-run: sirf plan
        total_jobs = 0
        for rec in records:
            total_jobs += len(self.build_jobs(rec, args.chapter_mode))
        self.stats["images_planned"] = total_jobs
        if args.dry_run:
            print(f"[dry-run] titles={len(records)} image jobs={total_jobs} (poster+pages)")
            plan = {"titles": len(records), "image_jobs": total_jobs,
                    "sources": {s: sum(1 for r in records if r["source"] == s) for s in sources},
                    "chapters_by_source": {s: sum(len(r.get("chapters") or []) for r in records if r["source"] == s) for s in sources},
                    "source_account_map": self.src_accounts}
            (self.out_dir / "dryrun_plan.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
            stmts = self.build_d1_statements(records[:3], {})
            print("[dry-run] sample D1 SQL (pehle 3 titles, images ke bina):")
            for sql, params in stmts[:4]:
                print("  " + stmt_to_sqlfile(sql, params)[:300])
            print(f"[dry-run] plan saved: {self.out_dir / 'dryrun_plan.json'}")
            return

        if not self.client:
            print("[imgdb] IMGDB_API_KEY .env me nahi mila — images upload skip hongi, "
                  "D1 me source URLs hi jayenge. .env bhar ke dobara chalao.", flush=True)
        else:
            acct = self.client.load_account()
            if acct:
                lim = acct.get("limits") or {}
                print(f"[imgdb] account={acct.get('name')} images={acct.get('images')} "
                      f"used={acct.get('usedBytes')} quota={acct.get('quotaBytes')} "
                      f"rate/min={self.client.rate_per_minute} maxBulk={self.client.max_bulk}", flush=True)

        # images
        all_jobs = []
        for rec in records:
            all_jobs.extend(self.build_jobs(rec, args.chapter_mode))
            self.stats["chapters"] += len([c for c in rec.get("chapters") or [] if c.get("images")])
        print(f"[images] total jobs={len(all_jobs)} (posters+pages)", flush=True)
        uploaded_map = self.run_images(all_jobs) if self.client else {}

        # D1 (multi-account: SOURCE_ACCOUNT_MAP se source -> account)
        groups = self.build_d1_grouped(records, uploaded_map)
        total_stmts = sum(len(v) for v in groups.values())
        print(f"[d1] statements={total_stmts} per-account=" +
              str({a: len(groups[a]) for a in sorted(groups)}), flush=True)
        if args.d1 in ("both", "sqlfile"):
            if set(groups.keys()) == {"1"}:
                spath = self.out_dir / "d1_upsert.sql"
                self.write_sql_file(groups["1"], spath)
                print(f"[d1] SQL file: {spath}", flush=True)
            else:
                for acc in sorted(groups):
                    spath = self.out_dir / f"d1_upsert_acc{acc}.sql"
                    self.write_sql_file(groups[acc], spath)
                    print(f"[d1] SQL file (account {acc}): {spath}", flush=True)
        if args.d1 in ("both", "rest"):
            for acc in sorted(groups):
                rest = self.d1_rests.get(acc)
                if not rest:
                    print(f"[d1] account {acc} ke CF creds (.env) nahi mile — REST skip. SQL file dekho.", flush=True)
                    continue
                print(f"[d1] account {acc} REST execute ({len(groups[acc])} statements)...", flush=True)
                self.exec_d1_rest(groups[acc], rest=rest, label=f" acc{acc}")

        # API notify + report
        self.notify_api()
        self.stats["elapsedSeconds"] = round(time.time() - t0, 1)
        self.stats["failures"] = len(self.failures)
        (self.out_dir / "last_run.json").write_text(
            json.dumps({"at": now_iso(), "stats": self.stats}, indent=1), encoding="utf-8")
        if self.failures:
            with open(self.out_dir / "failures.csv", "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(self.failures[0].keys()))
                w.writeheader()
                w.writerows(self.failures)
            print(f"[report] failures: {self.out_dir / 'failures.csv'}", flush=True)
        print(f"[done] {json.dumps(self.stats)}", flush=True)
        self.manifest.close()


def main():
    ap = argparse.ArgumentParser(description="Manga pipeline: sources -> WebP -> imgdb -> D1 (+ API ping)")
    ap.add_argument("--source", default="", help="comma list: baetoon,lunarx,mangafire,yaoi (default: sab)")
    ap.add_argument("--chapter-mode", choices=["latest", "all"], default="all",
                    help="default: JSON me jo chapters/images hain wahi (all=jaise hain). latest=har title ka sirf sabse bada chapter.")
    ap.add_argument("--limit-titles", type=int, default=0, help="per-source title limit (test ke liye)")
    ap.add_argument("--workers", type=int, default=8, help="parallel downloads")
    ap.add_argument("--webp-quality", type=int, default=82)
    ap.add_argument("--no-alias", action="store_true", help="vanity alias URLs mat banao")
    ap.add_argument("--d1", choices=["both", "sqlfile", "rest", "off"], default="both")
    ap.add_argument("--dry-run", action="store_true", help="kuch upload/write nahi — sirf plan")
    ap.add_argument("--out-dir", default=str(HERE / "output"))
    ap.add_argument("--catalog-plan",action="store_true",help="Audit local verified Main without loading credentials")
    ap.add_argument("--pilot-id",help="Compare one isolated source pilot against verified Main")
    ap.add_argument("--measure-webp",action="store_true",help="Measure pilot pages in memory, no uploads")
    args = ap.parse_args()
    if args.catalog_plan or args.pilot_id or args.measure_webp:
        if not args.catalog_plan or not args.dry_run or args.d1 != "off" or args.source:
            ap.error("Use --catalog-plan --dry-run --d1 off without legacy sources")
        if args.measure_webp and not args.pilot_id:
            ap.error("Image measurement needs a pilot ID")
        sys.path.insert(0,str(HERE / "catalog-pipeline/scripts/tools"))
        import catalog_plan
        if args.measure_webp:
            sys.path.append(str(HERE / "catalog-pipeline/output/pilot_libs"))
            from PIL import Image
            Image.MAX_IMAGE_PIXELS = 40_000_000
        return catalog_plan.run(args.pilot_id,to_webp if args.measure_webp else None)
    Pipeline(args).run()


if __name__ == "__main__":
    main()

