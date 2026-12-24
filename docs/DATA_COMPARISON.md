# Dataset Comparison (`D:\Anihosts-Manga`)

Three separate datasets live inside this folder — keep them clearly separated so you (or another AI agent) never confuse counts or overwrite production data.

| Property | Live Production D1 (`anihosts-manga-export/`) | Legacy CSV Archive (`Anihosts-Data/`) | Unified 9-Source Catalog (`catalog-pipeline/output/`) |
|---|---|---|---|
| **Captured / Built** | `2026-12-22` (snapshot from VM 3) | `2026-12-19` | `2026-12-22T19:22:28` |
| **Format** | Cloudflare D1 DDL + audit queries | Raw CSVs + byte-offset `combined.jsonl` | Normalized SQLite + FTS5 + 5 CSVs + JSONL bundle |
| **Sources** | Production DB + Kitsu/MD staging | 6 CSV folders (32 files, w/ duplicates) | **9 sources** (`AniWorks`, `ComicK`, `Kitsu`, `MangaDot`, `Kuroiru`, `Atsu`, `MangaBaka`, `Anime-Planet`, `Webtoons`) |
| **Titles** | **`429`** live titles | `562,624` raw rows (unmerged, w/ child rows) | **`151,302`** deduplicated unique manga |
| **Posters** | R2 keys (`43` missing) | Unverified candidate URLs | **`151,079`** (`99.85%`) + `84,737` fallbacks |
| **Real Wide Banners** | R2 keys (`130` unreviewed) | Unverified candidate URLs | **`14,090`** strict ratio-verified + `8,551` fallbacks |
| **Chapters** | `1,872` (across `128` titles) | Child records inside `combined.jsonl` | **`1,819,344`** verified zero-mixing chapters |
| **Chapter Images** | R2 keys (`manga/<id>/ch/...`) | Child records inside `combined.jsonl` | **`54,881`** chapters / **`1,827,055`** verified URLs |
| **Zero-Mixing Audit** | `2` duplicate `anilist_id` warnings | `id-conflict` flags only | **`0` duplicate image hashes**, `6,464` colliding `mangadex_id` groups quarantined |
| **Readiness Tiers** | Manual review queues | None | `GOLD_READY: 1,034` · `SILVER_COMPLETE: 36,141` · `PUBLISH_READY: 37,175` (`35,653` official) |
| **Role** | **Current live production schema** | **Historical raw backup** | **Primary source for future self-hosted API / enrichment** |

## Strict API-Readiness Funnel (`catalog-pipeline/output/catalog_master.db`)

- Poster + `mal_id`: **`83,835`**
- Poster + **Real Wide Banner** + `mal_id`: **`11,729`**
- Poster + Banner (real or poster fallback) + `mal_id` + saved chapters: **`35,498`**
- Poster + Banner (real or fallback) + `mal_id` + `PUBLISH_READY` (official): **`14,678`** (`7,496` with real chapter volumes)
- Poster + Banner (real or fallback) + `mal_id` + saved chapter images: **`3,217`**
- **STRICT `GOLD_READY` + `mal_id` (official):** **`955`** (**`714`** with real print volumes)
- **ALL sources `PUBLISH_READY` (official, incl. Webtoons / AniList):** **`35,653`**
