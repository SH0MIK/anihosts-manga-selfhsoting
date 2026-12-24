#!/usr/bin/env python3
"""Sync MangaDot SQLite DB into unified kuroiru_master.db (site_mappings + unified CSV)."""

import argparse
import csv
import json
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path

MANGADOT_BASE = "https://mangadot.net"

SCHEMA_EXTRA = """
CREATE TABLE IF NOT EXISTS site_mappings (
    manga_id TEXT NOT NULL,
    source TEXT NOT NULL,
    external_id TEXT DEFAULT '',
    external_url TEXT DEFAULT '',
    extra_json TEXT DEFAULT '{}',
    updated_at TEXT DEFAULT '',
    PRIMARY KEY (manga_id, source)
);
CREATE INDEX IF NOT EXISTS idx_map_src ON site_mappings(source);
"""


def abs_url(path: str) -> str:
    if not path:
        return ""
    s = str(path).strip()
    if s.startswith("http://") or s.startswith("https://"):
        return s
    if s.startswith("/"):
        return f"{MANGADOT_BASE}{s}"
    return f"{MANGADOT_BASE}/{s}"


def parse_json_list(val) -> list:
    if isinstance(val, list):
        return [str(x) for x in val if x]
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            if isinstance(parsed, list):
                return [str(x) for x in parsed if x]
        except Exception:
            return [val.strip()]
    return []


def extract_flat_tags(raw_tags) -> list:
    out = []
    if not isinstance(raw_tags, list):
        return out
    for grp in raw_tags:
        if isinstance(grp, str):
            out.append(grp)
        elif isinstance(grp, dict):
            for t in grp.get("tags") or []:
                if isinstance(t, dict) and t.get("name") and not t.get("is_adult"):
                    out.append(str(t["name"]))
                elif isinstance(t, str):
                    out.append(t)
    return list(dict.fromkeys(out))[:15]


def map_country_type(country: str) -> str:
    c = (country or "").upper()
    if c == "KR":
        return "Manhwa"
    if c in ("CN", "TW", "HK"):
        return "Manhua"
    return "Manga"


def map_status(raw: str) -> str:
    s = (raw or "").strip().lower()
    if s in ("ongoing", "releasing"):
        return "RELEASING"
    if s in ("completed", "finished"):
        return "FINISHED"
    if s in ("hiatus", "on hiatus"):
        return "HIATUS"
    if s in ("cancelled", "canceled", "dropped"):
        return "CANCELLED"
    return (raw or "UNKNOWN").upper()


def parse_score(raw):
    try:
        v = float(raw)
        return round(v, 1) if v > 0 else None
    except (TypeError, ValueError):
        return None


def sync(master_db: Path, mangadot_db: Path, export_csv_path: Path = None):
    t0 = time.monotonic()
    mc = sqlite3.connect(str(master_db), timeout=30)
    mc.row_factory = sqlite3.Row
    mc.execute("PRAGMA journal_mode=WAL")
    mc.execute("PRAGMA synchronous=NORMAL")
    mc.executescript(SCHEMA_EXTRA)

    # Index existing master records
    idx_al = {}
    idx_mal = {}
    idx_md = {}
    existing = {}
    for r in mc.execute(
        "SELECT id, mal_id, anilist_id, mangadex_id, poster, banner, banner_source, "
        "description, author, year, score, genres, tags, synonyms, total_chapters, kuroiru_url FROM manga"
    ):
        rec = dict(r)
        existing[rec["id"]] = rec
        if rec["anilist_id"]:
            idx_al[int(rec["anilist_id"])] = rec["id"]
        if rec["mal_id"]:
            idx_mal[int(rec["mal_id"])] = rec["id"]
        if rec["mangadex_id"]:
            idx_md[str(rec["mangadex_id"])] = rec["id"]

    # Ensure existing Kuroiru rows are marked in site_mappings (only once / idempotent)
    now_iso = datetime.now().isoformat()
    kuro_rows = []
    known_kuro = {
        r[0] for r in mc.execute("SELECT manga_id FROM site_mappings WHERE source='kuroiru'")
    }
    for rid, rec in existing.items():
        if rid.startswith("mdot_") or rid in known_kuro:
            continue
        kuro_rows.append((
            rid,
            "kuroiru",
            str(rec.get("mal_id") or rec.get("anilist_id") or rid),
            rec.get("kuroiru_url") or "",
            "{}",
            now_iso,
        ))
    if kuro_rows:
        mc.executemany(
            """INSERT OR IGNORE INTO site_mappings
               (manga_id, source, external_id, external_url, extra_json, updated_at)
               VALUES (?,?,?,?,?,?)""",
            kuro_rows,
        )
        mc.commit()

    # Load MangaDot records
    dc = sqlite3.connect(f"file:{mangadot_db.as_posix()}?mode=ro", uri=True, timeout=30)
    md_rows = dc.execute("SELECT id, title, metadata FROM manga WHERE status='completed'").fetchall()
    dc.close()

    matched = 0
    inserted = 0
    map_batch = []
    insert_batch = []

    for mdot_id, mdot_title, raw_meta in md_rows:
        try:
            meta = json.loads(raw_meta or "{}")
        except Exception:
            continue

        al_id = int(meta["anilist_id"]) if meta.get("anilist_id") else None
        mal_id = int(meta["mal_id"]) if meta.get("mal_id") else None
        dex_id = str(meta["mangadex_id"]) if meta.get("mangadex_id") else None

        target_id = None
        if al_id and al_id in idx_al:
            target_id = idx_al[al_id]
        elif mal_id and mal_id in idx_mal:
            target_id = idx_mal[mal_id]
        elif dex_id and dex_id in idx_md:
            target_id = idx_md[dex_id]
        elif f"mdot_{mdot_id}" in existing:
            target_id = f"mdot_{mdot_id}"

        poster = abs_url(meta.get("photo") or "")
        banner = abs_url(meta.get("banner_image") or "")
        authors = parse_json_list(meta.get("authors"))
        artists = parse_json_list(meta.get("artists"))
        author_str = ", ".join(list(dict.fromkeys(authors + artists))[:2])
        genres = parse_json_list(meta.get("genres"))
        tags = extract_flat_tags(meta.get("tags"))
        syns = parse_json_list(meta.get("alt_titles"))[:8]
        score = parse_score(meta.get("rating"))
        year = str(meta.get("year") or "")
        status = map_status(meta.get("status"))
        desc = " ".join(str(meta.get("description") or "").split())[:650]
        mdot_url = f"{MANGADOT_BASE}/manga/{mdot_id}"

        extra = {
            "kitsu_id": meta.get("kitsu_id"),
            "mangaupdates_id": meta.get("mangaupdates_id"),
            "anime_planet_id": meta.get("anime_planet_id"),
            "ann_id": meta.get("ann_id"),
            "shikimori_id": meta.get("shikimori_id"),
            "mangabaka_id": meta.get("mangabaka_id"),
            "chapter_count": meta.get("chapter_count") or 0,
            "latest_chapter_number": meta.get("latest_chapter_number"),
            "chapter_languages": meta.get("chapter_languages") or [],
            "content_rating": meta.get("content_rating"),
            "source_url": meta.get("source_url"),
            "view_count": meta.get("view_count"),
            "rating": score,
            "rating_count": meta.get("rating_count"),
            "photo": poster,
            "banner_image": banner,
        }

        if target_id and target_id in existing:
            cur = existing[target_id]
            updates = {}
            if not cur.get("mal_id") and mal_id:
                updates["mal_id"] = mal_id
            if not cur.get("anilist_id") and al_id:
                updates["anilist_id"] = al_id
            if not cur.get("mangadex_id") and dex_id:
                updates["mangadex_id"] = dex_id
            if not cur.get("poster") and poster:
                updates["poster"] = poster
            if banner and cur.get("banner_source") not in ("AniList", "Kitsu"):
                updates["banner"] = banner
                updates["banner_source"] = "MangaDot"
            if not cur.get("description") and desc:
                updates["description"] = desc
            if not cur.get("author") and author_str:
                updates["author"] = author_str
            if not cur.get("year") and year:
                updates["year"] = year
            if not cur.get("score") and score:
                updates["score"] = score
            if updates:
                sets = ", ".join(f"{k}=?" for k in updates)
                mc.execute(
                    f"UPDATE manga SET {sets}, updated_at=? WHERE id=?",
                    [*updates.values(), now_iso, target_id],
                )
                cur.update(updates)
            matched += 1
        else:
            target_id = f"mdot_{mdot_id}"
            insert_batch.append((
                target_id,
                mal_id,
                al_id,
                dex_id,
                meta.get("title") or mdot_title or f"MangaDot #{mdot_id}",
                meta.get("title") or mdot_title or "",
                meta.get("title_romanized") or "",
                meta.get("title_native") or "",
                json.dumps(syns, ensure_ascii=False),
                map_country_type(meta.get("country_of_origin")),
                json.dumps(genres, ensure_ascii=False),
                json.dumps(tags, ensure_ascii=False),
                author_str,
                year,
                status,
                score,
                0,
                int(meta.get("chapter_count") or 0),
                poster,
                banner or poster,
                "MangaDot" if banner else ("PosterFallback" if poster else ""),
                desc,
                "{}",
                f"https://kuroiru.co/manga/{mal_id}" if mal_id else "",
                f"https://mangadex.org/title/{dex_id}" if dex_id else "",
                "[]",
                now_iso,
            ))
            existing[target_id] = {"id": target_id, "mal_id": mal_id, "anilist_id": al_id, "mangadex_id": dex_id}
            if al_id:
                idx_al[al_id] = target_id
            if mal_id:
                idx_mal[mal_id] = target_id
            if dex_id:
                idx_md[dex_id] = target_id
            inserted += 1

        map_batch.append((
            target_id,
            "mangadot",
            str(mdot_id),
            mdot_url,
            json.dumps(extra, ensure_ascii=False),
            now_iso,
        ))

    if insert_batch:
        mc.executemany(
            """INSERT OR IGNORE INTO manga (
                id, mal_id, anilist_id, mangadex_id, title, title_en,
                title_romaji, title_native, synonyms, type, genres, tags,
                author, year, status, score, total_volumes, total_chapters,
                poster, banner, banner_source, description, volume_breakdown,
                kuroiru_url, mangadex_url, chapters_json, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            insert_batch,
        )
    if map_batch:
        mc.executemany(
            """INSERT OR REPLACE INTO site_mappings
               (manga_id, source, external_id, external_url, extra_json, updated_at)
               VALUES (?,?,?,?,?,?)""",
            map_batch,
        )
    mc.commit()

    print(
        f"Sync done in {time.monotonic()-t0:.2f}s | "
        f"MangaDot processed={len(md_rows):,} | matched={matched:,} | new_inserted={inserted:,} | "
        f"master_total={len(existing):,}"
    )

    if export_csv_path:
        export_combined_csv(mc, export_csv_path)

    mc.close()


def export_combined_csv(mc: sqlite3.Connection, out_path: Path):
    t0 = time.monotonic()
    mappings = {}
    for manga_id, src, ext_id, ext_url, extra_json in mc.execute(
        "SELECT manga_id, source, external_id, external_url, extra_json FROM site_mappings"
    ):
        d = mappings.setdefault(manga_id, {})
        try:
            extra = json.loads(extra_json or "{}")
        except Exception:
            extra = {}
        d[src] = {"id": ext_id, "url": ext_url, "extra": extra}

    headers = [
        "ID", "Sources", "MAL_ID", "AniList_ID", "MangaDex_ID",
        "MangaDot_ID", "MangaDot_URL",
        "Kitsu_ID", "MangaUpdates_ID", "AnimePlanet_ID", "Shikimori_ID", "ANN_ID", "MangaBaka_ID",
        "Title", "Title_En", "Title_Romaji", "Title_Native", "Synonyms",
        "Type", "Genres", "Tags", "Author", "Year", "Status", "Score",
        "Volumes", "Chapters_Count", "MangaDot_Chapters", "Chapters_With_Images", "Chapter_Image_URLs_Count",
        "Poster", "Banner", "Banner_Source",
        "Kuroiru_URL", "MangaDex_URL", "Description",
        "Volume_Breakdown", "Chapters_JSON",
    ]
    count = 0
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, quoting=csv.QUOTE_ALL)
        w.writerow(headers)
        for r in mc.execute("SELECT * FROM manga"):
            count += 1
            m = mappings.get(r["id"], {})
            sources = "+".join(sorted(m.keys())) or ("mangadot" if str(r["id"]).startswith("mdot_") else "kuroiru")
            mdot = m.get("mangadot") or {}
            ex = mdot.get("extra") or {}
            try:
                chaps = json.loads(r["chapters_json"] or "[]")
            except Exception:
                chaps = []
            c_img = sum(1 for c in chaps if c.get("image_urls"))
            i_cnt = sum(len(c.get("image_urls") or []) for c in chaps)
            try:
                genres = ", ".join(json.loads(r["genres"] or "[]"))
            except Exception:
                genres = ""
            try:
                tags = ", ".join(json.loads(r["tags"] or "[]"))
            except Exception:
                tags = ""
            try:
                syns = ", ".join(json.loads(r["synonyms"] or "[]"))
            except Exception:
                syns = ""
            w.writerow([
                r["id"], sources, r["mal_id"] or "", r["anilist_id"] or "", r["mangadex_id"] or "",
                mdot.get("id", ""), mdot.get("url", ""),
                ex.get("kitsu_id") or "", ex.get("mangaupdates_id") or "", ex.get("anime_planet_id") or "",
                ex.get("shikimori_id") or "", ex.get("ann_id") or "", ex.get("mangabaka_id") or "",
                r["title"], r["title_en"], r["title_romaji"], r["title_native"], syns,
                r["type"], genres, tags, r["author"], r["year"], r["status"],
                r["score"] if r["score"] is not None else "",
                r["total_volumes"], len(chaps), ex.get("chapter_count") or "", c_img, i_cnt,
                r["poster"], r["banner"], r["banner_source"],
                r["kuroiru_url"], r["mangadex_url"], r["description"],
                r["volume_breakdown"] or "{}", r["chapters_json"] or "[]",
            ])
    mb = os.path.getsize(out_path) / (1024 * 1024)
    print(f"Combined CSV saved: {out_path} ({count:,} rows, {mb:.1f} MB) in {time.monotonic()-t0:.1f}s")


def main():
    p = argparse.ArgumentParser(description="Sync MangaDot DB into unified Kuroiru+MangaDot Master DB")
    p.add_argument("--master-db", type=Path, required=True)
    p.add_argument("--mangadot-db", type=Path, required=True)
    p.add_argument("--export-csv", type=Path, default=None)
    args = p.parse_args()
    sync(args.master_db.resolve(), args.mangadot_db.resolve(), args.export_csv)


if __name__ == "__main__":
    main()
