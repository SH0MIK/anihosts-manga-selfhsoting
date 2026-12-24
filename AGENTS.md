# Anihosts Manga — AI Agent Instructions

Read [`README.md`](README.md) first for the current 2026-12-22 workspace overview, and [`docs/FOLDER_STRUCTURE.md`](docs/FOLDER_STRUCTURE.md) for the exact layout and do-not-delete checklist.

## Key Directories

- **`catalog-pipeline/`** — Primary 9-source Python unified catalog (`151,302` unique manga, `1.82M` chapters, `1.83M` page URLs), live dashboard (`:8787`), Cloudflare Worker proxy `v5.1`, clean SQLite source DBs (`data/`), and API integration bundle (`output/anihosts_integration/`). All paths are relative via `catalog-pipeline/config.py`.
- **`docs/HANDOFF_VM3_2026-12-19.md`** — Exact preserved copy of the original 19 Dec 2026 VM 3 handoff README (Linux VM paths, Boxd machines, Cloudflare D1/R2 IDs, ImgDB, *Toki Doki* active chapter).
- **`anihosts-manga-export/`** — Read-only Cloudflare D1 (`anihosts-manga`) schema DDL and audit queries (`429` live titles).
- **`Anihosts-Data/`** — Legacy 2026-12-19 raw CSV archive (`combined.jsonl` is byte-offset indexed; do NOT edit, reformat line endings, or move).
- **`src/`, `test/`, `package.json`** — Local Node.js offline archive preview/audit starter (`npm.cmd run check` and `npm.cmd start`).

## Safety Rules

- **Zero deletion:** Do not delete or overwrite `Anihosts-Data/`, `anihosts-manga-export/`, `catalog-pipeline/data/`, `docs/HANDOFF_VM3_2026-12-19.md`, or `Anihosts-CSV.zip.chatgptdownload`.
- **Production boundary:** Keep secrets, live D1 writes, R2 modifications, and uploads off this local workspace unless explicitly authorized. Never touch `anihosts-manga-api.mauryadivyansh598.workers.dev` or live Cloudflare D1/R2 without explicit backup & approval.
- **Image proxy requirement:** Route `*.mangadex.network` and `*.pstatic.net` (Webtoons) URLs through `catalog-pipeline/scripts/proxy/worker_v5.js` (`/img?url=...`) for `Referer` and `CORP: cross-origin` headers.
- **Verify changes:** Run `npm.cmd run check` after touching JS files; run `catalog-pipeline/scripts/tools/integrity_check_all.py` after DB rebuilds.
