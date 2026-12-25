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

async function handleAdmin(request, env, url) {
  if (!env.ADMIN_TOKEN) return fail("Admin access is not configured yet.", 503);
  if (!authorized(request, env)) return fail("Unauthorised.", 401);

  const path = url.pathname.replace(/\/+$/, "") || "/";
  const method = request.method;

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
