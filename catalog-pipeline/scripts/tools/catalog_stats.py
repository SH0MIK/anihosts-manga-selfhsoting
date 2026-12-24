#!/usr/bin/env python3
"""Print exact summary and strict API-readiness funnel for output/catalog_master.db."""

import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BASE_DIR))
import config  # noqa: E402


def main():
    if not config.CATALOG_DB.exists():
        print(f"Catalog DB not found: {config.CATALOG_DB}")
        return 1

    m = sqlite3.connect(f"file:{config.CATALOG_DB.as_posix()}?mode=ro", uri=True, timeout=15)

    def cnt(where):
        return m.execute(f"""
            SELECT COUNT(*)
            FROM titles t
            JOIN mappings mp ON mp.manga_id = t.manga_id
            JOIN chapter_completeness cc ON cc.manga_id = t.manga_id
            WHERE {where}
        """).fetchone()[0]

    p = "t.primary_poster IS NOT NULL AND t.primary_poster != ''"
    mal = "mp.mal_id IS NOT NULL AND mp.mal_id != ''"
    wb = "t.has_real_wide_banner = 1"
    any_b = "(t.has_real_wide_banner = 1 OR (t.poster_as_banner_fallback IS NOT NULL AND t.poster_as_banner_fallback != ''))"
    ch = "t.saved_chapters > 0"
    img = "t.chapters_with_images > 0"
    pub = "cc.publish_ready = 1"
    off = "NOT EXISTS (SELECT 1 FROM franchise_members fm WHERE fm.manga_id = t.manga_id AND fm.is_official = 0)"
    ch_vol = "cc.volume_count > 0"
    gold = "cc.catalog_tier = 'GOLD_READY'"

    print(f"=== CATALOG SUMMARY: {config.CATALOG_DB} ===")
    for k in (
        "generated_at", "total_unique_manga", "posters_covered", "real_wide_banners",
        "total_verified_chapters", "chapters_with_images", "total_verified_image_urls",
        "franchises_count", "volumes_count", "tier_gold_ready", "tier_silver_complete",
        "publish_ready_total", "duplicate_image_hashes_final", "bad_urls_skipped",
    ):
        row = m.execute("SELECT value FROM audit WHERE key=?", (k,)).fetchone()
        if row:
            print(f"  {k:30s}: {row[0]}")

    print("\n=== STRICT API-READINESS FUNNEL ===")
    print(f"  Poster + MAL_ID                                      : {cnt(f'{p} AND {mal}'):>7,}")
    print(f"  Poster + REAL Wide Banner + MAL_ID                   : {cnt(f'{p} AND {wb} AND {mal}'):>7,}")
    print(f"  Poster + Banner(real/fb) + MAL_ID + saved ch         : {cnt(f'{p} AND {any_b} AND {mal} AND {ch}'):>7,}")
    print(f"  Poster + Banner(real/fb) + MAL_ID + PUBLISH_READY    : {cnt(f'{p} AND {any_b} AND {mal} AND {pub} AND {off}'):>7,}")
    print(f"  Poster + Banner(real/fb) + MAL_ID + PUB + real vols  : {cnt(f'{p} AND {any_b} AND {mal} AND {pub} AND {off} AND {ch_vol}'):>7,}")
    print(f"  Poster + Banner(real/fb) + MAL_ID + saved imgs       : {cnt(f'{p} AND {any_b} AND {mal} AND {img}'):>7,}")
    print(f"  STRICT GOLD_READY + MAL_ID (official)                : {cnt(f'{p} AND {wb} AND {mal} AND {gold} AND {off}'):>7,}")
    print(f"  STRICT GOLD_READY + MAL_ID + real vols (official)    : {cnt(f'{p} AND {wb} AND {mal} AND {gold} AND {ch_vol} AND {off}'):>7,}")
    print(f"  ALL sources PUBLISH_READY (official, incl Webtoons)  : {cnt(f'{p} AND {any_b} AND {pub} AND {off}'):>7,}")

    m.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
