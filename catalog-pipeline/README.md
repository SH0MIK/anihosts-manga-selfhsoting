# Anihosts Manga — Unified Catalog Pipeline (`catalog-pipeline`)

All Python extractors, backfills, merge/export pipelines, dashboard, Cloudflare proxy worker, source SQLite databases, and final unified catalog output in **one portable folder** (`D:\Anihosts-Manga\catalog-pipeline`).

> Existing files in `D:\Anihosts-Manga\` (`src/`, `test/`, `Anihosts-Data/`, `anihosts-manga-export/`, `README.md`, `AGENTS.md`) were left completely untouched.

---

## Folder Structure

```text
D:\Anihosts-Manga\catalog-pipeline\
├── config.py                    # Single central path config (all paths relative to this folder)
├── requirements.txt             # aiohttp, aiosqlite, httpx, rich
├── run.ps1                      # One-command launcher menu
├── README.md                    # This guide
├── scripts/
│   ├── extractors/
│   │   ├── kuroiru_tracker.py          # AniList + MangaDex + Kitsu crawler
│   │   ├── mangadot_extractor.py       # MangaDot metadata extractor
│   │   ├── mangadot_chapters_extractor.py # MangaDot EN chapter-list extractor ([cf_gated] flagged)
│   │   ├── aniworks_extractor.py       # AniWorks metadata + real 1920px wide banners
│   │   ├── aniworks_enrich_chapters.py # AniWorks chapter enricher
│   │   ├── atsu_extractor.py           # Atsu.moe (9 exact IDs + verified wide banners)
│   │   ├── webtoons_extractor.py       # Webtoons EN Originals (17 genres + JPG page URLs)
│   │   └── import_animeplanet.py       # Anime-Planet JSON importer (strict metadata-only)
│   ├── backfill/
│   │   ├── backfill_gold_images.py     # Priority MangaDex image URL backfill (<=250 ch cap)
│   │   └── backfill_md_chapters.py     # Priority MangaDex missing chapter-list backfill (<=250 ch cap)
│   ├── pipeline/
│   │   ├── rebuild_unified_catalog.py  # Atomic zero-mixing merge -> output/catalog_master.db + 5 CSVs
│   │   ├── enrich_catalog_v2.py        # Franchises, subparts, volumes, strict readiness tiers
│   │   ├── live_catalog_sync.py        # Continuous 9-DB auto-sync watcher
│   │   ├── export_anihosts_bundle.py   # Exports output/anihosts_integration/ (JSONL/SQL/OpenAPI)
│   │   └── sync_combined.py            # Kuroiru + MangaDot sync helper (for dashboard button)
│   ├── dashboard/
│   │   └── dashboard.py                # Live web control room (http://127.0.0.1:8787)
│   ├── proxy/
│   │   └── worker_v5.js                # Cloudflare Worker v5.1 (Singleflight + Edge Cache + SWR)
│   └── tools/
│       ├── integrity_check_all.py      # PRAGMA quick_check across all 10 SQLite DBs
│       └── catalog_stats.py            # Exact catalog summary + strict MAL/Banner/Volumes funnel
├── data/                        # All 9 clean single-file source SQLite DBs + drive_sources/
│   ├── kuroiru_master.db
│   ├── mangadot.db
│   ├── mangadot_chapters.db
│   ├── aniworks.db
│   ├── webtoons.db
│   ├── atsu.db
│   ├── animeplanet.db
│   ├── mangadex_images_patch.db
│   ├── mangadex_chapters_patch.db
│   └── drive_sources/           # kitsu.json, comick.jsonl, mangabaka.csv
├── output/                      # Full unified catalog mirror
│   ├── catalog_master.db        # Normalized SQLite + FTS5 + 10 tables
│   ├── 01_titles_metadata.csv ... 05_chapter_images.csv
│   ├── 00_CATALOG_REPORT.md
│   ├── README.md
│   ├── SCHEMA_REFERENCE.md
│   ├── _live_sync_status.json
│   └── anihosts_integration/    # Ready bundle for API integration (JSONL/SQL/OpenAPI/guides)
└── logs/
```

---

## Quick Commands (PowerShell)

```powershell
cd D:\Anihosts-Manga\catalog-pipeline

# Install dependencies (if needed)
pip install -r requirements.txt

# Interactive menu
.\run.ps1

# Or direct one-liners:
.\run.ps1 dashboard          # Live UI at http://127.0.0.1:8787
.\run.ps1 stats              # Exact counts + strict MAL/Banner/Volumes funnel
.\run.ps1 check              # PRAGMA quick_check across all 10 DBs
.\run.ps1 rebuild            # Rebuild output/catalog_master.db + 5 CSVs (zero-mixing)
.\run.ps1 export             # Refresh output/anihosts_integration/
.\run.ps1 backfill-images    # Resume priority MangaDex GOLD image backfill (<=250 ch)
.\run.ps1 sync               # Continuous 9-DB auto-sync daemon (every 5 min)
```

---

## Important Notes

1. **Image Proxy (`scripts/proxy/worker_v5.js`):** Always load `*.mangadex.network` and `*.pstatic.net` (Webtoons) image URLs through the deployed proxy (`/img?url=...`) so `Referer` and `CORP: cross-origin` headers are attached.
2. **Atsu CDN (`cdn.atsu.moe`):** Blocks Cloudflare Worker egress IPs with `403`, so mirror Atsu banners/posters once locally/R2 for production (`dashboard.py`'s local `/img` proxy works directly).
3. **Git Safety:** `data/`, `*.db`, `*.csv`, `*.jsonl`, and `*.log` are already ignored by `D:\Anihosts-Manga\.gitignore`.
4. **Originals Untouched:** Source copies in `C:\Users\anige\Downloads\UNIFIED_MANGA_CATALOG` and `C:\Users\anige\Downloads\Manga metadata` were kept untouched as backup until you confirm everything here.
