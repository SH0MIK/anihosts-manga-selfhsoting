#!/usr/bin/env python3
"""
ANIME-PLANET EXPORTER IMPORTER (for ANIMEXTRON v4.1 browser JSON / CSV export)
Because anime-planet.com is gated by Cloudflare managed challenge (cf-mitigated=challenge),
run your existing browser script on https://www.anime-planet.com/manga/, export JSON or CSV,
and import it cleanly here into animeplanet.db (strict poster vs wide-banner separation!).

Usage:
  python import_animeplanet.py --input "D:/Anihosts-Storage/Downloads/anime-planet-manga-2026-12-20.json"
"""

import argparse
import csv
import json
import sqlite3
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import config  # noqa: E402

DEFAULT_DB = config.ANIMEPLANET_DB

SCHEMA = """
CREATE TABLE IF NOT EXISTS manga (
    slug TEXT PRIMARY KEY,
    ap_id INTEGER,
    title TEXT,
    alt_titles_json TEXT DEFAULT '[]',
    url TEXT,
    type TEXT,
    status TEXT,
    year INTEGER,
    volumes INTEGER,
    chapters INTEGER,
    rating REAL,
    votes INTEGER,
    rank INTEGER,
    genres_json TEXT DEFAULT '[]',
    authors_json TEXT DEFAULT '[]',
    publishers_json TEXT DEFAULT '[]',
    description TEXT,
    poster TEXT,
    has_poster INTEGER DEFAULT 0,
    poster_source TEXT,
    banner TEXT,
    has_real_banner INTEGER DEFAULT 0,
    banner_source TEXT,
    mal_id INTEGER,
    anilist_id INTEGER,
    kitsu_id TEXT,
    mangaupdates_id TEXT,
    mangadex_id TEXT,
    ann_id TEXT,
    novelupdates_id TEXT,
    external_links_json TEXT DEFAULT '[]',
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_ap_mal ON manga(mal_id);
CREATE INDEX IF NOT EXISTS idx_ap_al ON manga(anilist_id);
CREATE INDEX IF NOT EXISTS idx_ap_md ON manga(mangadex_id);
"""


def to_int(v):
    try:
        return int(str(v).strip()) if v not in (None, "", "null") else None
    except ValueError:
        return None


def to_float(v):
    try:
        return float(str(v).strip()) if v not in (None, "", "null") else None
    except ValueError:
        return None


def to_list(v):
    if isinstance(v, list):
        return [str(x).strip() for x in v if x]
    if isinstance(v, str) and v.strip():
        return [x.strip() for x in v.split("|") if x.strip()]
    return []


def load_rows(path: Path) -> list[dict]:
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, list) else data.get("records", [])
    rows = []
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
        for r in csv.DictReader(f):
            r["ids"] = {
                k: r.get(k) or None
                for k in ("mal", "anilist", "kitsu", "mangaupdates", "mangadex", "ann", "novelupdates")
            }
            rows.append(r)
    return rows


def main():
    p = argparse.ArgumentParser(description="Import Anime-Planet browser JSON/CSV export into animeplanet.db")
    p.add_argument("--input", type=Path, default=config.INPUT_DIR / "anime-planet-manga-2026-12-20.json")
    p.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = p.parse_args()

    rows = load_rows(args.input)
    args.db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(args.db))
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)

    n = real_b = with_p = with_ids = 0
    for r in rows:
        slug = (r.get("slug") or "").strip()
        if not slug:
            continue
        poster = (r.get("poster") or r.get("anilistCover") or "").strip()
        # Filter placeholder images from posters too
        if "default-manga" in poster or "default-anime" in poster:
            poster = ""
        # STRICT wide banner verification: reject /primary/ portraits, placeholders, and wrong-slug thumbnails!
        raw_b = (r.get("banner") or r.get("anilistBanner") or "").strip()
        is_garbage_b = (
            not raw_b
            or raw_b == poster
            or "/primary/" in raw_b
            or "default-manga" in raw_b
            or "default-anime" in raw_b
            or ("anime-planet.com" in raw_b and slug not in raw_b)
        )
        has_real = not is_garbage_b
        banner = raw_b if has_real else ""
        ids = r.get("ids") or {}
        mal = to_int(ids.get("mal"))
        al = to_int(ids.get("anilist"))
        md = (ids.get("mangadex") or "").strip() or None
        ki = (ids.get("kitsu") or "").strip() or None
        mu = (ids.get("mangaupdates") or "").strip() or None
        ann = (ids.get("ann") or "").strip() or None
        nu = (ids.get("novelupdates") or "").strip() or None
        if poster:
            with_p += 1
        if has_real:
            real_b += 1
        if any((mal, al, md, ki, mu, ann)):
            with_ids += 1

        con.execute("""
            INSERT INTO manga VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)
            ON CONFLICT(slug) DO UPDATE SET
                ap_id=COALESCE(excluded.ap_id, manga.ap_id),
                title=excluded.title, alt_titles_json=excluded.alt_titles_json,
                type=excluded.type, status=excluded.status, year=excluded.year,
                volumes=excluded.volumes, chapters=excluded.chapters,
                rating=excluded.rating, votes=excluded.votes, rank=excluded.rank,
                genres_json=excluded.genres_json, authors_json=excluded.authors_json,
                publishers_json=excluded.publishers_json, description=excluded.description,
                poster=CASE WHEN excluded.poster!='' THEN excluded.poster ELSE manga.poster END,
                has_poster=CASE WHEN excluded.poster!='' THEN 1 ELSE manga.has_poster END,
                banner=CASE WHEN excluded.has_real_banner=1 THEN excluded.banner ELSE manga.banner END,
                has_real_banner=MAX(manga.has_real_banner, excluded.has_real_banner),
                mal_id=COALESCE(excluded.mal_id, manga.mal_id),
                anilist_id=COALESCE(excluded.anilist_id, manga.anilist_id),
                kitsu_id=COALESCE(excluded.kitsu_id, manga.kitsu_id),
                mangaupdates_id=COALESCE(excluded.mangaupdates_id, manga.mangaupdates_id),
                mangadex_id=COALESCE(excluded.mangadex_id, manga.mangadex_id),
                ann_id=COALESCE(excluded.ann_id, manga.ann_id),
                novelupdates_id=COALESCE(excluded.novelupdates_id, manga.novelupdates_id),
                updated_at=CURRENT_TIMESTAMP
        """, (
            slug, to_int(r.get("apId")), r.get("title") or slug,
            json.dumps(to_list(r.get("altTitles")), ensure_ascii=False),
            r.get("url") or f"https://www.anime-planet.com/manga/{slug}",
            r.get("type") or "", r.get("status") or "", to_int(r.get("year")),
            to_int(r.get("volumes")), to_int(r.get("chapters")),
            to_float(r.get("rating")), to_int(r.get("votes")), to_int(r.get("rank")),
            json.dumps(to_list(r.get("genres")), ensure_ascii=False),
            json.dumps(to_list(r.get("authors")), ensure_ascii=False),
            json.dumps(to_list(r.get("publishers")), ensure_ascii=False),
            (r.get("description") or "")[:1500],
            poster, 1 if poster else 0, r.get("posterSource") or "",
            banner, 1 if has_real else 0, r.get("bannerSource") or ("anilist" if (has_real and r.get("anilistBanner")) else ""),
            mal, al, ki, mu, md, ann, nu,
            json.dumps(to_list(r.get("externalLinks")), ensure_ascii=False),
        ))
        n += 1

    con.commit()
    total = con.execute("SELECT COUNT(*) FROM manga").fetchone()[0]
    con.close()
    print(f"Imported {n:,} Anime-Planet rows into {args.db} (total={total:,}, posters={with_p:,}, real_wide_banners={real_b:,}, with_external_ids={with_ids:,})")


if __name__ == "__main__":
    main()
