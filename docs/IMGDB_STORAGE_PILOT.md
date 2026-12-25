# ImgDB storage verification pilot

The Manga Control dashboard includes a server-side ImgDB account check and a one-image upload/readback pilot.

## Required Worker secret

Add `IMGDB_API_KEY` as a **Worker secret** on `manga-admin`. Never put the key in dashboard HTML, Git, D1, a CSV, or chat. The Worker uses it for ImgDB account checks and uploads.

## Readback bridge

Readback is served by the isolated Node.js app in `imgdb-bridge/`, intended to run on Altare.

Altare environment secrets:

- `BRIDGE_TOKEN`: a new high-entropy shared secret.
- `IMGDB_API_KEY`: the existing ImgDB API key, set directly in Altare's secret settings.

Manga-admin Worker configuration:

- Secret `IMGDB_BRIDGE_TOKEN`: the same value as Altare's `BRIDGE_TOKEN`.
- Variable `IMGDB_BRIDGE_URL`: the Altare app's HTTPS origin, without a path.

The bridge only accepts a fixed image-ID route and a dedicated token. It attaches the ImgDB bearer key server-side, rejects redirects and non-image content, and enforces the 1.95 MB limit. It does not accept arbitrary URLs or proxy uploads.

## Verification and cutover

1. Deploy the `imgdb-bridge/` directory on Altare with Node.js 24 and `npm start`.
2. Confirm `GET /health` returns `success: true` and `configured: true`.
3. Set the Worker token and bridge URL as described above.
4. Re-select the already-uploaded test image with its existing asset key. The Worker will re-read its saved receipt through the new bridge and compare SHA-256; it will not upload another image.
5. Do not remove Railway until this exact existing receipt passes readback via Altare.

No Worker deployment, secret mutation, bulk import, or production catalogue publication is performed by the repo changes alone.

## Pilot boundaries

- Only one explicitly selected test image can be uploaded from this panel.
- Supported formats are JPEG, PNG, WebP, and AVIF; the per-image limit is 1.95 MB.
- The pilot is not a bulk source-URL importer.
- Check source host terms and permitted access before any bulk source fetching. HTTP denials remain visible; do not bypass source restrictions.
- Do not publish staged catalogue rows or modify the existing production API/R2 data as part of this pilot.
- Treat the 15 TB partner capacity as unconfirmed until the ImgDB account endpoint verifies the quota.

The next integration stage is a foreground, browser-driven uploader that resumes from D1 receipts, processes only approved staged image rows, observes ImgDB's rate limit, and keeps incomplete chapters private until every image passes readback.
