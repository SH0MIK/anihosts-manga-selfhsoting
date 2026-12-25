# ImgDB readback bridge

Small Node.js HTTP service intended for Altare. It replaces the Railway network hop used by the Manga Control Worker; it does not upload images and it does not access D1.

## Runtime

- Node.js 20+ (Node 24 recommended)
- Start command: `npm start`
- Health check: `GET /health`
- Readback: `GET /bridge/imgdb/:imageId`
- Listen address: `0.0.0.0:$PORT` (defaults to 8080)

## Required server-side environment variables

Set both in the Altare app's environment settings:

- `BRIDGE_TOKEN`: a new, long random secret shared only with the manga-admin Worker as `IMGDB_BRIDGE_TOKEN`.
- `IMGDB_API_KEY`: the ImgDB API key already used by the manga-admin Worker. Add it directly to Altare's secret/environment settings; never commit it or put it in a URL.

Do not send either secret from the browser. The Worker sends only `x-bridge-token`; the bridge attaches the ImgDB key to the upstream request.

## Request contract

The Worker calls:

```http
GET /bridge/imgdb/{imageId}
x-bridge-token: {shared bridge token}
Accept: image/*
```

The bridge validates the token and image ID, then requests the fixed upstream URL `https://imgdb.xyz/i/{imageId}` with the ImgDB bearer key. It does not accept arbitrary URLs, methods, or caller-supplied upstream headers.

Successful responses stream the image bytes with the actual image content type and `x-imgdb-bridge: altare`. Only JPEG, PNG, WebP, and AVIF are accepted, with a hard 1.95 MB response limit. Same-host redirects are followed only while the final hostname remains `imgdb.xyz`. Errors do not expose upstream response bodies or secrets.

## Deploy from Altare

Select this repository and branch `feat/cloud-import-dashboard`, set the root directory to `imgdb-bridge`, use Node.js 24, and set the start command to `npm start`. Configure both environment variables before deploying. Do not enable automatic deployment until the first manual deployment and verification are complete.

After deployment, check `https://YOUR-ALTARE-DOMAIN/health`. It should return `success: true` and `configured: true`.

## Cutover checklist

1. Deploy this service manually on Altare.
2. Confirm the health endpoint.
3. Add the same shared token to the `manga-admin` Worker as secret `IMGDB_BRIDGE_TOKEN`; keep `IMGDB_API_KEY` there because uploads and account checks still use it.
4. Update `IMGDB_BRIDGE_URL` on the Worker to the Altare service origin.
5. Run readback verification against the existing test receipt (do not upload another test image).
6. Only after the existing receipt passes checksum verification, remove the old Railway URL dependency from the Worker. Do not delete or change the Railway service as part of this repo change.

No production Worker deployment or secret changes are performed by this repository commit.
