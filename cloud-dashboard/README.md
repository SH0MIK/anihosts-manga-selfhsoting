# Cloud import dashboard

This is a separate, mobile-friendly admin surface for the Manga-host D1 database. It does not replace the existing Python collector dashboard or the public `manga-api` Worker.

## Current milestone: resumable CSV staging

- The browser reads a selected CSV in 512 KiB slices with a streaming UTF-8 decoder.
- CSV rows are sent to the Worker in groups of 25.
- The Worker requires the `ADMIN_TOKEN` secret and writes raw rows to `import_rows`.
- Each row is idempotent within its batch using `(batch_id, row_index)`.
- D1 stores the batch state and imported row count after each request.
- Re-selecting the same file in the same browser session can resume from the saved batch ID and D1 row count.
- The dashboard does not create published manga, chapter releases, artwork records, or page URLs yet. Staged rows are preserved for the next normalization/mapping phase.

## Deployed Worker

The `manga-admin` Worker has been deployed in the separate Manga-host Cloudflare account and its workers.dev subdomain is enabled:

- Dashboard: https://manga-admin.anivault-beta.workers.dev/
- Health endpoint: https://manga-admin.anivault-beta.workers.dev/api/health
- D1 binding: `DB` → `manga_catalog`
- Static assets: `ASSETS`

The Worker is deployed, but admin access remains locked until the owner adds the `ADMIN_TOKEN` secret in Cloudflare. In Workers & Pages, open `manga-admin` → Settings → Variables and Secrets → Add → Secret. Set the variable name to `ADMIN_TOKEN` and paste the private token supplied to the owner. Do not add it to Git, Wrangler config, or the HTML source.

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

The current implementation assumes the selected file is the same snapshot when resuming. If the CSV contents change, start a new batch rather than reusing the old one.
