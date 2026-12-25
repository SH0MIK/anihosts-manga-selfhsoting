# Cloud import dashboard

This is a separate, mobile-friendly admin surface for the Manga-host D1 database. It does not replace the existing Python collector dashboard or the public `manga-api` Worker.

## Current milestone: resumable CSV staging

- The browser reads a selected CSV in 512 KiB slices with a streaming UTF-8 decoder.
- CSV rows are sent to the Worker in groups of 25.
- The Worker requires the `ADMIN_TOKEN` secret and writes raw rows to `import_rows`.
- Each row is idempotent within its batch using `(batch_id, row_index)`.
- D1 stores the batch state and imported row count after each request.
- Re-selecting the same file can resume from the saved batch ID and D1 row count. Resume now checks the saved dataset, filename, file size, modification time, and contiguous staged-row cursor before continuing.
- The dashboard does not create published manga, chapter releases, artwork records, or page URLs yet. Staged rows are preserved for the next normalization/mapping phase.

## Deployed Worker

The `manga-admin` Worker has been deployed in the separate Manga-host Cloudflare account and its workers.dev subdomain is enabled:

- Dashboard: https://manga-admin.anivault-beta.workers.dev/
- Health endpoint: https://manga-admin.anivault-beta.workers.dev/api/health
- D1 binding: `DB` → `manga_catalog`
- Static assets: `ASSETS`

The `ADMIN_TOKEN` secret is configured. Because the initial token was exposed during setup, rotate it in Workers & Pages → `manga-admin` → Settings → Variables and Secrets before importing production CSVs. Use a fresh random value and never add it to Git, Wrangler config, or the HTML source. After rotation, reconnect to the dashboard with the new token.

## Deploy

The Worker name is `manga-admin`. Its D1 binding is `DB`, and its static asset binding is `ASSETS`.

1. Apply `migrations/0003_import_rows.sql` to the `manga_catalog` database.
2. Deploy this directory with Wrangler, or use the Cloudflare Workers Static Assets direct-upload flow.
3. Add a Worker secret named `ADMIN_TOKEN` with a strong random value. Never put it in Git or in the dashboard source.
4. Open the Worker URL, paste the token and connect.

The public `manga-api` Worker is intentionally not modified. The dashboard Worker has no wildcard CORS policy; admin calls are same-origin.

## Explicitly not enabled

- No ImgDB uploads. The API key, account quota, per-file size limit, bulk request limit, and readback semantics must be verified before enabling.
- No automatic source fetching, scraping, or access-control bypass.
- No publication or mutation of the public catalogue.
- No queue, cron trigger, scheduled worker, or background processor. The open browser tab coordinates the batches.

## Mobile / resume behavior

Keep the dashboard tab open while it imports. Android may suspend or kill a background tab; completed batches remain in D1. If the tab is interrupted, reopen the dashboard, reconnect, reselect the exact same CSV file, and start again. The importer scans the file from the beginning to skip already-staged rows, so resume is safe but may take time for very large files.

The resume guard compares dataset, filename, file size, modification time, and the stored row-index sequence. These checks catch ordinary file-selection mistakes, but they are not a cryptographic content hash; always reselect the original snapshot when resuming. If the file changes, start a new batch.

## Smoke test

A 3-record CSV was imported through the live dashboard into D1 and verified directly. The batch completed with 3 imported, 0 skipped, and 0 failed. Stored payloads preserved a quoted comma, escaped double quotes, and Bengali Unicode text. The test batch and its three staging rows were then deleted and the zero-row cleanup was verified. This is a small end-to-end test only; it does not validate the 633 MB release files or ImgDB uploads.

## Latest deployment

The resume-guard Worker update from commit `b25f80a` was uploaded to the Manga-host account on 2026-12-25. Cloudflare confirmed the new version is receiving 100% of traffic, and the existing `ADMIN_TOKEN`, `ASSETS`, and `DB` bindings were preserved. The dashboard's static assets were retained unchanged. The owner rotated `ADMIN_TOKEN` separately; reconnect with the new value before the next admin session.
