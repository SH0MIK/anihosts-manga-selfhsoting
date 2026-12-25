const JSON_HEADERS = {
  "content-type": "application/json; charset=utf-8",
  "cache-control": "no-store",
  "x-content-type-options": "nosniff"
};

const json = (data, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: JSON_HEADERS });

const fail = (message, status = 400) =>
  json({ success: false, error: { message } }, status);

const MAX_BODY_BYTES = 850_000;
const MAX_ROWS_PER_REQUEST = 50;
const BATCH_ID_PATTERN = /^[a-zA-Z0-9_-]{16,80}$/;

function safeEqual(left, right) {
  if (typeof left !== "string" || typeof right !== "string" || left.length !== right.length) return false;
  let difference = 0;
  for (let i = 0; i < left.length; i++) difference |= left.charCodeAt(i) ^ right.charCodeAt(i);
  return difference === 0;
}

function authorized(request, env) {
  const expected = env.ADMIN_TOKEN;
  const header = request.headers.get("authorization") || "";
  if (!expected || !header.startsWith("Bearer ")) return false;
  return safeEqual(header.slice(7), expected);
}

async function readJson(request) {
  const length = Number(request.headers.get("content-length") || 0);
  if (length > MAX_BODY_BYTES) throw new Error("Request body is too large.");
  const raw = await request.text();
  if (new TextEncoder().encode(raw).byteLength > MAX_BODY_BYTES) throw new Error("Request body is too large.");
  try { return JSON.parse(raw); }
  catch { throw new Error("Request body must be valid JSON."); }
}

async function batchStatus(env, id) {
  const batch = await env.DB.prepare(
    "SELECT id, source_name, snapshot_name, status, records_total, records_imported, records_skipped, records_failed, started_at, completed_at, error_summary, metadata_json, created_at FROM import_batches WHERE id = ?"
  ).bind(id).first();
  if (!batch) return null;
  const counts = await env.DB.prepare(
    "SELECT COUNT(*) AS staged_rows, MIN(row_index) AS first_row, MAX(row_index) AS last_row FROM import_rows WHERE batch_id = ?"
  ).bind(id).first();
  return { ...batch, staged_rows: counts?.staged_rows || 0, first_row: counts?.first_row ?? null, last_row: counts?.last_row ?? null };
}


const IMGDB_MAX_IMAGE_BYTES = 1_950_000;
const IMGDB_ALLOWED_TYPES = new Set(["image/jpeg", "image/png", "image/webp", "image/avif"]);

async function sha256Hex(bytes) {
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)].map(value => value.toString(16).padStart(2, "0")).join("");
}

function stripSecrets(value) {
  if (Array.isArray(value)) return value.map(stripSecrets);
  if (!value || typeof value !== "object") return value;
  const output = {};
  for (const [key, child] of Object.entries(value)) {
    if (/token|secret|api.?key|authorization|password|credential/i.test(key)) continue;
    output[key] = stripSecrets(child);
  }
  return output;
}

async function imgdbReadback(env, publicUrl, expectedHash) {
  const url = new URL(publicUrl);
  const pathParts = url.pathname.split("/").filter(Boolean);
  const imageId = pathParts.length === 2 && pathParts[0] === "i" ? pathParts[1] : "";
  if (
    url.protocol !== "https:" ||
    url.hostname !== "imgdb.xyz" ||
    url.port ||
    url.username ||
    url.password ||
    url.search ||
    url.hash ||
    !/^[A-Za-z0-9_-]{1,160}$/.test(imageId)
  ) {
    throw new Error("ImgDB returned an unsafe public URL.");
  }
  if (!env.IMGDB_API_KEY) {
    throw new Error("ImgDB is not configured. Add the IMGDB_API_KEY Worker secret first.");
  }

  // Read the original image directly from ImgDB. The API key stays inside
  // this Worker and is never exposed to the browser or a third-party bridge.
  const response = await fetch("https://imgdb.xyz/i/" + encodeURIComponent(imageId), {
    method: "GET",
    headers: {
      "authorization": "Bearer " + env.IMGDB_API_KEY,
      "accept": "image/jpeg, image/png, image/webp, image/avif"
    },
    redirect: "manual",
    signal: AbortSignal.timeout(25000)
  });
  if (!response.ok) {
    const detail = (await response.clone().text()).slice(0, 240).replace(/[\\r\\n\\t]+/g, " ");
    throw new Error(
      "ImgDB authenticated readback returned HTTP " + response.status +
      (detail ? ": " + detail : ".")
    );
  }
  if (response.status >= 300 && response.status < 400) {
    throw new Error("ImgDB readback unexpectedly returned a redirect.");
  }
  const type = (response.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
  if (!IMGDB_ALLOWED_TYPES.has(type)) throw new Error("ImgDB readback returned an unsupported image type.");
  const lengthHeader = response.headers.get("content-length");
  if (lengthHeader !== null) {
    const length = Number(lengthHeader);
    if (!Number.isSafeInteger(length) || length < 1 || length > IMGDB_MAX_IMAGE_BYTES) {
      throw new Error("ImgDB readback exceeded the image size limit.");
    }
  }

  // Enforce the limit while streaming, even if ImgDB omits Content-Length.
  const reader = response.body?.getReader();
  if (!reader) throw new Error("ImgDB readback returned an empty response.");
  const chunks = [];
  let total = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > IMGDB_MAX_IMAGE_BYTES) {
        await reader.cancel();
        throw new Error("ImgDB readback exceeded the image size limit.");
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  if (total < 1) throw new Error("ImgDB readback returned an empty image.");
  const bytes = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }

  const actualHash = await sha256Hex(bytes);
  if (actualHash !== expectedHash) throw new Error("ImgDB readback checksum did not match the uploaded image.");
  return { byteSize: bytes.byteLength, mimeType: type, checksum: actualHash };
}

async function uploadImgdbBytes(env, { assetKey, assetKind, bytes, mimeType }) {
  if (!env.IMGDB_API_KEY) throw new Error("ImgDB is not configured. Add the IMGDB_API_KEY Worker secret first.");
  if (!assetKey || assetKey.length > 300) throw new Error("A valid asset key is required.");
  if (!["other", "chapter_page", "poster", "banner"].includes(assetKind)) throw new Error("Unsupported image asset type.");
  if (!IMGDB_ALLOWED_TYPES.has(mimeType)) throw new Error("Only JPEG, PNG, WebP and AVIF images are supported.");
  if (!(bytes instanceof Uint8Array) || bytes.byteLength < 1 || bytes.byteLength > IMGDB_MAX_IMAGE_BYTES) {
    throw new Error("Image must be between 1 byte and 1.95 MB.");
  }

  const checksum = await sha256Hex(bytes);
  const id = "imgdb_" + (await sha256Hex(new TextEncoder().encode(assetKey))).slice(0, 48);
  let prior = await env.DB.prepare(
    "SELECT id, storage_file_id, public_url, source_checksum_sha256, upload_state, mime_type, byte_size, receipt_json FROM storage_uploads WHERE asset_key = ? AND storage_provider = 'imgdb' ORDER BY created_at DESC LIMIT 1"
  ).bind(assetKey).first();

  if (prior?.upload_state === "verified" && prior.source_checksum_sha256 === checksum && prior.public_url) {
    // Re-check the saved receipt through the currently configured bridge.
    // This makes the existing pilot receipt useful for bridge cutover tests
    // without creating another ImgDB object.
    const check = await imgdbReadback(env, prior.public_url, checksum);
    return { success: true, alreadyVerified: true, assetKey, fileId: prior.storage_file_id, url: prior.public_url, mimeType: check.mimeType, byteSize: check.byteSize, checksum: check.checksum };
  }
  if (prior?.storage_file_id && prior.public_url) {
    if (prior.source_checksum_sha256 !== checksum) throw new Error("This asset key already points to a different image. Use a new asset key; the previous ImgDB object was not overwritten.");
    const check = await imgdbReadback(env, prior.public_url, checksum);
    await env.DB.prepare(
      "UPDATE storage_uploads SET upload_state = 'verified', verified_at = strftime('%Y-%m-%dT%H:%M:%fZ','now'), last_error = NULL, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?"
    ).bind(prior.id).run();
    return { success: true, alreadyVerified: true, assetKey, fileId: prior.storage_file_id, url: prior.public_url, mimeType: check.mimeType, byteSize: check.byteSize };
  }

  await env.DB.prepare(
    "INSERT OR IGNORE INTO storage_uploads (id, asset_key, asset_kind, storage_provider, source_checksum_sha256, mime_type, byte_size, upload_state, attempts, receipt_json) VALUES (?, ?, ?, 'imgdb', ?, ?, ?, 'uploading', 1, '{}')"
  ).bind(id, assetKey, assetKind, checksum, mimeType, bytes.byteLength).run();

  try {
    const response = await fetch("https://imgdb.xyz/i", {
      method: "POST",
      headers: { "authorization": "Bearer " + env.IMGDB_API_KEY, "content-type": mimeType },
      body: bytes
    });
    const raw = await response.text();
    let payload;
    try { payload = JSON.parse(raw); } catch { payload = { message: raw.slice(0, 500) }; }
    if (!response.ok) throw new Error("ImgDB upload failed (HTTP " + response.status + "): " + String(payload.message || payload.error || "Unknown ImgDB error").slice(0, 300));
    const data = payload.data || payload.result || payload;
    const fileId = String(data.id || data.fileId || "");
    const publicUrl = String(data.url || data.publicUrl || "");
    if (!fileId || !publicUrl) throw new Error("ImgDB upload response did not include both an id and a public URL.");

    const receipt = { id: fileId, url: publicUrl, contentType: data.contentType || mimeType, size: data.size || bytes.byteLength };
    await env.DB.prepare(
      "UPDATE storage_uploads SET storage_file_id = ?, public_url = ?, mime_type = ?, byte_size = ?, upload_state = 'uploaded', uploaded_at = strftime('%Y-%m-%dT%H:%M:%fZ','now'), receipt_json = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?"
    ).bind(fileId, publicUrl, mimeType, bytes.byteLength, JSON.stringify(receipt), id).run();

    const verified = await imgdbReadback(env, publicUrl, checksum);
    await env.DB.prepare(
      "UPDATE storage_uploads SET upload_state = 'verified', verified_at = strftime('%Y-%m-%dT%H:%M:%fZ','now'), last_error = NULL, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?"
    ).bind(id).run();
    return { success: true, alreadyVerified: false, assetKey, fileId, url: publicUrl, mimeType: verified.mimeType, byteSize: verified.byteSize, checksum: verified.checksum };
  } catch (error) {
    const message = error instanceof Error ? error.message : "ImgDB upload failed.";
    await env.DB.prepare(
      "UPDATE storage_uploads SET upload_state = CASE WHEN storage_file_id IS NULL THEN 'failed' ELSE 'uploaded' END, attempts = attempts + 1, last_error = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?"
    ).bind(message.slice(0, 1000), id).run();
    throw error;
  }
}

async function handleAdmin(request, env, url) {
  if (!env.ADMIN_TOKEN) return fail("Admin access is not configured yet.", 503);
  if (!authorized(request, env)) return fail("Unauthorised.", 401);

  const path = url.pathname.replace(/\/+$/, "") || "/";
  const method = request.method;


  if (method === "GET" && path === "/api/admin/storage/account") {
    if (!env.IMGDB_API_KEY) return fail("ImgDB is not configured. Add the IMGDB_API_KEY Worker secret first.", 503);
    const response = await fetch("https://imgdb.xyz/account", { headers: { "authorization": "Bearer " + env.IMGDB_API_KEY, "accept": "application/json" } });
    const raw = await response.text();
    let account;
    try { account = JSON.parse(raw); } catch { account = { response: raw.slice(0, 2000) }; }
    if (!response.ok) return fail("ImgDB account check failed (HTTP " + response.status + "). Verify the API key and partner access.", response.status === 401 || response.status === 403 ? 502 : 502);
    return json({ success: true, account: stripSecrets(account) });
  }

  if (method === "GET" && path === "/api/admin/storage/recent") {
    const result = await env.DB.prepare(
      "SELECT asset_key, asset_kind, storage_file_id, public_url, mime_type, byte_size, upload_state, attempts, last_error, uploaded_at, verified_at, created_at FROM storage_uploads ORDER BY created_at DESC LIMIT 12"
    ).all();
    return json({ success: true, uploads: result.results || [] });
  }

  if (method === "POST" && path === "/api/admin/storage/test-upload") {
    if (!env.IMGDB_API_KEY) return fail("ImgDB is not configured. Add the IMGDB_API_KEY Worker secret first.", 503);
    const length = Number(request.headers.get("content-length") || 0);
    if (length > IMGDB_MAX_IMAGE_BYTES) return fail("Test image must be 1.95 MB or smaller.");
    const mimeType = (request.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
    const bytes = new Uint8Array(await request.arrayBuffer());
    if (bytes.byteLength > IMGDB_MAX_IMAGE_BYTES) return fail("Test image must be 1.95 MB or smaller.");
    const assetKey = String(request.headers.get("x-asset-key") || "").trim();
    try {
      const result = await uploadImgdbBytes(env, { assetKey, assetKind: "other", bytes, mimeType });
      return json(result);
    } catch (error) {
      return fail(error instanceof Error ? error.message : "ImgDB test upload failed.", 502);
    }
  }

  if (method === "GET" && path === "/api/admin/status") {
    const [totals, datasets, batches] = await Promise.all([
      env.DB.prepare("SELECT COUNT(*) AS total FROM import_rows").first(),
      env.DB.prepare("SELECT dataset, COUNT(*) AS rows FROM import_rows GROUP BY dataset ORDER BY rows DESC").all(),
      env.DB.prepare("SELECT id, source_name, snapshot_name, status, records_total, records_imported, records_failed, created_at, completed_at FROM import_batches ORDER BY created_at DESC LIMIT 12").all()
    ]);
    return json({
      success: true,
      totals: { staged_rows: totals?.total || 0 },
      datasets: datasets.results || [],
      batches: batches.results || []
    });
  }

  if (method === "POST" && path === "/api/admin/batches") {
    const body = await readJson(request);
    const id = String(body.id || "");
    const dataset = String(body.dataset || "").trim().slice(0, 64);
    const fileName = String(body.fileName || "").trim().slice(0, 240);
    if (!BATCH_ID_PATTERN.test(id)) return fail("Invalid import batch ID.");
    if (!/^[a-z0-9_-]+$/i.test(dataset)) return fail("Invalid dataset name.");
    if (!fileName) return fail("A CSV filename is required.");
    const fileSize = Number(body.fileSize);
    const lastModified = Number(body.lastModified);
    if (!Number.isSafeInteger(fileSize) || fileSize < 0 || !Number.isSafeInteger(lastModified) || lastModified < 0) {
      return fail("Invalid file size or modification timestamp.");
    }
    const metadata = JSON.stringify({
      dataset,
      fileName,
      fileSize,
      lastModified,
      mode: "raw-staging"
    });
    await env.DB.prepare(
      "INSERT OR IGNORE INTO import_batches (id, source_name, snapshot_name, status, started_at, metadata_json) VALUES (?, ?, ?, 'running', strftime('%Y-%m-%dT%H:%M:%fZ','now'), ?)"
    ).bind(id, dataset, fileName, metadata).run();
    const result = await batchStatus(env, id);
    if (!result) return fail("Could not create import batch.", 500);
    let storedMetadata = {};
    try { storedMetadata = JSON.parse(result.metadata_json || "{}"); } catch {}
    if (
      storedMetadata.dataset !== dataset ||
      storedMetadata.fileName !== fileName ||
      storedMetadata.fileSize !== fileSize ||
      storedMetadata.lastModified !== lastModified
    ) {
      return fail("This batch ID is already associated with a different file snapshot.", 409);
    }
    return json({ success: true, batch: result });
  }

  const match = path.match(/^\/api\/admin\/batches\/([a-zA-Z0-9_-]{16,80})(?:\/(rows|finish))?$/);
  if (!match) return fail("Admin route not found.", 404);
  const id = match[1];
  const action = match[2] || "";

  if (method === "GET" && !action) {
    const result = await batchStatus(env, id);
    return result ? json({ success: true, batch: result }) : fail("Import batch not found.", 404);
  }

  if (method === "POST" && action === "rows") {
    const body = await readJson(request);
    if (!Array.isArray(body.rows) || body.rows.length < 1 || body.rows.length > MAX_ROWS_PER_REQUEST) {
      return fail("Send between 1 and 50 rows per request.");
    }
    const batch = await env.DB.prepare("SELECT id, source_name, status, metadata_json FROM import_batches WHERE id = ?").bind(id).first();
    if (!batch) return fail("Import batch not found.", 404);
    if (batch.status !== "running") return fail("This import batch is not accepting more rows.", 409);
    let metadata = {};
    try { metadata = JSON.parse(batch.metadata_json || "{}"); } catch {}
    const dataset = String(metadata.dataset || batch.source_name || "unknown");
    const statements = [];
    for (const row of body.rows) {
      const rowIndex = Number(row?.rowIndex);
      if (!Number.isSafeInteger(rowIndex) || rowIndex < 0 || !row.payload || typeof row.payload !== "object" || Array.isArray(row.payload)) {
        return fail("Each row needs a non-negative rowIndex and an object payload.");
      }
      const payload = JSON.stringify(row.payload);
      if (payload.length > 120_000) return fail("A single CSV row is too large.");
      const rowKey = dataset + ":" + rowIndex;
      statements.push(env.DB.prepare(
        "INSERT OR IGNORE INTO import_rows (id, batch_id, dataset, source_name, row_index, row_key, payload_json) VALUES (?, ?, ?, ?, ?, ?, ?)"
      ).bind(id + ":" + rowIndex, id, dataset, batch.source_name, rowIndex, rowKey, payload));
    }
    statements.push(env.DB.prepare(
      "UPDATE import_batches SET records_imported = (SELECT COUNT(*) FROM import_rows WHERE batch_id = ?), status = 'running', error_summary = NULL WHERE id = ?"
    ).bind(id, id));
    await env.DB.batch(statements);
    const result = await batchStatus(env, id);
    return json({ success: true, batch: result });
  }

  if (method === "POST" && action === "finish") {
    const batch = await env.DB.prepare("SELECT id, status FROM import_batches WHERE id = ?").bind(id).first();
    if (!batch) return fail("Import batch not found.", 404);
    if (batch.status === "completed") return json({ success: true, batch: await batchStatus(env, id) });
    const count = await env.DB.prepare("SELECT COUNT(*) AS total FROM import_rows WHERE batch_id = ?").bind(id).first();
    await env.DB.prepare(
      "UPDATE import_batches SET status = 'completed', records_total = ?, records_imported = ?, completed_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = ?"
    ).bind(count?.total || 0, count?.total || 0, id).run();
    return json({ success: true, batch: await batchStatus(env, id) });
  }

  return fail("Method not allowed.", 405);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/api/health") {
      return json({ success: true, service: "manga-admin", status: "online", version: "0.1.0" });
    }

    if (url.pathname.startsWith("/api/admin/")) {
      if (request.method !== "GET" && request.method !== "POST") return fail("Method not allowed.", 405);
      try {
        return await handleAdmin(request, env, url);
      } catch (error) {
        const message = error instanceof Error ? error.message : "Unexpected server error.";
        return fail(message, 500);
      }
    }

    if (env.ASSETS) return env.ASSETS.fetch(request);
    return new Response("Dashboard assets are not configured.", { status: 503 });
  }
};
