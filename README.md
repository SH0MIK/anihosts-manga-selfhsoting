# Anihosts Manga — Unified Workspace (`D:\Anihosts-Manga`)

## D drive workspace · 2026-12-24

Open [Anihosts-D.code-workspace](Anihosts-D.code-workspace) to work with both local projects. [Start-Dashboard.cmd](Start-Dashboard.cmd) starts the [dashboard](http://127.0.0.1:8787/). See [D drive layout and checks](docs/D_DRIVE.md). Use the D drive copy for all active work.


## Main Catalogue policy · 2026-12-23

Only [Main Catalogue](http://127.0.0.1:8787/) and `catalog-pipeline/output/verified_integration/` are publication surfaces. The [staging library](http://127.0.0.1:8787/#staging), `catalog_master.db`, provider tabs, legacy CSVs and `anihosts_integration/` contain **unverified source data**. Historical READY labels and counts below describe staging only. Never upload those legacy exports as verified records.

The main list and item endpoints read `main_verified.db`. Use `/api/staging/list` and `/api/staging/item/{id}` for acquisition. Provider imports never promote records. See [verification procedure](docs/MAIN_CATALOGUE.md).

**Last Updated:** `2026-12-22` · **Zero-Deletion Layout** (all legacy archives, D1 schemas, and VM3 handoff notes preserved intact).

> **Important:** The original **19 Dec 2026 VM 3 handoff README** (Boxd VMs, Cloudflare account/D1 IDs, ImgDB, active *Toki Doki* chapter) is preserved byte-for-byte at [`docs/HANDOFF_VM3_2026-12-19.md`](docs/HANDOFF_VM3_2026-12-19.md).

---

## 1. Workspace Structure at a Glance (~7.2 GB total)

| Path | Size | Purpose | Status |
|---|---:|---|---|
| [`catalog-pipeline/`](catalog-pipeline/) | `5.61 GB` | **Primary 9-source Python unified catalog** (`151,302` titles, `1.82M` chapters, `1.83M` page URLs), live dashboard (`:8787`), Worker proxy `v5.1`, all 9 clean source DBs, and API integration bundle | **ACTIVE** |
| [`anihosts-manga-export/`](anihosts-manga-export/) | `<1 MB` | Production Cloudflare D1 (`anihosts-manga`) schema DDL, integrity checks (`verify.sql`), and CSV exporter (`429` live titles, `1,872` chapters) | **REFERENCE (Read-Only)** |
| [`Anihosts-Data/`](Anihosts-Data/) | `1.27 GB` | Dec 19 raw CSV archive (32 source files, `combined.jsonl` `562,624` rows, `catalog.jsonl`, `manifest.json`, `lookup.cjs`) used by `src/` | **ARCHIVE (Do Not Edit)** |
| `src/`, `test/`, `package.json` | `<1 MB` | Offline Node.js archive inspector & preview server (`http://127.0.0.1:3781/`) | **INTACT (`npm.cmd run check`)** |
| [`docs/`](docs/) | `<1 MB` | Centralized docs: full folder map, dataset comparison, and archived VM 3 handoff | **ACTIVE** |
| `Anihosts-CSV.zip.chatgptdownload` | `322 MB` | Original CSV archive download | **BACKUP (Untouched)** |
| [`OPERATIONS.md`](OPERATIONS.md) | `<1 MB` | Node.js offline archive operator guide | **INTACT** |
| [`AGENTS.md`](AGENTS.md) | `<1 MB` | Instructions & safety boundaries for AI agents opening this folder | **ACTIVE** |

See full tree & safety rules in [`docs/FOLDER_STRUCTURE.md`](docs/FOLDER_STRUCTURE.md) and exact dataset comparison in [`docs/DATA_COMPARISON.md`](docs/DATA_COMPARISON.md).

---

## 2. Current Verified Master Catalog (`catalog-pipeline/output/`)

**Built:** `2026-12-22T19:22:28` · **Build Time:** `79.8s` · **Zero-Mixing Audit:** `0` duplicate image hashes, `0` bad URLs

| Metric | Verified Count |
|---|---:|
| **Unique Manga (9 Sources)** | **`151,302`** |
| **Primary Posters** | **`151,079`** (`99.85%`) · `84,737` have extra fallback posters |
| **Strict Real Wide Banners** | **`14,090`** (`AniWorks: 10,505`, `Kitsu: 1,307`, `AniList: 1,028`, `MangaDot: 875`, `Atsu: 375`) · `8,551` have extra fallback banners |
| **Verified Chapters** | **`1,819,344`** |
| **Chapters w/ Image URLs** | **`54,881`** |
| **Verified Chapter Image URLs** | **`1,827,055`** |
| **Franchise Families / Volumes** | **`14,167`** / **`109,629`** |
| **`GOLD_READY` (Total / `mal_id` official / + real vols)** | **`1,034`** / **`955`** / **`714`** |
| **`SILVER_COMPLETE`** | **`36,141`** |
| **`PUBLISH_READY` (All / Official)** | **`37,175`** / **`35,653`** |
| **`PARTIAL_GAPS` / `METADATA_ONLY`** | **`27,939`** / **`86,188`** |
| **Quarantined Colliding `mangadex_id` Groups** | **`6,464`** (`8,531` mismatched manga / `241,755` ch / `112,745` imgs blocked) |

**Per-source linked titles:** `aniworks: 85,676` · `comick: 82,358` · `kitsu: 63,293` · `mangadot: 49,538` · `kuroiru: 24,272` · `atsu: 13,497` · `mangabaka: 11,989` · `animeplanet: 10,780` · `webtoons: 2,329`.

---

## 3. Quick Commands (PowerShell)

### A. Unified 9-Source Python Pipeline (`catalog-pipeline/`)
```powershell
Set-Location 'D:\Anihosts-Manga\catalog-pipeline'

.\run.ps1                  # Interactive menu (1-8)
.\run.ps1 dashboard        # Live web control room -> http://127.0.0.1:8787
.\run.ps1 stats            # Exact summary + strict MAL/Banner/Volumes funnel
.\run.ps1 check            # PRAGMA quick_check on all 10 SQLite databases
.\run.ps1 rebuild          # Rebuild output/catalog_master.db + 5 CSVs
.\run.ps1 export           # Refresh output/anihosts_integration/ bundle
.\run.ps1 backfill-images  # Priority MangaDex GOLD image backfill (<=250 ch cap)
.\run.ps1 sync             # Continuous 9-DB auto-sync daemon (every 5 min)
```

### B. Legacy Node.js Archive Inspector (Root)
```powershell
Set-Location 'D:\Anihosts-Manga'

npm.cmd run check          # Verify Node.js code + tests
npm.cmd start              # Check legacy Anihosts-Data manifest
npm.cmd run dashboard      # Offline preview -> http://127.0.0.1:3781/
```

---

## 4. Integration Rules (Zero Broken Images)

- **API Handoff Bundle:** [`catalog-pipeline/output/anihosts_integration/`](catalog-pipeline/output/anihosts_integration/) (start with `AGENT_PROMPT.txt`, `AI_AGENT_INTEGRATION_GUIDE.md`, `manifest.json`, `openapi.yaml`, `anihosts_schema.sql`).
- **Image Proxy (`worker_v5.js` v5.1):** Load `*.mangadex.network` and `*.pstatic.net` (Webtoons) image URLs via the deployed Cloudflare Worker (`/img?url=...`) so `Referer`, `CORP: cross-origin`, `Edge Cache`, and `Singleflight` headers apply.
- **Atsu CDN (`cdn.atsu.moe`):** Blocks Cloudflare Worker egress IPs (`403`); mirror Atsu posters/banners once to local/R2 for production (`dashboard.py`'s local `/img` proxy works directly).
- **Banner Fallback Rule:** Use `primary_banner` when `has_real_wide_banner = 1` (`14,090` titles); otherwise render `poster_as_banner_fallback` as a styled/blurred backdrop.
- **Production Safety:** Never overwrite the live production D1 (`anihosts-manga`) or existing R2 keys without backing up first and testing in an isolated DB.

