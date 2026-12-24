# Folder Structure & Safety Map (`D:\Anihosts-Manga`)

**Snapshot Date:** `2026-12-22` · **Policy:** Zero deletions — legacy archives, D1 schemas, and operational handoffs are preserved verbatim.

```text
D:\Anihosts-Manga\                                (~7.20 GB total)
├── README.md                                     Current master overview & quick commands
├── AGENTS.md                                     AI agent workspace rules & boundaries
├── OPERATIONS.md                                 Node.js offline archive operator guide
├── package.json                                  Node.js scripts (check/start/audit/plan/dashboard)
├── .gitignore                                    Excludes data/, *.db, *.sqlite*, *.csv, *.jsonl, *.log, *.zip
├── Anihosts-CSV.zip.chatgptdownload              321.98 MB — original raw download (DO NOT DELETE)
│
├── docs/                                         Central documentation
│   ├── HANDOFF_VM3_2026-12-19.md                 Exact SHA-256 backup of original Dec 19 VM3 handoff README
│   ├── FOLDER_STRUCTURE.md                       This file (layout + safety tags)
│   └── DATA_COMPARISON.md                        Live D1 vs Legacy CSV vs New 9-Source Catalog
│
├── catalog-pipeline/                             5.61 GB — PRIMARY 9-SOURCE PYTHON PIPELINE
│   ├── config.py                                 Central relative path configuration
│   ├── requirements.txt                          aiohttp, aiosqlite, httpx, rich
│   ├── run.ps1                                   One-command PowerShell launcher (menu 1-8)
│   ├── README.md                                 Pipeline documentation
│   ├── logs/                                     Future runtime logs
│   ├── scripts/
│   │   ├── extractors/                           8 source extractors/importers
│   │   │   ├── kuroiru_tracker.py                AniList + MangaDex + Kitsu crawler
│   │   │   ├── mangadot_extractor.py             MangaDot metadata extractor
│   │   │   ├── mangadot_chapters_extractor.py    MangaDot EN chapter-list extractor ([cf_gated] flagged)
│   │   │   ├── aniworks_extractor.py             AniWorks metadata + real 1920px wide banners
│   │   │   ├── aniworks_enrich_chapters.py       AniWorks chapter enricher
│   │   │   ├── atsu_extractor.py                 Atsu.moe (9 exact IDs + wide banners)
│   │   │   ├── webtoons_extractor.py             Webtoons EN Originals (17 genres + JPG page URLs)
│   │   │   └── import_animeplanet.py             Anime-Planet JSON importer (strict metadata-only)
│   │   ├── backfill/
│   │   │   ├── backfill_gold_images.py           Priority MangaDex image URL backfill (<=250 ch cap)
│   │   │   └── backfill_md_chapters.py           Priority MangaDex missing chapter-list backfill (<=250 ch cap)
│   │   ├── pipeline/
│   │   │   ├── rebuild_unified_catalog.py        Zero-mixing atomic merge -> output/catalog_master.db + 5 CSVs
│   │   │   ├── enrich_catalog_v2.py              Franchises, subparts, volumes, readiness tiers
│   │   │   ├── live_catalog_sync.py              9-DB continuous auto-sync daemon (5-min interval)
│   │   │   ├── export_anihosts_bundle.py         Exports output/anihosts_integration/ bundle
│   │   │   └── sync_combined.py                  Legacy Kuroiru+MangaDot sync helper (dashboard button)
│   │   ├── dashboard/
│   │   │   └── dashboard.py                      Live web UI (http://127.0.0.1:8787) + /img proxy
│   │   ├── proxy/
│   │   │   └── worker_v5.js                      Cloudflare Worker v5.1 (Singleflight + Edge Cache + SWR)
│   │   └── tools/
│   │       ├── integrity_check_all.py            PRAGMA quick_check across all 10 SQLite DBs
│   │       └── catalog_stats.py                  Exact summary + strict MAL/Banner/Volumes funnel
│   ├── data/                                     All 9 clean single-file source SQLite DBs (DO NOT DELETE)
│   │   ├── kuroiru_master.db                     600.4 MB — 117,423 rows
│   │   ├── aniworks.db                           302.2 MB — 85,568 rows
│   │   ├── mangadot.db                           197.9 MB — 46,038 rows
│   │   ├── mangadot_chapters.db                  187.4 MB — 46,036 manga statuses (1,659,289 EN ch)
│   │   ├── webtoons.db                           127.0 MB — 2,329 series (127,461 ep, 753,789 JPG URLs)
│   │   ├── mangadex_images_patch.db               69.7 MB — 15,664 rows (15,449 w/ 388,303 URLs)
│   │   ├── atsu.db                                20.8 MB — 15,408 rows
│   │   ├── mangadex_chapters_patch.db             15.6 MB — 19,564 checked (2,146 filled)
│   │   ├── animeplanet.db                          8.1 MB — 19,211 rows (metadata-only)
│   │   └── drive_sources/                        Static reference dumps (kitsu.json, comick.jsonl, mangabaka.csv)
│   └── output/                                   FINAL ATOMIC CATALOG OUTPUT
│       ├── catalog_master.db                     1,330.6 MB — normalized SQLite + FTS5 + 10 tables
│       ├── 01_titles_metadata.csv                105.3 MB
│       ├── 02_mapping_ids.csv                     41.2 MB — 13 IDs + 7 site URLs
│       ├── 03_media_posters_banners.csv           55.6 MB — ratio-verified primary + fallbacks
│       ├── 04_chapters.csv                       293.6 MB — 1,819,344 verified chapters
│       ├── 05_chapter_images.csv                 418.5 MB — 1,827,055 verified page URLs
│       ├── 00_CATALOG_REPORT.md                  Latest build & integrity report
│       ├── README.md                             Catalog consumer guide
│       ├── SCHEMA_REFERENCE.md                   All 10 SQLite tables & columns
│       ├── _live_sync_status.json                Auto-sync heartbeat status
│       └── anihosts_integration/                 Ready API handoff bundle (JSONL/SQL/OpenAPI/guides)
│
├── anihosts-manga-export/                        2026-12-22 D1 AUDIT PACKAGE (DO NOT MODIFY)
│   ├── README.md                                 D1 findings & cleanup checklist (429 live titles)
│   ├── schema.sql                                Full D1 DDL (9 tables, 4 views, 2 indexes)
│   ├── verify.sql                                Annotated integrity checks
│   └── export-csv.sh                             Remote D1 dump -> CSV splitter (run on VM 3)
│
├── Anihosts-Data/                                1.27 GB — LEGACY 2026-12-19 CSV ARCHIVE (DO NOT EDIT/MOVE)
│   ├── README.md
│   ├── manifest.json                             SHA-256 & byte-offset manifest
│   ├── lookup.cjs                                Fast offset-based CLI lookup
│   ├── catalog.jsonl                              48.35 MB search index
│   ├── combined.jsonl                            738.37 MB (562,624 rows; preserve LF line endings!)
│   └── sources/                                  32 original CSV files across 6 folders
│
├── src/                                          Offline Node.js starter modules (preserve paths)
│   ├── index.js, archive.js, catalog.js
│   └── chapters.js, dashboard.js, registry.js
└── test/                                         Node.js unit tests (run via npm.cmd run check)
    ├── core.test.js
    └── preview.test.js
```

## Do-Not-Delete Checklist

1. **`catalog-pipeline/data/`** — All 9 source SQLite DBs & `drive_sources/`. Needed to rebuild or extend `catalog_master.db`.
2. **`catalog-pipeline/output/`** — Ready catalog DB, 5 CSVs, and `anihosts_integration/` API bundle.
3. **`docs/HANDOFF_VM3_2026-12-19.md`** — Preserves original Boxd VM, Cloudflare D1/R2 IDs, ImgDB, and *Toki Doki* handoff history.
4. **`Anihosts-Data/combined.jsonl` + `manifest.json` + `catalog.jsonl`** — Byte-offset indexed; moving or changing line endings breaks `src/` and `lookup.cjs`.
5. **`anihosts-manga-export/`** — Production D1 schema reference and integrity verification queries.
6. **`Anihosts-CSV.zip.chatgptdownload`** — Original compressed archive backup (`322 MB`).
