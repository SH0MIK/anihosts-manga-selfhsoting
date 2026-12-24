#!/usr/bin/env python3
"""Run PRAGMA quick_check and row counts across all SQLite DBs in catalog-pipeline."""

import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BASE_DIR))
import config  # noqa: E402


DBS = [
    ("output/catalog_master.db", config.CATALOG_DB, "SELECT COUNT(*) FROM titles"),
    ("data/kuroiru_master.db", config.KUROIRU_DB, "SELECT COUNT(*) FROM manga"),
    ("data/mangadot.db", config.MANGADOT_DB, "SELECT COUNT(*) FROM manga"),
    ("data/mangadot_chapters.db", config.MANGADOT_CH_DB, "SELECT COUNT(*) FROM manga_ch_status"),
    ("data/aniworks.db", config.ANIWORKS_DB, "SELECT COUNT(*) FROM manga"),
    ("data/webtoons.db", config.WEBTOONS_DB, "SELECT COUNT(*) FROM manga"),
    ("data/atsu.db", config.ATSU_DB, "SELECT COUNT(*) FROM manga"),
    ("data/animeplanet.db", config.ANIMEPLANET_DB, "SELECT COUNT(*) FROM manga"),
    ("data/mangadex_images_patch.db", config.MD_IMG_PATCH_DB, "SELECT COUNT(*) FROM chapter_images"),
    ("data/mangadex_chapters_patch.db", config.MD_CH_PATCH_DB, "SELECT COUNT(*) FROM manga_chapters"),
]


def main():
    all_ok = True
    print(f"Checking SQLite databases under: {BASE_DIR}\n")
    for label, path, sql in DBS:
        if not path.exists():
            print(f"MISSING  {label:32s}")
            all_ok = False
            continue
        try:
            con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=15)
            chk = con.execute("PRAGMA quick_check").fetchone()[0]
            cnt = con.execute(sql).fetchone()[0]
            con.close()
            wal = path.with_name(path.name + "-wal")
            wal_mb = wal.stat().st_size / (1024 * 1024) if wal.exists() else 0.0
            size_mb = path.stat().st_size / (1024 * 1024)
            status = "OK" if chk == "ok" else "BAD"
            print(f"{status:7s}  {label:32s} | {size_mb:7.1f} MB | wal={wal_mb:5.1f} MB | rows={cnt:>7,} | quick_check={chk}")
            if chk != "ok":
                all_ok = False
        except Exception as exc:
            print(f"ERR      {label:32s} | {exc}")
            all_ok = False

    print("\nOVERALL:", "100% HEALTHY - ZERO CORRUPTION" if all_ok else "ISSUES DETECTED")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
