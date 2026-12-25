import http from "node:http";

const PORT = Number(process.env.PORT || 8080);
const MAX_IMAGE_BYTES = 1_950_000;
const ALLOWED_TYPES = new Set(["image/jpeg", "image/png", "image/webp", "image/avif"]);
const ID_PATTERN = /^[A-Za-z0-9_-]{1,160}$/;

function safeEqual(left, right) {
  if (typeof left !== "string" || typeof right !== "string" || left.length !== right.length) return false;
  let diff = 0;
  for (let i = 0; i < left.length; i++) diff |= left.charCodeAt(i) ^ right.charCodeAt(i);
  return diff === 0;
}

function sendJson(res, status, body) {
  res.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "cache-control": "no-store",
    "x-content-type-options": "nosniff"
  });
  res.end(JSON.stringify(body));
}

async function handle(req, res) {
  const url = new URL(req.url || "/", "http://localhost");

  if (url.pathname === "/health" && req.method === "GET") {
    return sendJson(res, 200, {
      success: true,
      service: "imgdb-readback-bridge",
      status: "online",
      configured: Boolean(process.env.BRIDGE_TOKEN && process.env.IMGDB_API_KEY)
    });
  }

  if (req.method !== "GET") {
    res.setHeader("allow", "GET");
    return sendJson(res, 405, { success: false, error: "Method not allowed." });
  }

  const match = url.pathname.match(/^\/bridge\/imgdb\/([A-Za-z0-9_-]{1,160})$/);
  if (!match || !ID_PATTERN.test(match[1])) {
    return sendJson(res, 404, { success: false, error: "Route not found." });
  }

  const bridgeToken = process.env.BRIDGE_TOKEN;
  const imgdbApiKey = process.env.IMGDB_API_KEY;
  if (!bridgeToken || !imgdbApiKey) {
    return sendJson(res, 503, { success: false, error: "Bridge secrets are not configured." });
  }
  if (!safeEqual(req.headers["x-bridge-token"], bridgeToken)) {
    return sendJson(res, 401, { success: false, error: "Unauthorized." });
  }

  const imageId = match[1];
  const upstreamUrl = "https://imgdb.xyz/i/" + encodeURIComponent(imageId);
  let upstream;
  try {
    upstream = await fetch(upstreamUrl, {
      method: "GET",
      headers: {
        "accept": "image/jpeg,image/png,image/webp,image/avif",
        "authorization": "Bearer " + imgdbApiKey
      },
      redirect: "follow",
      signal: AbortSignal.timeout(20_000)
    });
  } catch {
    return sendJson(res, 502, { success: false, error: "ImgDB readback request failed." });
  }

  const finalUrl = new URL(upstream.url || upstreamUrl);
  if (finalUrl.hostname !== "imgdb.xyz") {
    try { await upstream.body?.cancel(); } catch {}
    return sendJson(res, 502, { success: false, error: "ImgDB redirected to an unexpected host." });
  }

  if (!upstream.ok) {
    const status = upstream.status >= 400 && upstream.status <= 599 ? upstream.status : 502;
    try { await upstream.body?.cancel(); } catch {}
    return sendJson(res, status, { success: false, error: "ImgDB returned HTTP " + status + "." });
  }

  const contentType = (upstream.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
  if (!ALLOWED_TYPES.has(contentType)) {
    try { await upstream.body?.cancel(); } catch {}
    return sendJson(res, 502, { success: false, error: "ImgDB returned an unsupported content type." });
  }

  const declaredLength = Number(upstream.headers.get("content-length") || 0);
  if (declaredLength > MAX_IMAGE_BYTES) {
    try { await upstream.body?.cancel(); } catch {}
    return sendJson(res, 413, { success: false, error: "Image exceeds the 1.95 MB limit." });
  }

  const chunks = [];
  let totalBytes = 0;
  try {
    if (!upstream.body) throw new Error("Missing upstream body");
    const reader = upstream.body.getReader();
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      totalBytes += value.byteLength;
      if (totalBytes > MAX_IMAGE_BYTES) {
        await reader.cancel();
        return sendJson(res, 413, { success: false, error: "Image exceeds the 1.95 MB limit." });
      }
      chunks.push(Buffer.from(value));
    }
  } catch {
    return sendJson(res, 502, { success: false, error: "Could not read ImgDB response bytes." });
  }
  if (totalBytes < 1) {
    return sendJson(res, 502, { success: false, error: "ImgDB returned an empty image." });
  }
  const bytes = Buffer.concat(chunks, totalBytes);

  res.writeHead(200, {
    "content-type": contentType,
    "content-length": String(bytes.byteLength),
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "x-imgdb-bridge": "altare"
  });
  res.end(Buffer.from(bytes));
}

const server = http.createServer((req, res) => {
  handle(req, res).catch(() => {
    if (!res.headersSent) sendJson(res, 500, { success: false, error: "Unexpected bridge error." });
    else res.destroy();
  });
});

server.listen(PORT, "0.0.0.0", () => {
  console.log("ImgDB readback bridge listening on port " + PORT);
});
