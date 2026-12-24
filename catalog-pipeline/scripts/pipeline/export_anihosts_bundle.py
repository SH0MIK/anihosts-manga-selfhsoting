#!/usr/bin/env python3
"""
ANIHOSTS MANGA API — Drop-In Integration Bundle Exporter (v1.0)
Reads:  D:/Anihosts-Manga/catalog-pipeline/output/main_verified.db (read-only)
        Optional live read-only GET from https://anihosts-manga-api.mauryadivyansh598.workers.dev/api/manga
Writes: D:/Anihosts-Manga/catalog-pipeline/output/verified_integration/
  - anihosts_manga.jsonl             (exact anihosts-manga-api item schema + ext block)
  - anihosts_chapters.jsonl          (verified zero-mixing chapters)
  - anihosts_chapter_images.jsonl    (verified zero-mixing pages[] per chapter)
  - anihosts_enrichment_patch.json   (non-destructive patch matched against live 429 records)
  - manifest.json                    (exact counts, hashes, contract info)
  - anihosts_schema.sql              (Cloudflare D1 / SQLite compatible schema)
"""

import argparse
import hashlib
import json
import re
import sqlite3
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import config  # noqa: E402

DEFAULT_CATALOG_DB = config.OUTPUT_DIR / "main_verified.db"
DEFAULT_OUT_DIR = config.OUTPUT_DIR / "verified_integration"
DEFAULT_API_BASE = "https://anihosts-manga-api.mauryadivyansh598.workers.dev"

MD_UUID_RE = re.compile(r"mangadex\.org/title/([0-9a-fA-F-]{32,36})", re.I)

D1_SCHEMA_SQL = """-- ============================================================================
-- Anihosts Manga API — Backward-Compatible Cloudflare D1 / SQLite Schema (v1.0)
-- Preserves existing numeric IDs + R2 URLs while supporting all 6 unified sources
-- ============================================================================

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS manga_titles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_id TEXT UNIQUE,                -- e.g. 'mal_142224', 'al_197550', 'mdot_1866'
    title TEXT NOT NULL,
    alt_title TEXT DEFAULT '',
    kind TEXT DEFAULT '',                    -- 'ja' | 'ko' | 'zh' | 'en' | etc.
    status TEXT DEFAULT 'unknown',           -- 'ongoing' | 'completed' | 'hiatus' | 'cancelled' | 'unknown'
    mal_id INTEGER,
    anilist_id INTEGER,
    mangadex_id TEXT,
    kitsu_id TEXT,
    comick_id TEXT,
    mangabaka_id TEXT,
    mangadot_id TEXT,
    aniworks_id TEXT,
    mangaupdates_id TEXT,
    anime_planet_id TEXT,
    shikimori_id TEXT,
    ann_id TEXT,
    anidb_id TEXT,
    source_url TEXT,
    chapter_count INTEGER DEFAULT 0,         -- count of verified playable chapters in DB
    reported_total_chapters INTEGER DEFAULT 0,
    total_volumes INTEGER DEFAULT 0,
    poster_url TEXT,                         -- primary poster (R2 kept first when present)
    poster_fallback TEXT,                    -- secondary poster URL
    kitsu_poster_url TEXT,                   -- direct Kitsu poster if available
    fallback_posters_json TEXT DEFAULT '[]', -- ranked JSON array of extra posters
    has_real_wide_banner INTEGER DEFAULT 0,  -- STRICT: 1 only if true landscape wide banner
    banner_url TEXT,                         -- STRICT wide banner (or existing R2 backdrop)
    banner_source TEXT DEFAULT '',           -- 'AniList' | 'AniWorks' | 'Kitsu' | 'MangaDot' | 'R2'
    banner_fallback TEXT,                    -- secondary wide banner URL
    kitsu_banner_url TEXT,                   -- direct Kitsu banner if available
    fallback_banners_json TEXT DEFAULT '[]', -- ranked JSON array of extra banners
    poster_as_banner_fallback TEXT,          -- explicit portrait fallback (NEVER copied into banner_url)
    sources TEXT DEFAULT '',                 -- '+' joined source list
    source_count INTEGER DEFAULT 0,
    quality_score INTEGER DEFAULT 0,         -- 0..100 completeness score
    score REAL,
    year TEXT DEFAULT '',
    genres TEXT DEFAULT '',
    tags TEXT DEFAULT '',
    author TEXT DEFAULT '',
    description TEXT DEFAULT '',
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_manga_mal ON manga_titles(mal_id);
CREATE INDEX IF NOT EXISTS idx_manga_al ON manga_titles(anilist_id);
CREATE INDEX IF NOT EXISTS idx_manga_md ON manga_titles(mangadex_id);
CREATE INDEX IF NOT EXISTS idx_manga_quality ON manga_titles(quality_score DESC);
CREATE INDEX IF NOT EXISTS idx_manga_kitsu ON manga_titles(kitsu_id);
CREATE INDEX IF NOT EXISTS idx_manga_aw ON manga_titles(aniworks_id);

CREATE TABLE IF NOT EXISTS manga_chapters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title_id INTEGER NOT NULL REFERENCES manga_titles(id) ON DELETE CASCADE,
    canonical_manga_id TEXT NOT NULL,
    source TEXT NOT NULL,                    -- 'r2' | 'mangadex' | 'mangadot' | ...
    external_chapter_id TEXT NOT NULL,       -- MangaDex UUID or R2 chapter key
    chapter_url TEXT DEFAULT '',
    volume TEXT DEFAULT '',
    number TEXT DEFAULT '',                  -- string display number (matches anihosts 'number')
    num_sort REAL DEFAULT 0,                 -- numeric sort key (matches anihosts 'num_sort')
    title TEXT DEFAULT '',
    language TEXT DEFAULT 'en',
    page_count INTEGER DEFAULT 0,
    has_images INTEGER DEFAULT 0,
    scanlation_group TEXT DEFAULT '',
    published_at TEXT DEFAULT '',
    UNIQUE(source, external_chapter_id)
);

CREATE INDEX IF NOT EXISTS idx_ch_title_sort ON manga_chapters(title_id, num_sort, id);
CREATE INDEX IF NOT EXISTS idx_ch_canon ON manga_chapters(canonical_manga_id);

CREATE TABLE IF NOT EXISTS manga_chapter_pages (
    chapter_id INTEGER NOT NULL REFERENCES manga_chapters(id) ON DELETE CASCADE,
    page_no INTEGER NOT NULL,
    image_url TEXT NOT NULL,
    url_hash TEXT DEFAULT '',
    PRIMARY KEY (chapter_id, page_no)
);

CREATE VIRTUAL TABLE IF NOT EXISTS manga_fts USING fts5(
    title,
    alt_title,
    genres,
    author,
    content='manga_titles',
    content_rowid='id'
);
"""


def norm_status(raw: str) -> str:
    s = (raw or "").strip().lower()
    if s in ("releasing", "ongoing", "publishing", "current"):
        return "ongoing"
    if s in ("finished", "completed", "complete"):
        return "completed"
    if s in ("hiatus", "on hiatus"):
        return "hiatus"
    if s in ("cancelled", "canceled", "discontinued"):
        return "cancelled"
    return s or "unknown"


def norm_kind(raw_type: str) -> str:
    s = (raw_type or "").strip().lower()
    if "manhwa" in s or s == "ko":
        return "ko"
    if "manhua" in s or s == "zh":
        return "zh"
    if "novel" in s:
        return "novel"
    if "one-shot" in s or "oneshot" in s:
        return "oneshot"
    return "ja" if "manga" in s else (s or "unknown")


def norm_title(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def pick_kitsu_url(urls):
    for u in urls:
        if u and ("media.kitsu." in u or "kitsu.io/" in u or "kitsu.app/" in u):
            return u
    return None


def safe_https(u):
    if not u:
        return None
    s = str(u).strip()
    if s.startswith("https://"):
        return s
    return None


def parse_num_sort(ch_num: str) -> float:
    m = re.search(r"-?\d+(?:\.\d+)?", str(ch_num or ""))
    try:
        return float(m.group(0)) if m else 0.0
    except ValueError:
        return 0.0


def fetch_live_anihosts(base_url: str):
    items = []
    offset = 0
    total = None
    while True:
        url = f"{base_url.rstrip('/')}/api/manga?limit=100&offset={offset}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (AnihostsIntegrator/1.0)", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read().decode("utf-8"))
        batch = data.get("items") or []
        if total is None:
            total = int(data.get("total") or 0)
        items.extend(batch)
        if not batch or len(items) >= total:
            break
        offset += len(batch)
    return items


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    p = argparse.ArgumentParser(description="Export catalog_master.db into anihosts-manga-api drop-in bundle")
    p.add_argument("--catalog-db", type=Path, default=DEFAULT_CATALOG_DB)
    p.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    p.add_argument("--api-base", default=DEFAULT_API_BASE)
    p.add_argument("--skip-live-match", action="store_true")
    args = p.parse_args()
    if args.catalog_db.resolve() != DEFAULT_CATALOG_DB.resolve() or not DEFAULT_CATALOG_DB.exists():
        p.error("Build main_verified.db first. Staging exports are not publishable.")
    with sqlite3.connect(DEFAULT_CATALOG_DB.as_uri()+"?mode=ro",uri=True) as gate:
        if gate.execute("SELECT count(*) FROM titles t LEFT JOIN verified v USING(manga_id) WHERE v.checked_at IS NULL OR v.checked_at<?",(time.time()-86400,)).fetchone()[0]:
            p.error("Stale verification. Revalidate before export.")
    args.skip_live_match = True

    t0 = time.monotonic()
    out_dir = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    (out_dir / "anihosts_schema.sql").write_text(D1_SCHEMA_SQL, encoding="utf-8")

    con = sqlite3.connect(f"file:{args.catalog_db.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    extra_ids = {k: json.loads(v) for k,v in con.execute("SELECT manga_id,ids FROM verified_ids")}

    audit = {k: v for k, v in con.execute("SELECT key, value FROM audit")}

    # Build lookup indexes in memory only if live matching is enabled
    by_mal = {}
    by_al = {}
    by_md = {}
    by_title = {}

    manga_path = out_dir / "anihosts_manga.jsonl"
    pub_path = out_dir / "anihosts_publish_ready.jsonl"
    fran_path = out_dir / "anihosts_franchises.jsonl"
    ch_path = out_dir / "anihosts_chapters.jsonl"
    img_path = out_dir / "anihosts_chapter_images.jsonl"

    has_v2 = bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chapter_completeness'").fetchone())
    vols_by_manga = {}
    if has_v2:
        for vr in con.execute("SELECT manga_id, volume, chapter_count, readable_count, first_ch, last_ch, pages_total FROM volumes ORDER BY manga_id, vol_sort ASC"):
            vols_by_manga.setdefault(vr["manga_id"], []).append({
                "volume": vr["volume"],
                "chapter_count": vr["chapter_count"],
                "readable_count": vr["readable_count"],
                "first_ch": vr["first_ch"],
                "last_ch": vr["last_ch"],
                "pages_total": vr["pages_total"],
            })

    n_manga = 0
    n_pub_ready = 0
    n_franchises = 0
    tier_counts = {}
    n_with_real_banner = 0
    n_kitsu_poster = 0
    n_kitsu_banner = 0

    print("[1/4] Writing anihosts_manga.jsonl + anihosts_publish_ready.jsonl ...")
    with open(manga_path, "w", encoding="utf-8") as mf, open(pub_path, "w", encoding="utf-8") as pf:
        if has_v2:
            q = """
                SELECT
                    t.*,
                    m.mal_id, m.anilist_id, m.mangadex_id, m.kitsu_id, m.comick_id,
                    m.mangabaka_id, m.mangadot_id, m.aniworks_id, m.mangaupdates_id,
                    m.anime_planet_id, m.shikimori_id, m.ann_id, m.anidb_id,
                    m.kuroiru_url, m.mangadex_url, m.mangadot_url, m.aniworks_url,
                    m.kitsu_url, m.comick_url, m.mangabaka_url,
                    a.fallback_posters_json, a.fallback_banners_json,
                    cc.canonical_expected, cc.inflated_reported, cc.unique_numbered_chapters,
                    cc.readable_chapters, cc.promo_or_empty_chapters, cc.min_ch, cc.max_ch,
                    cc.starts_at_one, cc.gap_count, cc.coverage_pct, cc.pages_coverage_pct,
                    cc.volume_count AS cc_volume_count, cc.catalog_tier, cc.publish_ready, cc.tier_reason,
                    fm.franchise_id, fm.role AS franchise_role, fm.is_official, fm.reading_order
                FROM titles t
                LEFT JOIN mappings m ON m.manga_id = t.manga_id
                LEFT JOIN media_assets a ON a.manga_id = t.manga_id
                LEFT JOIN chapter_completeness cc ON cc.manga_id = t.manga_id
                LEFT JOIN franchise_members fm ON fm.manga_id = t.manga_id
                ORDER BY COALESCE(cc.publish_ready, 0) DESC, t.quality_score DESC, t.source_count DESC, COALESCE(t.score, 0) DESC
            """
        else:
            q = """
                SELECT
                    t.*,
                    m.mal_id, m.anilist_id, m.mangadex_id, m.kitsu_id, m.comick_id,
                    m.mangabaka_id, m.mangadot_id, m.aniworks_id, m.mangaupdates_id,
                    m.anime_planet_id, m.shikimori_id, m.ann_id, m.anidb_id,
                    m.kuroiru_url, m.mangadex_url, m.mangadot_url, m.aniworks_url,
                    m.kitsu_url, m.comick_url, m.mangabaka_url,
                    a.fallback_posters_json, a.fallback_banners_json
                FROM titles t
                LEFT JOIN mappings m ON m.manga_id = t.manga_id
                LEFT JOIN media_assets a ON a.manga_id = t.manga_id
                ORDER BY t.quality_score DESC, t.source_count DESC, COALESCE(t.score, 0) DESC
            """
        for r in con.execute(q):
            fb_p = [u for u in (safe_https(x) for x in json.loads(r["fallback_posters_json"] or "[]")) if u]
            fb_b = [u for u in (safe_https(x) for x in json.loads(r["fallback_banners_json"] or "[]")) if u]
            primary_p = safe_https(r["primary_poster"])
            has_real_b = bool(r["has_real_wide_banner"])
            primary_b = safe_https(r["primary_banner"]) if has_real_b else None
            poster_as_b_fb = safe_https(r["poster_as_banner_fallback"])

            all_p = ([primary_p] if primary_p else []) + fb_p
            all_b = ([primary_b] if primary_b else []) + fb_b
            kitsu_p = pick_kitsu_url(all_p)
            kitsu_b = pick_kitsu_url(all_b)
            if has_real_b:
                n_with_real_banner += 1
            if kitsu_p:
                n_kitsu_poster += 1
            if kitsu_b:
                n_kitsu_banner += 1

            src_url = safe_https(r["mangadex_url"]) or safe_https(r["kuroiru_url"]) or safe_https(r["mangadot_url"]) or safe_https(r["aniworks_url"]) or safe_https(r["kitsu_url"])
            alt_title = r["title_romaji"] or r["title_native"] or ""
            if alt_title == r["title"]:
                alt_title = r["title_en"] if r["title_en"] != r["title"] else (r["title_native"] or "")

            rec = {
                # Exact anihosts-manga-api contract fields
                "canonical_id": r["manga_id"],
                "title": r["title"],
                "alt_title": alt_title,
                "kind": norm_kind(r["type"]),
                "status": norm_status(r["status"]),
                "mal_id": int(r["mal_id"]) if r["mal_id"] else None,
                "anilist_id": int(r["anilist_id"]) if r["anilist_id"] else None,
                "mangadex_id": r["mangadex_id"] or None,
                "source_url": src_url,
                "chapter_count": int(r["saved_chapters"] or 0),
                "kitsu_poster_url": kitsu_p,
                "kitsu_banner_url": kitsu_b,
                "poster_url": primary_p,
                "banner_url": primary_b,  # STRICT real wide banner only!
                "poster_fallback": fb_p[0] if fb_p else None,
                "banner_fallback": (fb_b[0] if fb_b else poster_as_b_fb),
                # Additive enrichment block (safe to ignore or store in extra columns)
                "ext": {
                    "sources": [s for s in (r["sources"] or "").split("+") if s],
                    "source_count": int(r["source_count"] or 0),
                    "quality_score": int(r["quality_score"] or 0),
                    "has_real_wide_banner": has_real_b,
                    "banner_source": r["primary_banner_source"] or "",
                    "poster_as_banner_fallback": poster_as_b_fb,
                    "fallback_posters": fb_p,
                    "fallback_banners": fb_b,
                    "reported_total_chapters": int(r["total_chapters"] or 0),
                    "total_volumes": int(r["total_volumes"] or 0),
                    "chapters_with_images": int(r["chapters_with_images"] or 0),
                    "saved_image_urls": int(r["saved_image_urls"] or 0),
                    "score": r["score"],
                    "year": r["year"] or "",
                    "genres": r["genres"] or "",
                    "tags": r["tags"] or "",
                    "author": r["author"] or "",
                    "description": r["description"] or "",
                    "mapping_ids": {
                        **extra_ids.get(r["manga_id"],{}),
                        "mal": r["mal_id"] or None,
                        "anilist": r["anilist_id"] or None,
                        "mangadex": r["mangadex_id"] or None,
                        "kitsu": r["kitsu_id"] or None,
                        "comick": r["comick_id"] or None,
                        "mangabaka": r["mangabaka_id"] or None,
                        "mangadot": r["mangadot_id"] or None,
                        "aniworks": r["aniworks_id"] or None,
                        "mangaupdates": r["mangaupdates_id"] or None,
                        "anime_planet": r["anime_planet_id"] or None,
                        "shikimori": r["shikimori_id"] or None,
                        "ann": r["ann_id"] or None,
                        "anidb": r["anidb_id"] or None,
                    },
                    "site_urls": {
                        "kuroiru": r["kuroiru_url"] or None,
                        "mangadex": r["mangadex_url"] or None,
                        "mangadot": r["mangadot_url"] or None,
                        "aniworks": r["aniworks_url"] or None,
                        "kitsu": r["kitsu_url"] or None,
                        "comick": r["comick_url"] or None,
                        "mangabaka": r["mangabaka_url"] or None,
                    },
                    "catalog_tier": r["catalog_tier"] if has_v2 else None,
                    "publish_ready": bool(r["publish_ready"]) if has_v2 else None,
                    "is_official": (bool(r["is_official"]) if r["is_official"] is not None else True) if has_v2 else True,
                    "franchise": ({
                        "franchise_id": r["franchise_id"],
                        "role": r["franchise_role"],
                        "is_official": bool(r["is_official"]),
                        "reading_order": r["reading_order"],
                    } if (has_v2 and r["franchise_id"]) else None),
                    "completeness": ({
                        "canonical_expected": r["canonical_expected"],
                        "inflated_reported": r["inflated_reported"],
                        "unique_numbered_chapters": r["unique_numbered_chapters"],
                        "readable_chapters": r["readable_chapters"],
                        "promo_or_empty_chapters": r["promo_or_empty_chapters"],
                        "min_ch": r["min_ch"],
                        "max_ch": r["max_ch"],
                        "starts_at_one": bool(r["starts_at_one"]),
                        "gap_count": r["gap_count"],
                        "coverage_pct": r["coverage_pct"],
                        "pages_coverage_pct": r["pages_coverage_pct"],
                        "volume_count": r["cc_volume_count"],
                        "tier_reason": r["tier_reason"],
                    } if has_v2 else None),
                    "volumes": vols_by_manga.get(r["manga_id"], []) if has_v2 else [],
                },
            }
            line_s = json.dumps(rec, ensure_ascii=False) + "\n"
            mf.write(line_s)
            n_manga += 1
            if has_v2:
                tk = r["catalog_tier"] or "METADATA_ONLY"
                tier_counts[tk] = tier_counts.get(tk, 0) + 1
                is_off = True if r["is_official"] is None else bool(r["is_official"])
                if r["publish_ready"] and is_off:
                    pf.write(line_s)
                    n_pub_ready += 1

            if not args.skip_live_match:
                if rec["mal_id"]:
                    by_mal[rec["mal_id"]] = rec
                if rec["anilist_id"]:
                    by_al[rec["anilist_id"]] = rec
                if rec["mangadex_id"]:
                    by_md[rec["mangadex_id"].lower()] = rec
                nt = norm_title(rec["title"])
                if nt and nt not in by_title:
                    by_title[nt] = rec
                nt2 = norm_title(alt_title)
                if nt2 and nt2 not in by_title:
                    by_title[nt2] = rec

    print(f"      {n_manga:,} titles written | publish_ready(official)={n_pub_ready:,} | tiers={tier_counts} | ({n_with_real_banner:,} strict wide banners, {n_kitsu_poster:,} kitsu posters, {n_kitsu_banner:,} kitsu banners)")

    if has_v2:
        print("[1b/4] Writing anihosts_franchises.jsonl ...")
        f_members = {}
        for mr in con.execute("""
            SELECT fm.franchise_id, fm.manga_id, fm.role, fm.is_official, fm.reading_order,
                   t.title, t.type, t.year, cc.catalog_tier, cc.saved_chapters, cc.canonical_expected, cc.coverage_pct
            FROM franchise_members fm
            JOIN titles t ON t.manga_id = fm.manga_id
            LEFT JOIN chapter_completeness cc ON cc.manga_id = fm.manga_id
            ORDER BY fm.franchise_id, fm.is_official DESC, fm.reading_order ASC, t.source_count DESC
        """):
            f_members.setdefault(mr["franchise_id"], []).append({
                "manga_id": mr["manga_id"],
                "title": mr["title"],
                "type": mr["type"],
                "year": mr["year"],
                "role": mr["role"],
                "is_official": bool(mr["is_official"]),
                "reading_order": mr["reading_order"],
                "catalog_tier": mr["catalog_tier"],
                "saved_chapters": mr["saved_chapters"],
                "canonical_expected": mr["canonical_expected"],
                "coverage_pct": mr["coverage_pct"],
            })
        with open(fran_path, "w", encoding="utf-8") as ff:
            for fr in con.execute("SELECT * FROM franchises ORDER BY official_count DESC, member_count DESC"):
                fid = fr["franchise_id"]
                ff.write(json.dumps({
                    "franchise_id": fid,
                    "root_manga_id": fr["root_manga_id"],
                    "title": fr["title"],
                    "member_count": fr["member_count"],
                    "official_count": fr["official_count"],
                    "spinoff_count": fr["spinoff_count"],
                    "doujinshi_count": fr["doujinshi_count"],
                    "total_readable_chapters": fr["total_readable_chapters"],
                    "members": f_members.get(fid, []),
                }, ensure_ascii=False) + "\n")
                n_franchises += 1
        print(f"      {n_franchises:,} franchise families written")

    print("[2/4] Writing anihosts_chapters.jsonl ...")
    n_chapters = 0
    with open(ch_path, "w", encoding="utf-8") as cf:
        for r in con.execute(
            "SELECT manga_id, source, chapter_id, chapter_url, volume, chapter_number, title, "
            "language, pages, has_images, image_count, scanlation_group, published_at "
            "FROM chapters ORDER BY manga_id, CAST(volume AS REAL), CAST(chapter_number AS REAL), chapter_id"
        ):
            rec = {
                "canonical_manga_id": r["manga_id"],
                "source": r["source"],
                "external_chapter_id": r["chapter_id"],
                "chapter_url": r["chapter_url"] or None,
                "volume": r["volume"] or "",
                "number": str(r["chapter_number"] or ""),
                "num_sort": parse_num_sort(r["chapter_number"]),
                "title": r["title"] or "",
                "language": r["language"] or "en",
                "page_count": int(r["image_count"] or r["pages"] or 0),
                "has_images": bool(r["has_images"]),
                "scanlation_group": r["scanlation_group"] or "",
                "published_at": r["published_at"] or "",
            }
            cf.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n_chapters += 1
    print(f"      {n_chapters:,} verified chapters written")

    print("[3/4] Writing anihosts_chapter_images.jsonl (grouped pages[] per chapter) ...")
    n_img_groups = 0
    n_pages_total = 0
    cur_key = None
    cur_pages = []
    cur_hashes = []

    def flush(out_f):
        nonlocal n_img_groups, n_pages_total
        if cur_key is None or not cur_pages:
            return
        mid, src, cid, vol, chn = cur_key
        out_f.write(json.dumps({
            "canonical_manga_id": mid,
            "source": src,
            "external_chapter_id": cid,
            "volume": vol or "",
            "number": str(chn or ""),
            "page_count": len(cur_pages),
            "pages": cur_pages,
            "url_hashes": cur_hashes,
        }, ensure_ascii=False) + "\n")
        n_img_groups += 1
        n_pages_total += len(cur_pages)

    with open(img_path, "w", encoding="utf-8") as imf:
        for r in con.execute(
            "SELECT manga_id, source, chapter_id, volume, chapter_number, page_no, image_url, url_hash "
            "FROM chapter_images ORDER BY manga_id, CAST(volume AS REAL), CAST(chapter_number AS REAL), source, chapter_id, page_no"
        ):
            key = (r["manga_id"], r["source"], r["chapter_id"], r["volume"], r["chapter_number"])
            if key != cur_key:
                flush(imf)
                cur_key = key
                cur_pages = []
                cur_hashes = []
            u = safe_https(r["image_url"])
            if u:
                cur_pages.append(u)
                cur_hashes.append(r["url_hash"] or "")
        flush(imf)
    print(f"      {n_img_groups:,} chapters with {n_pages_total:,} verified page URLs written")

    # Step 4: Match against live anihosts-manga-api records (non-destructive enrichment patch!)
    live_summary = None
    patch_path = out_dir / "anihosts_enrichment_patch.json"
    if not args.skip_live_match:
        print(f"[4/4] Fetching live records from {args.api_base}/api/manga ...")
        try:
            live_items = fetch_live_anihosts(args.api_base)
            matched = 0
            fill_mal = fill_al = fill_md = fill_kitsu_p = fill_kitsu_b = fill_p_fb = fill_b_fb = fill_banner = fill_poster = extra_ch_avail = 0
            match_methods = {"mal_id": 0, "anilist_id": 0, "mangadex_id": 0, "title": 0, "unmatched": 0}
            patches = []
            unmatched_sample = []

            for live in live_items:
                hit = None
                method = "unmatched"
                if live.get("mal_id") and int(live["mal_id"]) in by_mal:
                    hit = by_mal[int(live["mal_id"])]
                    method = "mal_id"
                elif live.get("anilist_id") and int(live["anilist_id"]) in by_al:
                    hit = by_al[int(live["anilist_id"])]
                    method = "anilist_id"
                else:
                    md_id = live.get("mangadex_id")
                    if not md_id and live.get("source_url"):
                        m = MD_UUID_RE.search(live["source_url"])
                        if m:
                            md_id = m.group(1)
                    if md_id and md_id.lower() in by_md:
                        hit = by_md[md_id.lower()]
                        method = "mangadex_id"
                    else:
                        nt = norm_title(live.get("title") or "")
                        if nt and nt in by_title:
                            hit = by_title[nt]
                            method = "title"

                match_methods[method] += 1
                if not hit:
                    if len(unmatched_sample) < 20:
                        unmatched_sample.append({"id": live["id"], "title": live.get("title"), "mal_id": live.get("mal_id"), "anilist_id": live.get("anilist_id")})
                    continue

                matched += 1
                fill = {}
                if not live.get("mal_id") and hit.get("mal_id"):
                    fill["mal_id"] = hit["mal_id"]; fill_mal += 1
                if not live.get("anilist_id") and hit.get("anilist_id"):
                    fill["anilist_id"] = hit["anilist_id"]; fill_al += 1
                if not live.get("mangadex_id") and hit.get("mangadex_id"):
                    fill["mangadex_id"] = hit["mangadex_id"]; fill_md += 1
                if not live.get("kitsu_poster_url") and hit.get("kitsu_poster_url"):
                    fill["kitsu_poster_url"] = hit["kitsu_poster_url"]; fill_kitsu_p += 1
                if not live.get("kitsu_banner_url") and hit.get("kitsu_banner_url"):
                    fill["kitsu_banner_url"] = hit["kitsu_banner_url"]; fill_kitsu_b += 1
                if not live.get("poster_url") and hit.get("poster_url"):
                    fill["poster_url"] = hit["poster_url"]; fill_poster += 1
                if not live.get("banner_url") and hit.get("banner_url"):
                    fill["banner_url"] = hit["banner_url"]; fill_banner += 1
                if not live.get("poster_fallback") and (hit.get("poster_url") or hit.get("poster_fallback")):
                    # Prefer catalog primary poster if different from live R2 URL, else catalog fallback
                    fb = hit.get("poster_fallback") or hit.get("poster_url")
                    if fb and fb != live.get("poster_url"):
                        fill["poster_fallback"] = fb; fill_p_fb += 1
                if not live.get("banner_fallback") and (hit.get("banner_url") or hit.get("banner_fallback")):
                    fb = hit.get("banner_url") or hit.get("banner_fallback")
                    if fb and fb != live.get("banner_url"):
                        fill["banner_fallback"] = fb; fill_b_fb += 1

                if int(hit.get("chapter_count") or 0) > int(live.get("chapter_count") or 0):
                    extra_ch_avail += 1

                patches.append({
                    "anihosts_id": live["id"],
                    "title": live.get("title"),
                    "match_method": method,
                    "canonical_id": hit["canonical_id"],
                    "fill_missing_fields": fill,
                    "extra_ids": {k: v for k, v in hit["ext"]["mapping_ids"].items() if v is not None},
                    "has_real_wide_banner": hit["ext"]["has_real_wide_banner"],
                    "live_chapter_count": int(live.get("chapter_count") or 0),
                    "catalog_verified_chapters": int(hit.get("chapter_count") or 0),
                    "catalog_verified_image_urls": int(hit["ext"]["saved_image_urls"] or 0),
                    "preserve_r2_urls": True,
                })

            live_summary = {
                "api_base": args.api_base,
                "live_total": len(live_items),
                "matched": matched,
                "match_rate_pct": round((matched / max(1, len(live_items))) * 100, 2),
                "match_methods": match_methods,
                "fields_ready_to_fill": {
                    "mal_id": fill_mal,
                    "anilist_id": fill_al,
                    "mangadex_id": fill_md,
                    "kitsu_poster_url": fill_kitsu_p,
                    "kitsu_banner_url": fill_kitsu_b,
                    "poster_url": fill_poster,
                    "banner_url": fill_banner,
                    "poster_fallback": fill_p_fb,
                    "banner_fallback": fill_b_fb,
                    "titles_with_more_verified_chapters": extra_ch_avail,
                },
                "unmatched_sample": unmatched_sample,
            }
            patch_path.write_text(
                json.dumps({"summary": live_summary, "patches": patches}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            print(f"      Matched {matched}/{len(live_items)} live titles ({live_summary['match_rate_pct']}%) | fill mangadex_id={fill_md}, kitsu_poster={fill_kitsu_p}, poster_fb={fill_p_fb}, banner_fb={fill_b_fb}")
        except Exception as exc:
            live_summary = {"error": str(exc)}
            print(f"      Live match skipped/error: {exc}")

    con.close()

    files_meta = {}
    for fn in ("anihosts_manga.jsonl", "anihosts_publish_ready.jsonl", "anihosts_franchises.jsonl", "anihosts_chapters.jsonl", "anihosts_chapter_images.jsonl", "anihosts_schema.sql"):
        fp = out_dir / fn
        if fp.exists():
            files_meta[fn] = {
                "bytes": fp.stat().st_size,
                "mb": round(fp.stat().st_size / (1024 * 1024), 2),
                "sha256": sha256_file(fp),
            }
    if patch_path.exists():
        files_meta[patch_path.name] = {
            "bytes": patch_path.stat().st_size,
            "mb": round(patch_path.stat().st_size / (1024 * 1024), 2),
            "sha256": sha256_file(patch_path),
        }

    manifest = {
        "bundle_version": "2.0.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "build_seconds": round(time.monotonic() - t0, 2),
        "target_api": args.api_base,
        "source_catalog_db": str(args.catalog_db),
        "source_catalog_audit": audit,
        "counts": {
            "manga_titles": n_manga,
            "publish_ready_official": n_pub_ready,
            "franchises": n_franchises,
            "tiers": tier_counts,
            "strict_real_wide_banners": n_with_real_banner,
            "kitsu_posters": n_kitsu_poster,
            "kitsu_banners": n_kitsu_banner,
            "verified_chapters": n_chapters,
            "chapters_with_pages": n_img_groups,
            "verified_page_urls": n_pages_total,
            "duplicate_image_hashes_final": int(audit.get("duplicate_image_hashes_final", 0)),
        },
        "live_enrichment_match": live_summary,
        "files": files_meta,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"\nDONE in {manifest['build_seconds']}s -> {out_dir}")


if __name__ == "__main__":
    main()


