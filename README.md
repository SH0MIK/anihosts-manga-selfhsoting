# Anihosts Manga

This repository's `main` branch is the code and operating guide for the Anihosts manga catalogue project. Large catalogue data stays in GitHub Release assets instead of Git history. Chapter image files are not included in these snapshots.

## Public data snapshots

The repository is public, so its release assets are public too. The project tree in `main` holds the code and structure; the releases below hold the large data files.

| Release | Contents | Restore |
|---|---|---|
| [`catalogue-2026-12-24`](https://github.com/cyng121/anihosts-manga-selfhsoting/releases/tag/catalogue-2026-12-24) | Six checksummed workspace data archives and the full-snapshot restore helper. Local caches, credentials, logs and image files are excluded. | Download all release assets, then run `python restore_snapshot.py PATH_TO_FRESH_CHECKOUT` with Python 3.12+ and `zstandard` installed. |
| [`csv-snapshot-2026-12-24`](https://github.com/cyng121/anihosts-manga-selfhsoting/releases/tag/csv-snapshot-2026-12-24) | All 56 CSV files from the D-drive project workspace, with a manifest mapping each unique asset name to its original relative path and SHA-256. Credential-like text is redacted in five public CSV copies; local originals are unchanged. | Download all release assets into one folder, then run `python catalog-pipeline/scripts/tools/restore_csv_snapshot.py PATH_TO_ASSET_FOLDER --destination PATH_TO_CHECKOUT`. The script validates every asset before writing and refuses to overwrite files. |
| [`live-session-2026-12-25`](https://github.com/cyng121/anihosts-manga-selfhsoting/releases/tag/live-session-2026-12-25) | Point-in-time export of all-source titles, IDs, posters, banners, chapters and page URLs, plus Main CSV, collector status and checksums. | Download all assets to keep this checkpoint. It preserves exported rows and URLs; live worker queues do not automatically resume from it. |
| [`live-session-2026-12-25-final`](https://github.com/cyng121/anihosts-manga-selfhsoting/releases/tag/live-session-2026-12-25-final) | Latest checkpoint captured while Paused: 47 Main titles, 198 volumes, 1,699 chapters and 38,475 pages, with all-source CSVs and checksums. | The same dashboard process can resume without losing its in-memory queue if it stays running. A restarted process can use the CSV backup, but does not automatically resume that queue. |

Snapshots are point-in-time exports. They do not include a live connection to the dashboard, Cloudflare, ImgDB, or source websites. The live dashboard can continue to collect after a checkpoint, so later session rows need another export to be preserved.

## Current state

Checked on 25 December 2026. The local dashboard is running at [http://127.0.0.1:8787](http://127.0.0.1:8787). This address is available on the computer running the dashboard.

| Area | Current state |
|---|---|
| Main preview | 47 titles, 198 volumes, 1,699 chapters and 38,475 page URLs |
| Collector status | Atsu, FanFox and MangaKatana are paused in the current process. Resume that same process to retain its in-memory queue. |
| Sources configured | 19. Sixteen currently have rows or listing results |
| Source matching | Incoming rows are joined by matching external IDs and title names. ID conflicts stop automatic matching. Name-only matches are shown for review. |
| Main admission | Requires mapped identity, a checked poster, an independently checked complete volume and checked ordered page URLs. A wide banner is optional. |
| Image storage readback | Pending. The Main preview still contains source URLs and has not passed a durable-storage readback. |
| Cloudflare D1, R2 and API | No production writes, uploads or deployments are part of the current collector. |
| ImgDB | No chapter upload or durable ImgDB readback has been completed by this collector. |
| VM | The new Ubuntu VM is not used by this running collector. |
| Live checkpoint | Latest exported rows and page URLs are in the `live-session-2026-12-25-final` release. It does not restore the worker queue into a new process. |
| New records | Current live session state remains in process memory. Keep this process running while paused to resume it without losing that state. |

The existing master snapshot contains 151,302 unique source matches. That count is not a count of Main-eligible titles. Main is much smaller because a title must pass the identity, artwork, volume and page checks.

Counts can change while collection runs. Read the dashboard for current values.

## How the system fits together

```mermaid
flowchart LR
  S[19 configured sources] --> C[Collectors and saved snapshots]
  C --> R[In-memory source records]
  R --> M[ID-based matching and conflict checks]
  M --> T[Dark live tracker and CSV exports]
  T --> V[Poster, volume and page verification]
  V --> P[Session Main preview]
  P -. future storage job .-> I[ImgDB chapter files]
  I -. verified storage references .-> D[D1 metadata and ordered chapters]
  D -. existing reader/API integration needs a separate test .-> A[Reader API]
  G[This GitHub repository] --> C
  G --> T
```

The dotted storage steps are planned. They are not implemented in the live collector. A proxy can fetch or route an image, but it does not save a permanent copy.

### Source groups

| Group | Sources | What happens |
|---|---|---|
| Live collectors | Atsu, FanFox, MangaKatana | Read listings and details while the run is active. New rows go through source matching. |
| Saved catalogue records | Kuroiru, Comick, Kitsu, MangaBaka, MangaDot, AniWorks, Anime-Planet, Webtoons, MangaDex, LunarX, MangaFire, BaeToon, Tapas | Existing local snapshots are loaded into the matching pool. Some contain metadata only, some contain chapter or page URLs. |
| Public listing checks | Chikari, LinkManga, MangaGo | Check available listing pages. A current run may return no new rows or an access error. It will not bypass an access denial. |

In the current snapshot, Webtoons has no eligible linked rows, Chikari found no new listing links, and LinkManga returned HTTP 403. MangaGo returned 23 listing titles. A listing title is not a complete chapter source.

### Matching and fallbacks

- MAL, AniList, Kitsu and MangaDex IDs are used as join evidence when present.
- A shared ID must also agree with title names. Mismatched IDs block automatic joins.
- A title-name match on its own is a review hint. It does not create an automatic ID mapping.
- Poster and banner fallback URLs keep their source provenance. URLs are candidates until image bytes and dimensions pass the verifier.
- Chapter releases stay attached to their source, series ID, volume, chapter number, language, page count and page order. A reader can select a different source release. Pages from different releases are never merged.
- A missing banner is allowed under the current Main rule. A poster can try another linked URL when the first fails.
- Ranking uses popular, trending and highly rated signals where available. The exclusion list keeps One Piece, Dragon Ball, Detective Conan and JoJo titles out of Main.

## Run the local dashboard

On the Windows workspace with Python dependencies and the local catalogue files already present:

```powershell
Set-Location 'D:\Anihosts-Manga'
.\Start-Dashboard.cmd
```

Open [http://127.0.0.1:8787](http://127.0.0.1:8787). The dashboard serves a live view and starts the configured collection/verifier workers. The collector expects the workspace's existing read-only databases and source files at the paths in `catalog-pipeline/config.py`.

For the separate offline archive preview:

```powershell
npm.cmd run check
npm.cmd start
```

That small Node.js tool is separate from the manga collection dashboard.

## Script guide

### Live dashboard and collector

| File | Role |
|---|---|
| `catalog-pipeline/scripts/dashboard/dashboard.py` | Starts the local web app, serves the dashboard and API routes, and attaches the live collector. |
| `catalog-pipeline/scripts/dashboard/mega_collector.py` | Loads source snapshots, coordinates the three live collectors, keeps session rows in RAM, and streams CSV exports. |
| `catalog-pipeline/scripts/dashboard/source_pool.py` | Indexes titles by shared IDs, finds compatible source records, gathers artwork fallback URLs and reports conflicts. |
| `catalog-pipeline/scripts/dashboard/tracker_state.py` | Builds cards, detail responses, completion checks and saved-source views for the dashboard. |
| `catalog-pipeline/scripts/dashboard/tracker_export.py` | Writes source-scoped CSV fields and keeps each chapter page list tied to its release. |
| `catalog-pipeline/scripts/dashboard/mega_panel.html` | Dark dashboard UI, title inspector, linked-source selector and JSON/CSV views. |
| `catalog-pipeline/scripts/dashboard/atsu_main.py` | Checks Atsu identity against local mappings, verifies complete volume boundaries and image pages, then adds qualifying records to the session Main preview. |
| `catalog-pipeline/scripts/dashboard/atsu_priority.py` | Atsu discovery and popular/trending/rating priorities. |
| `catalog-pipeline/scripts/dashboard/session_main.py` | Session-only Main preview and the saved MangaDex-volume verification path. |
| `catalog-pipeline/scripts/dashboard/dashboard_handoff.py` | One-time process handoff used to preserve in-memory rows during the dashboard update. It is not a standalone collector launcher. |

### Provider and verification support

| File or folder | Role |
|---|---|
| `catalog-pipeline/scripts/tools/fanfox_mangakatana.py` | Shared HTTP and parsing routines for Atsu, FanFox and MangaKatana source collection. |
| `catalog-pipeline/scripts/tools/trio_metadata.py` | Source adapters, title normalization, URL checks and record construction. |
| `catalog-pipeline/scripts/tools/reading_priority.py` | Popularity priority and excluded-title rules. |
| `catalog-pipeline/scripts/tools/complete_volumes.py`, `volume_index.py`, `partial_sources.py` | Volume boundary evidence and independent index lookups. |
| `catalog-pipeline/scripts/tools/main_quality.py`, `fill_main.py`, `partial_verified.py` | Image checks, source evidence and cached page verification used by the Main preview. |
| `catalog-pipeline/scripts/proxy/worker_v5.js` | Worker image-proxy implementation for supported MangaDex and Webtoons image hosts. Proxy responses are not durable storage. |
| `catalog-pipeline/scripts/live/check_images.mjs` | Checks image format, dimensions, clarity, duplicates and page sequence. Uses the Worker route for supported proxy hosts. |
| `catalog-pipeline/scripts/dashboard/test_*.py` and `catalog-pipeline/scripts/tools/test_*.py` | Existing Python tests for matching, priority, volume checks, exports and verification. |
| Root `src/` and `test/` | Separate offline archive reader and Node.js tests. |

Other provider import, audit and rebuild scripts remain under `catalog-pipeline/scripts/`. Start with the dashboard guide and the relevant script before running a one-off import. Source snapshots and production API files use different schemas.

### Standalone prototypes for review

The `prototypes/` folder contains copies of three standalone scripts that were reviewed during this project. They are not imported by the live dashboard.

| File | Purpose and current boundary |
|---|---|
| `prototypes/fanfox_mangakatana.py` | Standalone Atsu, FanFox and MangaKatana collector. It writes its own output files. Chapter URLs from providers may expire. |
| `prototypes/atsu-console-live.js` | Browser-console Atsu collector that exports titles, chapters and page URLs. |
| `prototypes/manga_pipeline.py` | Experimental ImgDB uploader and D1 writer. Its example schema and account-routing design have not been reconciled with the production API. It is included for review only. Do not use it with production credentials. |

## Storage and API plan

### What is in place

- Existing R2 files and current reader/API are part of the older production setup.
- The local Worker has an image route for supported source hosts. It forwards requests and can add browser image headers.
- The tracker has verified source-page URLs and a session Main preview.

### What still needs to be built

1. Confirm the ImgDB partner upload, maximum object size, rate limits, permanent URL format and readback endpoint from its current account documentation.
2. Define a staging record with the original title IDs, source and edition, poster/banner references, volume, chapter number, language, release ID, expected page count and ordered stored-page references.
3. Upload one permitted sample chapter through the supported ImgDB route. Verify every returned object URL with a fresh readback and checksum. A failed or missing page keeps that chapter out of the ready set.
4. Map the tested staging format to the existing API's actual schema. The present API expects its own chapter page format and existing R2 references. Do not pass ImgDB links into a field that expects an R2 key.
5. Run an isolated D1 comparison and idempotency test. Only add fields that are missing and verified. Keep existing title IDs, artwork values, chapter order and R2 keys intact.
6. Connect a separate promotion job after storage and API integration tests pass. Write receipts and a retry log so interrupted uploads can resume without duplicate pages.

The claimed 15 TB ImgDB capacity has not been verified in this workspace. Measure actual image sizes and confirm the account quota before using it for a 30,000-title estimate. The new VM is not needed for this local collection run. Assign it a role only after the storage workflow and needed resources are settled.

## Repository and data boundary

This is a **public** GitHub repository. It stores code and documentation only. Do not commit API keys, credentials, browser profiles, raw source databases, generated CSVs, chapter URLs, chapter images, local verification caches or account-specific Cloudflare identifiers. The repository's `.gitignore` excludes the large local data and output paths.

The local workspace still contains existing databases and archives. The current run stores newly collected rows and Main additions in process memory. Stopping the collector drops those session changes. This is not yet the permanent, laptop-free storage system.

Production D1, R2, Worker configuration, uploads and deployments are outside this repository update. Keep the two Cloudflare accounts' credentials out of source files and docs.

## Next milestones

1. Keep the three live collectors running and let matching/verification continue.
2. Review source-ID conflicts and unverified name-only matches in the dashboard.
3. Complete one fully checked volume, then run the ImgDB upload and readback pilot.
4. Document and test the D1 mapping against the existing API with an isolated database.
5. Move the approved long-running service to a selected host after storage is proven. The VM remains unused for this phase.
6. Add only verified, deduplicated popular/trending titles toward the 30,000-title target.

More on responsibilities and rollout is in [docs/SELF_HOSTING_PLAN.md](docs/SELF_HOSTING_PLAN.md). The workspace file map is in [docs/FOLDER_STRUCTURE.md](docs/FOLDER_STRUCTURE.md).

