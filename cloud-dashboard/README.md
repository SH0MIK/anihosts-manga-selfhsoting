# Cloud import dashboard

This is a separate, mobile-friendly admin surface for the Manga-host D1 database. It does not replace the existing Python collector dashboard or the public `manga-api` Worker.

## Current milestone: resumable CSV staging

- The browser reads a selected CSV in 512 KiB slices with a streaming UTF-8 decoder.
- CSV rows are sent to the Worker in groups of 25.
- The Worker requires the `ADMIN_TOKEN` secret and writes raw rows to `import_rows`.
- Each row is idempotent within its batch using `(batch_id, row_index)`.
- D1 stores the batch state and imported row count after each request.
- Re-selecting the same file can resume from the saved batch ID and D1 row count.
- Staged rows are not yet published as manga, chapter releases, artwork records, or page URLs.

## Deployed Worker

- Dashboard: https://manga-admin.anivault-beta.workers.dev/
- Health endpoint: https://manga-admin.anivault-beta.workers.dev/api/health
- D1 binding: `DB` → `manga_catalog`
- Static assets: `ASSETS`

The existing `ADMIN_TOKEN` is configured and rotated by the owner. Never add it to Git, Wrangler config, or browser source.

## ImgDB pilot and bridge

The dashboard's one-image ImgDB upload/readback pilot remains the only enabled ImgDB workflow. The upload and account check continue to use the `IMGDB_API_KEY` Worker secret.

Readback is being moved to the isolated Node service in `imgdb-bridge/`:

- Altare root directory: `imgdb-bridge`
- Runtime: Node.js 24
- Start command: `npm start`
- Health route: `/health`
- Readback route: `/bridge/imgdb/:imageId`
- Altare environment secrets: `BRIDGE_TOKEN` and `IMGDB_API_KEY`
- Worker secret: `IMGDB_BRIDGE_TOKEN`
- Worker variable: `IMGDB_BRIDGE_URL` (HTTPS origin only)

The bridge has not been deployed yet. Do not switch the live Worker until Altare is deployed, its health route reports configured, the matching token is set on the Worker, and the existing ImgDB pilot receipt passes a fresh checksum readback. The Worker rechecks the existing verified receipt when the same test image is selected again, so this test does not need another upload.

The old Railway service is intentionally left untouched during the migration.

## Explicitly not enabled

- No bulk ImgDB uploader or source-URL importer.
- No automatic source fetching, scraping, or access-control bypass.
- No publication or mutation of the public catalogue.
- No queue, cron trigger, scheduled worker, or background processor.
- No change to the public `manga-api` Worker or legacy production D1/R2.

## Mobile / resume behavior

Keep the dashboard tab open while it imports. Android may suspend or kill a background tab; completed batches remain in D1. If interrupted, reopen the dashboard, reconnect, reselect the exact same CSV file, and resume. If the file changes, start a new batch.
