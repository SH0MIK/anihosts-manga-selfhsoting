# ImgDB storage verification pilot

The Manga Control dashboard now includes a server-side ImgDB account check and a one-image upload/readback pilot.

## Required secret

Add `IMGDB_API_KEY` as a **Worker secret** on the `manga-admin` Worker. Never put the key in the dashboard HTML, Git, D1, a CSV, or a chat message. The Worker uses it only for requests to ImgDB.

## Dashboard verification

1. Connect to Manga Control with the existing `ADMIN_TOKEN`.
2. Open the ImgDB storage panel and select **Verify ImgDB account & quota**.
3. Review the account response for the actual plan, quota, usage, and limits. Do not assume the partner's advertised capacity until the account endpoint confirms it.
4. Choose a small, non-sensitive JPEG, PNG, WebP, or AVIF image no larger than 1.95 MB.
5. Select **Upload test image & verify readback**. The Worker uploads the raw bytes to `POST /i`, saves the returned receipt in D1 `storage_uploads`, fetches the returned public URL, and compares the SHA-256 checksum.
6. The dashboard should report a verified receipt only when the public readback bytes match the original upload.

## Current safety boundary

- The API key stays server-side.
- Only one explicitly selected test image can be uploaded from this panel.
- Supported pilot formats are JPEG, PNG, WebP, and AVIF; the per-image limit is 1.95 MB.
- The pilot is not a bulk source-URL importer.
- Do not bulk-fetch source URLs until the source host, source terms, and any required access method have been checked. HTTP denials must remain visible; do not bypass source restrictions.
- Do not publish staged catalogue rows or modify the existing production API/R2 data as part of this pilot.
- The 15 TB partner capacity is not treated as confirmed until the ImgDB account response verifies the quota.

The next integration stage is a foreground, browser-driven uploader that resumes from D1 receipts, processes only approved staged image rows, observes ImgDB's rate limit, and keeps incomplete chapters private until every image passes readback.
