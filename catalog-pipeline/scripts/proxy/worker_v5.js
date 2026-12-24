/**
 * UNIFIED MANGA PROXY WORKER — v5.1 (Singleflight + Edge Cache + Stale-While-Revalidate)
 * --------------------------------------------------------------------------------------
 * Clean, fast, stampede-proof CORS + CORP + Referer image & API proxy.
 *
 * Cache Stampede Protection (for GET/HEAD):
 *   1. Edge Cache (`caches.default`) checks if a fresh response is already cached.
 *   2. Singleflight (`inFlight = new Map()`) coalesces concurrent misses per isolate:
 *      if 1,000 users request the same uncached URL at once, ONLY 1 upstream request
 *      fires; the other 999 await the same ArrayBuffer result (`X-Cache: COALESCED`).
 *      (Note: ArrayBuffer is cloned into a fresh Response per caller to prevent
 *       "Body has already been used" errors in Workers.)
 *   3. Stale-While-Revalidate (`stale-while-revalidate`) lets Cloudflare serve stale
 *      content instantly while refreshing asynchronously in the background.
 *
 * Supported origins:
 *   - Webtoons EN Originals & Canvas + pstatic.net images (auto Referer: https://www.webtoons.com/)
 *   - MangaDex API (strict Accept: application/json) + uploads + *.mangadex.network
 *   - Kitsu API (Accept: application/vnd.api+json) + media.kitsu.app / media.kitsu.io
 *   - AniList GraphQL + s4.anilist.co, ComicK, MangaBaka, AniWorks, Kuroiru, Jikan, MangaUpdates
 *   - Atsu.moe listed for completeness (note: cdn.atsu.moe currently blocks CF Worker egress IPs
 *     with 403; use a non-CF origin proxy like dashboard.py's /img or mirror locally once).
 *
 * Endpoints:
 *   GET /health                  -> JSON status, version, allowed hosts
 *   GET /?url=<https://...>      -> CORS/CORP-safe API + image proxy (GET / POST)
 *   GET /img?url=<https://...>   -> Image-optimized proxy (1d cache + 7d SWR, CORP: cross-origin)
 */

const ALLOWED_HOSTS = new Set([
  // Metadata / Chapter APIs
  "graphql.anilist.co",
  "api.mangadex.org",
  "api.jikan.moe",
  "kitsu.io",
  "kitsu.app",
  "api.mangaupdates.com",
  "kuroiru.co",
  "atsu.moe",
  "www.webtoons.com",
  "m.webtoons.com",
  "aniworks.net",
  "www.aniworks.net",
  // Image CDNs
  "cdn.atsu.moe",
  "s4.anilist.co",
  "uploads.mangadex.org",
  "media.kitsu.app",
  "media.kitsu.io",
  "meo.comick.pictures",
  "images.mangabaka.dev",
  "cdn.mangabaka.dev",
  "static.kuroiru.co",
  "swebtoon-phinf.pstatic.net",
  "webtoon-phinf.pstatic.net",
  "mangadot.net",
]);

const ALLOWED_SUFFIXES = [
  ".mangadex.network",
  ".pstatic.net",
  ".anilist.co",
  ".kitsu.app",
  ".kitsu.io",
  ".atsu.moe",
  ".mangabaka.dev",
  ".comick.pictures",
  ".aniworks.net",
];

// Per-isolate Singleflight map: cacheKey -> Promise<{ status, headers, body }>
const inFlight = new Map();
const MAX_CACHE_BYTES = 20 * 1024 * 1024; // 20 MB safety cap

function isAllowedHost(host) {
  return ALLOWED_HOSTS.has(host) || ALLOWED_SUFFIXES.some((s) => host.endsWith(s));
}

function isImageRequest(parsed, pathname) {
  if (pathname === "/img") return true;
  const host = parsed.hostname.toLowerCase();
  if (
    host === "cdn.atsu.moe" ||
    host.endsWith(".pstatic.net") ||
    host === "uploads.mangadex.org" ||
    host.endsWith(".mangadex.network") ||
    host === "s4.anilist.co" ||
    host.startsWith("media.kitsu.") ||
    host === "meo.comick.pictures" ||
    host.endsWith(".mangabaka.dev") ||
    host === "static.kuroiru.co"
  ) {
    return true;
  }
  return /\.(jpe?g|png|webp|avif|gif)(\?|$)/i.test(parsed.pathname);
}

const CORS_HEADERS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, HEAD, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type, Accept, Authorization, X-Proxy-Key",
  "Access-Control-Expose-Headers": "Retry-After, X-RateLimit-Remaining, Content-Type, X-Proxy-Version, X-Cache",
  "Cross-Origin-Resource-Policy": "cross-origin",
  "X-Proxy-Version": "5.1",
};

function buildUpstreamHeaders(request, host, isImg) {
  const isJsonApi =
    host === "api.mangadex.org" ||
    host === "graphql.anilist.co" ||
    host === "api.jikan.moe" ||
    host === "api.mangaupdates.com" ||
    host.includes("kitsu");

  const h = new Headers({
    "User-Agent": isJsonApi
      ? "KuroiruMangaMaster/5.1"
      : "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
  });

  const incomingAccept = request.headers.get("Accept");
  if (isImg) {
    h.set("Accept", "image/avif,image/webp,image/apng,image/*,*/*;q=0.8");
  } else if (host.includes("kitsu")) {
    h.set("Accept", "application/vnd.api+json");
  } else if (isJsonApi) {
    h.set("Accept", "application/json");
  } else if (incomingAccept) {
    h.set("Accept", incomingAccept);
  } else {
    h.set("Accept", "application/json, text/html, */*");
  }

  // Site-specific Referer headers
  if (host.endsWith(".pstatic.net") || host.includes("webtoons.com")) {
    h.set("Referer", "https://www.webtoons.com/");
  } else if (host.includes("atsu.moe")) {
    h.set("Referer", "https://atsu.moe/");
  } else if (host.includes("mangadex")) {
    h.set("Referer", "https://mangadex.org/");
  } else if (host.includes("kuroiru")) {
    h.set("Referer", "https://kuroiru.co/");
  } else if (host.includes("aniworks")) {
    h.set("Referer", "https://aniworks.net/");
  }
  return h;
}

function sanitizeResponseHeaders(upstreamHeaders, isImg, cacheStatus) {
  const out = new Headers(upstreamHeaders);
  // Remove upstream headers that block cross-origin browser <img> tags
  out.delete("cross-origin-resource-policy");
  out.delete("content-security-policy");
  out.delete("content-security-policy-report-only");
  out.delete("set-cookie");
  out.delete("x-frame-options");

  for (const [k, v] of Object.entries(CORS_HEADERS)) {
    out.set(k, v);
  }
  out.set("X-Cache", cacheStatus);
  if (isImg) {
    out.set("Cache-Control", "public, max-age=86400, s-maxage=86400, stale-while-revalidate=604800");
  } else {
    out.set("Cache-Control", "public, max-age=120, s-maxage=120, stale-while-revalidate=600");
  }
  return out;
}

function jsonError(msg, status) {
  return new Response(JSON.stringify({ error: msg }), {
    status,
    headers: { "Content-Type": "application/json", ...CORS_HEADERS },
  });
}

export default {
  async fetch(request, env, ctx) {
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS_HEADERS });
    }

    const reqUrl = new URL(request.url);

    // Optional secret key protection (active only if env.PROXY_KEY is configured)
    if (env && env.PROXY_KEY) {
      const provided = reqUrl.searchParams.get("key") || request.headers.get("X-Proxy-Key") || "";
      if (provided !== env.PROXY_KEY) {
        return jsonError("unauthorized", 401);
      }
    }

    if (reqUrl.pathname === "/health") {
      return new Response(
        JSON.stringify({
          ok: true,
          version: "5.1",
          features: ["singleflight", "edge_cache", "stale_while_revalidate", "corp_cross_origin"],
          allowed_hosts: ALLOWED_HOSTS.size,
          allowed_suffixes: ALLOWED_SUFFIXES,
        }),
        { status: 200, headers: { "Content-Type": "application/json", ...CORS_HEADERS } }
      );
    }

    const target = reqUrl.searchParams.get("url");
    if (!target) {
      return jsonError("Missing ?url= parameter. Usage: /?url=https://... or /img?url=https://...", 400);
    }

    let parsed;
    try {
      parsed = new URL(target);
    } catch {
      return jsonError("Invalid URL format", 400);
    }

    const host = parsed.hostname.toLowerCase();
    if (parsed.protocol !== "https:" || !isAllowedHost(host)) {
      return jsonError(`Domain not allowed: ${host}`, 403);
    }

    const isImg = isImageRequest(parsed, reqUrl.pathname);
    const isCacheableMethod = request.method === "GET" || request.method === "HEAD";
    const upstreamHeaders = buildUpstreamHeaders(request, host, isImg);

    // ── Non-cacheable POST path (e.g., AniList GraphQL) ──
    if (!isCacheableMethod) {
      upstreamHeaders.set("Content-Type", request.headers.get("Content-Type") || "application/json");
      try {
        const upstream = await fetch(parsed.toString(), {
          method: request.method,
          headers: upstreamHeaders,
          body: await request.text(),
          redirect: "follow",
        });
        const outHeaders = sanitizeResponseHeaders(upstream.headers, false, "BYPASS");
        outHeaders.set("Cache-Control", "no-store");
        return new Response(upstream.body, { status: upstream.status, headers: outHeaders });
      } catch (err) {
        return jsonError(`Upstream error: ${err.message}`, 502);
      }
    }

    // ── Cacheable GET / HEAD path with Edge Cache + Singleflight + SWR ──
    const cache = typeof caches !== "undefined" ? caches.default : null;
    const cacheKey = new Request(reqUrl.toString(), { method: "GET" });

    // 1) Try Cloudflare Edge Cache first
    if (cache) {
      const cached = await cache.match(cacheKey);
      if (cached) {
        const hitHeaders = new Headers(cached.headers);
        hitHeaders.set("X-Cache", "HIT");
        hitHeaders.set("X-Proxy-Version", "5.1");
        return new Response(request.method === "HEAD" ? null : cached.body, {
          status: cached.status,
          headers: hitHeaders,
        });
      }
    }

    // 2) Singleflight coalescing: if another request for this exact URL is already in flight,
    //    await its shared result instead of hammering upstream!
    const inflightKey = parsed.toString() + (isImg ? "|img" : "|api");
    let sharedPromise = inFlight.get(inflightKey);
    const isCoalesced = Boolean(sharedPromise);

    if (!sharedPromise) {
      sharedPromise = (async () => {
        const upstream = await fetch(parsed.toString(), {
          method: "GET",
          headers: upstreamHeaders,
          redirect: "follow",
          cf: {
            cacheEverything: true,
            cacheTtl: isImg ? 86400 : 120,
          },
        });
        const body = await upstream.arrayBuffer();
        const headerEntries = [...upstream.headers.entries()];
        return { status: upstream.status, headerEntries, body };
      })();
      inFlight.set(inflightKey, sharedPromise);
      // Always clean up map entry when request settles so memory never leaks
      sharedPromise.then(() => inFlight.delete(inflightKey), () => inFlight.delete(inflightKey));
    }

    try {
      const result = await sharedPromise;
      const cacheLabel = isCoalesced ? "COALESCED" : "MISS";
      const outHeaders = sanitizeResponseHeaders(result.headerEntries, isImg, cacheLabel);

      // Don't cache error responses (4xx / 5xx)
      if (result.status < 200 || result.status >= 300) {
        outHeaders.set("Cache-Control", "no-store");
      }

      // 3) Only the 1st request writes the successful response to Cloudflare Edge Cache
      if (
        !isCoalesced &&
        cache &&
        result.status === 200 &&
        result.body.byteLength <= MAX_CACHE_BYTES
      ) {
        const toCache = new Response(result.body.slice(0), {
          status: 200,
          headers: outHeaders,
        });
        if (ctx && typeof ctx.waitUntil === "function") {
          ctx.waitUntil(cache.put(cacheKey, toCache));
        }
      }

      return new Response(request.method === "HEAD" ? null : result.body.slice(0), {
        status: result.status,
        headers: outHeaders,
      });
    } catch (err) {
      return jsonError(`Upstream error: ${err.message}`, 502);
    }
  },
};
