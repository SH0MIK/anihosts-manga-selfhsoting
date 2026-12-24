/* ============================================================================
   ATSU (atsu.moe) — Browser Console Script
   ----------------------------------------------------------------------------
   atsu.moe kisi bhi page par developer console me paste karke chalao.
   Browser fetch HTTP/2 khud bolta hai isliye API direct chalti hai
   (Python urllib wahan 403 khata hai — curl wala Python script alag hai).

   Flow: filters -> explore pages (50/page) -> har title:
         /api/manga/page (metadata) + /api/manga/allChapters (poori list,
         multi-scan dedupe: official > scan score > pageCount) ->
         /api/read/chapter (direct CDN image URLs).
   Pause/Resume: IndexedDB me state save hota hai — page reload ke baad bhi
   Resume chalega. Export: ZIP (titles.json + 3 CSVs) ya alag downloads.
   LIVE UI: har title crawl hote hi table me dikhta hai (poster, title,
   chapters/images, flags). Alag JSON / Titles CSV / Chapters CSV /
   Images CSV download buttons bhi hain — JSZip ke bina bhi chalte hain.
   RUN MODES: Selected filters / Genre-wise automation (site ke saare
   genres auto-load, har genre alag crawl + dedupe) / Whole site.
   ========================================================================== */
(function () {
"use strict";
var BASE = "https://atsu.moe", CDN = "https://cdn.atsu.moe";

/* ---------------- pure helpers (Node-testable) ---------------- */
function absUrl(p) {
  if (!p) return null;
  if (/^https?:\/\//.test(p)) return p;
  if (p.indexOf("//") === 0) return "https:" + p;
  if (p.charAt(0) === "/") return CDN + p;
  return CDN + "/" + p;
}
function cdnStatic(rel) {
  if (!rel || typeof rel !== "string") return null;
  if (/^https?:/.test(rel)) return rel;
  if (rel.indexOf("/static/") === 0) return CDN + rel;
  if (rel.indexOf("static/") === 0) return CDN + "/" + rel;
  return CDN + "/static/" + rel.replace(/^\//, "");
}
var PUB = { Completed: "completed", Ongoing: "ongoing", Hiatus: "hiatus", Canceled: "canceled" };
var STATUS_PARAM = { completed: "Completed", ongoing: "Ongoing", hiatus: "Hiatus", canceled: "Canceled" };

function dedupeChapters(raw, scanScores) {
  var byNum = {};
  (raw || []).forEach(function (ch) {
    var k = String(ch.number);
    (byNum[k] = byNum[k] || []).push(ch);
  });
  function pref(ch) {
    var sc = (scanScores && scanScores[ch.scanlationMangaId]) || [0, ""];
    return [(ch.official ? 1 : 0), sc[0] || 0, ch.pageCount || 0];
  }
  var picked = Object.keys(byNum).map(function (k) {
    var g = byNum[k].slice().sort(function (a, b) {
      var pa = pref(a), pb = pref(b);
      for (var i = 0; i < 3; i++) { if (pa[i] !== pb[i]) return pb[i] - pa[i]; }
      return 0;
    });
    return g[0];
  });
  picked.sort(function (a, b) {
    return (a.number - b.number) || ((a.index || 0) - (b.index || 0));
  });
  return picked;
}

function buildImages(pages) {
  var imgs = [], seqOk = true;
  (pages || []).slice().sort(function (a, b) { return a.number - b.number; })
    .forEach(function (p, idx) {
      if (p.number !== idx) seqOk = false;
      imgs.push({ index: idx + 1, url: absUrl(p.image),
                  width: p.width || null, height: p.height || null });
    });
  return { images: imgs, seqOk: seqOk };
}

function isoOf(ms) { return ms ? new Date(ms).toISOString() : null; }
function yearOf(ms) { return ms ? new Date(ms).getUTCFullYear() : null; }
function csvEscape(v) {
  if (v === null || v === undefined) return "";
  var s = String(v);
  return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}

/* Node test export (browser me harmless) */
if (typeof module !== "undefined" && module.exports) {
  module.exports = { absUrl: absUrl, cdnStatic: cdnStatic, dedupeChapters: dedupeChapters,
                     buildImages: buildImages, PUB: PUB, STATUS_PARAM: STATUS_PARAM };
}

/* ---------------- browser-only below ---------------- */
if (typeof document === "undefined") return;
if (typeof window !== "undefined") {
  window.__atsuTest = { dedupeChapters: dedupeChapters, buildImages: buildImages,
                        absUrl: absUrl, cdnStatic: cdnStatic, PUB: PUB,
                        getState: function () { return state; } };
}

var DB_NAME = "atsuConsoleDB", STORE = "kv", STATE_KEY = "atsuStateV1";
var state = null;          // {queue:[code], cards:{}, idx, records:[], filters:{}}
var running = false, paused = false;
var sleep = function (ms) { return new Promise(function (r) { setTimeout(r, ms); }); };

function db() {
  return new Promise(function (res, rej) {
    var rq = indexedDB.open(DB_NAME, 1);
    rq.onupgradeneeded = function () { rq.result.createObjectStore(STORE); };
    rq.onsuccess = function () { res(rq.result); };
    rq.onerror = function () { rej(rq.error); };
  });
}
function idbSet(v) {
  return db().then(function (d) {
    return new Promise(function (res, rej) {
      var tx = d.transaction(STORE, "readwrite");
      tx.objectStore(STORE).put(v, STATE_KEY);
      tx.oncomplete = res; tx.onerror = function () { rej(tx.error); };
    });
  });
}
function idbGet() {
  return db().then(function (d) {
    return new Promise(function (res, rej) {
      var rq = d.transaction(STORE, "readonly").objectStore(STORE).get(STATE_KEY);
      rq.onsuccess = function () { res(rq.result || null); };
      rq.onerror = function () { rej(rq.error); };
    });
  });
}
function idbDel() {
  return db().then(function (d) {
    return new Promise(function (res) {
      d.transaction(STORE, "readwrite").objectStore(STORE).delete(STATE_KEY);
      res();
    });
  });
}
function saveState() { if (state) return idbSet(state).catch(function () {}); }

function getJSON(path) {
  return fetch(BASE + path, { credentials: "same-origin", headers: { "Accept": "application/json" } })
    .then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status + " " + path);
      return r.json();
    });
}

/* ---------------- UI ---------------- */
var panel = document.createElement("div");
panel.id = "atsu-panel";
panel.style.cssText = "position:fixed;top:12px;right:12px;z-index:999999;width:460px;max-height:calc(100vh - 24px);overflow-y:auto;" +
  "background:#14161c;color:#e6e8ee;border:1px solid #2b2f3a;border-radius:10px;" +
  "font:13px/1.45 system-ui;padding:12px;box-shadow:0 10px 30px rgba(0,0,0,.5)";
panel.innerHTML =
  "<div style='font-weight:700;font-size:15px;margin-bottom:8px'>Atsu Crawler</div>" +
  "<label>Genres (site se auto-load; koi select nahi = sab)</label>" +
  "<input id='at-genre-search' style='width:100%;box-sizing:border-box;margin:2px 0 4px;background:#1d2029;color:#fff;border:1px solid #333;border-radius:6px;padding:6px' placeholder='Genre search...'>" +
  "<div id='at-genres' style='height:110px;overflow:auto;background:#1d2029;border:1px solid #333;border-radius:6px;padding:6px;margin:2px 0 8px'>Genres load ho rahe hain...</div>" +
  "<label>Tags (comma list, autocomplete)</label>" +
  "<input id='at-tags' list='at-taglist' style='width:100%;box-sizing:border-box;margin:2px 0 8px;background:#1d2029;color:#fff;border:1px solid #333;border-radius:6px;padding:6px' placeholder='Swordplay, ...'>" +
  "<datalist id='at-taglist'></datalist>" +
  "<label>Types</label><div id='at-types' style='margin:2px 0 8px'>" +
  ["Manga", "Manhwa", "Manhua"].map(function (t) {
    return "<label style='margin-right:10px'><input type='checkbox' class='at-type' value='" + t + "' checked> " + t + "</label>";
  }).join("") + "</div>" +
  "<label>Status</label>" +
  "<select id='at-status' style='width:100%;margin:2px 0 8px;background:#1d2029;color:#fff;border:1px solid #333;border-radius:6px;padding:6px'>" +
  "<option value='all'>Sab</option><option value='completed'>Completed</option>" +
  "<option value='ongoing'>Ongoing</option><option value='hiatus'>Hiatus</option></select>" +
  "<label>Sort</label>" +
  "<select id='at-sort' style='width:100%;margin:2px 0 8px;background:#1d2029;color:#fff;border:1px solid #333;border-radius:6px;padding:6px'>" +
  "<option>popular</option><option>trending</option><option>topRated</option>" +
  "<option>recentlyAdded</option><option>released</option></select>" +
  "<label>Run mode (automation)</label>" +
  "<select id='at-runmode' style='width:100%;margin:2px 0 8px;background:#1d2029;color:#fff;border:1px solid #333;border-radius:6px;padding:6px'>" +
  "<option value='single' selected>Selected filters (single run)</option>" +
  "<option value='byGenre'>Genre-wise automation (har genre alag crawl + dedupe)</option>" +
  "<option value='whole'>Whole site (koi genre/tag filter nahi)</option></select>" +
  "<label style='display:block;margin:2px 0 8px'><input type='checkbox' id='at-autoscroll' checked> Browser page auto-scroll (crawl ke time)</label>" +
  "<label>Chapter mode</label>" +
  "<select id='at-mode' style='width:100%;margin:2px 0 8px;background:#1d2029;color:#fff;border:1px solid #333;border-radius:6px;padding:6px'>" +
  "<option value='latest'>Latest chapter only</option><option value='all' selected>All chapters</option><option value='none'>Metadata only</option></select>" +
  "<label>Max titles (0 = unlimited)</label>" +
  "<input id='at-limit' type='number' value='0' style='width:100%;box-sizing:border-box;margin:2px 0 10px;background:#1d2029;color:#fff;border:1px solid #333;border-radius:6px;padding:6px'>" +
  "<div style='display:flex;gap:6px;flex-wrap:wrap'>" +
  "<button id='at-start' style='background:#2f6fed;color:#fff;border:0;border-radius:6px;padding:7px 12px;cursor:pointer'>Start</button>" +
  "<button id='at-pause' style='background:#3a3f4f;color:#fff;border:0;border-radius:6px;padding:7px 12px;cursor:pointer'>Pause</button>" +
  "<button id='at-resume' style='background:#3a3f4f;color:#fff;border:0;border-radius:6px;padding:7px 12px;cursor:pointer'>Resume</button>" +
  "<button id='at-export' style='background:#1f8a4c;color:#fff;border:0;border-radius:6px;padding:7px 12px;cursor:pointer'>Export ZIP</button>" +
  "<button id='at-gallery-btn' style='background:#7c3aed;color:#fff;border:0;border-radius:6px;padding:7px 12px;cursor:pointer'>🖼 Poster Gallery</button>" +
  "<button id='at-full-btn' style='background:#0f766e;color:#fff;border:0;border-radius:6px;padding:7px 12px;cursor:pointer'>⛶ Full UI</button>" +
  "<button id='at-clear' style='background:#8a2f2f;color:#fff;border:0;border-radius:6px;padding:7px 12px;cursor:pointer'>Clear</button></div>" +
  "<div style='display:flex;gap:6px;flex-wrap:wrap;margin-top:8px'>" +
  "<button id='at-dl-json' style='background:#14532d;color:#fff;border:0;border-radius:6px;padding:6px 10px;cursor:pointer'>JSON</button>" +
  "<button id='at-dl-titles' style='background:#14532d;color:#fff;border:0;border-radius:6px;padding:6px 10px;cursor:pointer'>Titles CSV</button>" +
  "<button id='at-dl-chapters' style='background:#14532d;color:#fff;border:0;border-radius:6px;padding:6px 10px;cursor:pointer'>Chapters CSV</button>" +
  "<button id='at-dl-images' style='background:#14532d;color:#fff;border:0;border-radius:6px;padding:6px 10px;cursor:pointer'>Images CSV</button></div>" +
  "<div id='at-live' style='height:210px;overflow:auto;background:#0d0f14;border:1px solid #262a35;border-radius:6px;padding:6px;margin-top:8px'><table style='width:100%;border-collapse:collapse;font-size:11px'><thead><tr>" +
  "<th style='text-align:left;color:#9fb4d8;padding:2px 4px;width:44px'>Poster</th>" +
  "<th style='text-align:left;color:#9fb4d8;padding:2px 4px'>Title (live)</th>" +
  "<th style='text-align:left;color:#9fb4d8;padding:2px 4px;width:74px'>Ch / Img</th>" +
  "<th style='text-align:left;color:#9fb4d8;padding:2px 4px;width:110px'>Flags</th></tr></thead><tbody id='at-live-body'></tbody></table></div>" +
  "<div id='at-stats' style='margin-top:8px;color:#9fb4d8'>Ready</div>" +
  "<div id='at-log' style='height:150px;overflow:auto;background:#0d0f14;border:1px solid #262a35;border-radius:6px;padding:6px;margin-top:8px;font-size:11px;white-space:pre-wrap'></div>";
document.body.appendChild(panel);

var gallery = document.createElement("div");
gallery.id = "at-gallery";
gallery.style.cssText = "position:fixed;inset:0;z-index:1000000;background:#0d0f14;color:#e6e8ee;display:none;overflow-y:auto;font:13px/1.45 system-ui";
gallery.innerHTML =
  "<div style='position:sticky;top:0;background:#14161c;border-bottom:1px solid #2b2f3a;padding:12px 16px;display:flex;gap:10px;align-items:center;flex-wrap:wrap;z-index:2'>" +
  "<div style='font-weight:700;font-size:16px'>🖼 Poster Gallery</div>" +
  "<span id='at-gal-count' style='color:#9fb4d8'>Titles: 0</span>" +
  "<button id='at-gal-autoscroll' style='background:#15803d;color:#fff;border:0;border-radius:6px;padding:6px 10px;cursor:pointer'>Auto-scroll: ON</button>" +
  "<span id='at-gal-status' style='color:#e8b34b;font-size:12px;flex-basis:100%'>Ready — Start dabao</span>" +
  "<input id='at-gal-search' placeholder='Search title...' style='flex:1;min-width:160px;background:#1d2029;color:#fff;border:1px solid #333;border-radius:6px;padding:7px'>" +
  "<button id='at-gal-close' style='background:#8a2f2f;color:#fff;border:0;border-radius:6px;padding:7px 14px;cursor:pointer'>✕ Close (panel wapas)</button></div>" +
  "<div id='at-gal-grid' style='display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:14px;padding:16px'></div>";
document.body.appendChild(gallery);
var galAutoScroll = true;
var galUserHold = false;
var liveHold = false;
var lastUserInteract = 0;
var pageScrollTimer = null;
function galStatus(txt) { var el = $("at-gal-status"); if (el) el.textContent = txt; }
function galBtnTxt() {
  var b = $("at-gal-autoscroll");
  if (b) b.textContent = !galAutoScroll ? "Auto-scroll: OFF" : (galUserHold ? "Auto-scroll: PAUSED ⏸" : "Auto-scroll: ON");
}
gallery.addEventListener("scroll", function () {
  var dist = gallery.scrollHeight - gallery.scrollTop - gallery.clientHeight;
  galUserHold = dist > 250;
  galBtnTxt();
});
gallery.addEventListener("wheel", function () { galUserHold = true; galBtnTxt(); }, { passive: true });
gallery.addEventListener("touchstart", function () { galUserHold = true; galBtnTxt(); }, { passive: true });
var liveBox0 = $("at-live");
if (liveBox0) liveBox0.addEventListener("scroll", function () {
  liveHold = (liveBox0.scrollHeight - liveBox0.scrollTop - liveBox0.clientHeight) > 80;
});
["wheel", "touchstart", "keydown"].forEach(function (ev) {
  window.addEventListener(ev, function () { lastUserInteract = Date.now(); }, { passive: true });
});

function $(id) { return document.getElementById(id); }
function log(msg) {
  var el = $("at-log");
  if (el) { el.textContent += msg + "\n"; el.scrollTop = el.scrollHeight; }
  console.log("[atsu]", msg);
}
function stats() {
  var el = $("at-stats");
  if (!el || !state) return;
  var imgs = state.records.reduce(function (a, r) {
    return a + r.chapters.reduce(function (x, c) { return x + c.images.length; }, 0);
  }, 0);
  el.textContent = "Titles " + state.records.length + "/" + state.queue.length +
    " · idx " + state.idx + " · images " + imgs + (paused ? " · PAUSED" : "") +
    (state.filters && state.filters.runmode ? " · run=" + state.filters.runmode : "");
}
function addGalleryCard(rec, phase) {
  var grid = $("at-gal-grid");
  if (!grid || !rec) return;
  var sid = rec.seriesId || rec.id || "";
  var card = null, i;
  if (sid) {
    for (i = 0; i < grid.children.length; i++) {
      if (grid.children[i].getAttribute("data-id") === String(sid)) { card = grid.children[i]; break; }
    }
  }
  var isNew = !card;
  if (!card) {
    card = document.createElement("div");
    card.setAttribute("data-id", String(sid));
    card.style.cssText = "background:#14161c;border:1px solid #2b2f3a;border-radius:10px;overflow:hidden";
    var im0 = document.createElement("img");
    im0.className = "gal-poster"; im0.loading = "lazy"; im0.alt = "";
    im0.style.cssText = "width:100%;aspect-ratio:3/4;object-fit:cover;display:block;background:#262a35";
    card.appendChild(im0);
    var body0 = document.createElement("div"); body0.style.cssText = "padding:8px 10px";
    var pill0 = document.createElement("div"); pill0.className = "gal-pill";
    pill0.style.cssText = "display:inline-block;padding:1px 8px;border-radius:10px;font-size:10px;font-weight:700;margin-bottom:4px";
    body0.appendChild(pill0);
    var t0 = document.createElement("div"); t0.className = "gal-title"; t0.style.cssText = "font-weight:700;font-size:13px;color:#e6e8ee";
    body0.appendChild(t0);
    var m0 = document.createElement("div"); m0.className = "gal-meta"; m0.style.cssText = "color:#9fb4d8;font-size:11px;margin-top:2px";
    body0.appendChild(m0);
    var c0 = document.createElement("div"); c0.className = "gal-counts"; c0.style.cssText = "color:#9fb4d8;font-size:11px;margin-top:2px";
    body0.appendChild(c0);
    var f0 = document.createElement("div"); f0.className = "gal-flags"; f0.style.cssText = "color:#e8b34b;font-size:10px;margin-top:3px";
    body0.appendChild(f0);
    card.appendChild(body0);
    grid.appendChild(card);
  }
  card.setAttribute("data-title", (rec.title || "").toLowerCase());
  card.setAttribute("data-phase", phase || "done");
  var im = card.querySelector(".gal-poster");
  if (im && (rec.posterUrl || rec.posterMedium)) im.src = rec.posterUrl || rec.posterMedium;
  var t = card.querySelector(".gal-title");
  if (t) t.textContent = rec.title || "—";
  var m = card.querySelector(".gal-meta");
  if (m) m.textContent = [rec.type, rec.publicationStatus, (rec.score !== null && rec.score !== undefined) ? ("\u2605 " + rec.score) : null].filter(Boolean).join(" \u00b7 ");
  var imgs = (rec.chapters || []).reduce(function (a, c) { return a + (c.images || []).length; }, 0);
  var cc = card.querySelector(".gal-counts");
  if (cc) cc.textContent = phase === "queued" ? "⏳ Queue me hai — processing waiting" : "Chapters: " + (rec.chapters || []).length + " · Images: " + imgs;
  var pill = card.querySelector(".gal-pill");
  if (pill) {
    if (phase === "queued") { pill.textContent = "⏳ Queue"; pill.style.background = "#1d4ed8"; pill.style.color = "#fff"; }
    else if ((rec.status || []).indexOf("SERIES_PAGE_FAILED") >= 0) { pill.textContent = "✗ Failed"; pill.style.background = "#b91c1c"; pill.style.color = "#fff"; }
    else { pill.textContent = "✓ Done"; pill.style.background = "#15803d"; pill.style.color = "#fff"; }
  }
  var fl = card.querySelector(".gal-flags");
  if (fl) fl.textContent = phase === "queued" ? "waiting…" : ((rec.status || []).join("|") || "NONE");
  if (isNew && galAutoScroll && !galUserHold) {
    try { card.scrollIntoView({ behavior: "smooth", block: "nearest" }); } catch (e) {}
    try { gallery.scrollTop = gallery.scrollHeight; } catch (e) {}
  }
  var cnt = $("at-gal-count");
  if (cnt) cnt.textContent = "Titles: " + grid.children.length + " · Done: " + grid.querySelectorAll('[data-phase="done"]').length;
}
function addLiveRow(rec) {
  var tb = $("at-live-body");
  if (!tb || !rec) return;
  var imgs = (rec.chapters || []).reduce(function (a, c) { return a + (c.images || []).length; }, 0);
  var tr = document.createElement("tr");
  var td0 = document.createElement("td"); td0.style.cssText = "padding:2px 4px;vertical-align:top";
  if (rec.posterUrl) {
    var im = document.createElement("img");
    im.src = rec.posterUrl; im.alt = "";
    im.style.cssText = "width:34px;height:48px;object-fit:cover;border-radius:3px;background:#262a35;display:block";
    td0.appendChild(im);
  } else td0.textContent = "—";
  var td1 = document.createElement("td"); td1.style.cssText = "padding:2px 4px;vertical-align:top;color:#e6e8ee";
  var cat = state && state.cards && state.cards[rec.seriesId] && state.cards[rec.seriesId].cat;
  td1.textContent = (rec.title || "—") + (rec.type ? " · " + rec.type : "") + (cat ? " · 📂" + cat : "");
  var td2 = document.createElement("td"); td2.style.cssText = "padding:2px 4px;vertical-align:top;color:#9fb4d8";
  td2.textContent = (rec.chapters || []).length + " / " + imgs;
  var td3 = document.createElement("td"); td3.style.cssText = "padding:2px 4px;vertical-align:top;color:#e8b34b";
  td3.textContent = (rec.status || []).join("|") || "NONE";
  tr.appendChild(td0); tr.appendChild(td1); tr.appendChild(td2); tr.appendChild(td3);
  tb.appendChild(tr);
  var box = $("at-live");
  if (box && !liveHold) box.scrollTop = box.scrollHeight;
  addGalleryCard(rec, "done");
}
function readFilters() {
  var types = Array.prototype.map.call(document.querySelectorAll(".at-type"),
    function (c) { return c.checked ? c.value : null; }).filter(Boolean);
  var genreList = Array.prototype.map.call(document.querySelectorAll(".at-genre-cb"),
    function (c) { return c.checked ? { id: c.value, name: c.getAttribute("data-name") || c.value } : null; }).filter(Boolean);
  return {
    genre: genreList.map(function (g) { return g.name; }).join(","),
    genreIds: genreList.map(function (g) { return g.id; }).join(","),
    genreList: genreList,
    tags: $("at-tags") ? $("at-tags").value.trim() : "",
    types: types,
    status: $("at-status").value,
    sort: $("at-sort").value,
    runmode: $("at-runmode").value,
    mode: $("at-mode").value,
    limit: parseInt($("at-limit").value || "0", 10) || 0
  };
}

var filtersCache = null;
function loadFilters() {
  if (filtersCache) return Promise.resolve(filtersCache);
  return getJSON("/api/explore/availableFilters").then(function (f) { filtersCache = f; return f; });
}
function genreIds(names) {
  if (!names) return Promise.resolve("");
  var parts = names.split(",").map(function (s) { return s.trim(); }).filter(Boolean);
  if (!parts.length) return Promise.resolve("");
  if (parts.every(function (p) { return /^\d+$/.test(p); })) return Promise.resolve(parts.join(","));
  var load = loadFilters();
  return load.then(function (f) {
    var byName = {};
    (f.genres || []).forEach(function (g) { byName[String(g.name).toLowerCase()] = String(g.id); });
    var out = [];
    parts.forEach(function (p) {
      if (/^\d+$/.test(p)) out.push(p);
      else if (byName[p.toLowerCase()]) out.push(byName[p.toLowerCase()]);
      else log("genre nahi mila: " + p);
    });
    return out.join(",");
  });
}

function crawlCards(f) {
  return Promise.all([
    f.genreIds ? Promise.resolve(f.genreIds) : genreIds(f.genre),
    f.tags ? resolveTags(f.tags) : Promise.resolve("")
  ]).then(function (pair) {
    var gids = pair[0], tids = pair[1];
    var cards = {}, order = [];
    function page(n) {
      var params = [["limit", "50"], ["page", String(n)], ["sort", f.sort], ["mediums", "Comic"]];
      if (gids) params.push(["genres", gids]);
      if (tids) params.push(["tags", tids]);
      if (f.types && f.types.length) params.push(["types", f.types.join(",")]);
      if (STATUS_PARAM[f.status]) params.push(["status", STATUS_PARAM[f.status]]);
      var qs = params.map(function (p) { return p[0] + "=" + encodeURIComponent(p[1]); }).join("&");
      return getJSON("/api/rs/search/series?" + qs).then(function (d) {
        var items = d.items || [], fresh = 0;
        items.forEach(function (it) {
          if (it.id && !cards[it.id]) {
            cards[it.id] = {
              code: it.id, title: it.title, type: it.type, statusRaw: it.status,
              score: it.mbRating, year: it.year,
              poster: cdnStatic(it.poster), posterMedium: cdnStatic(it.posterMedium),
              posterSmall: cdnStatic(it.posterSmall), medium: it.medium
            };
            order.push(it.id); fresh++;
            addGalleryCard({ seriesId: it.id, title: cards[it.id].title, type: cards[it.id].type,
              posterUrl: cards[it.id].posterSmall || cards[it.id].poster,
              posterMedium: cards[it.id].posterMedium, chapters: [], status: [] }, "queued");
          }
        });
        log("explore page " + n + ": " + items.length + " items, " + fresh + " naye (total " + order.length + ")");
        galStatus("📂 " + (f.genre || "Whole site") + " · page " + n + " · is category me titles: " + order.length);
        if (!items.length || fresh === 0) return order;
        if (f.limit && order.length >= f.limit) return order;
        return sleep(150).then(function () { return page(n + 1); });
      });
    }
    return page(1).then(function () { return { cards: cards, order: order }; });
  });
}

function resolveTags(names) {
  if (!names) return Promise.resolve("");
  var parts = names.split(",").map(function (s) { return s.trim(); }).filter(Boolean);
  if (!parts.length) return Promise.resolve("");
  return loadFilters().then(function (f) {
    var byName = {};
    (f.tags || []).forEach(function (t) {
      var k = String(t.name).toLowerCase();
      if (!byName[k]) byName[k] = String(t.id);
    });
    var out = [];
    parts.forEach(function (p) {
      if (/^\d+$/.test(p)) out.push(p);
      else if (byName[p.toLowerCase()]) out.push(byName[p.toLowerCase()]);
      else log("tag nahi mila: " + p);
    });
    return out.join(",");
  });
}

function loadFilterOptions() {
  return loadFilters().then(function (f) {
    var tc = $("at-types");
    if (tc && f.types && f.types.length) {
      tc.innerHTML = "";
      f.types.forEach(function (t) {
        var lb = document.createElement("label"); lb.style.marginRight = "10px";
        var cb = document.createElement("input");
        cb.type = "checkbox"; cb.className = "at-type"; cb.value = t.id; cb.checked = true;
        lb.appendChild(cb); lb.appendChild(document.createTextNode(" " + t.name));
        tc.appendChild(lb);
      });
    }
    var ss = $("at-status");
    if (ss && f.statuses && f.statuses.length) {
      var cur = ss.value;
      ss.innerHTML = "";
      var o0 = document.createElement("option"); o0.value = "all"; o0.textContent = "Sab";
      ss.appendChild(o0);
      f.statuses.forEach(function (st) {
        var o = document.createElement("option");
        o.value = String(st.id).toLowerCase(); o.textContent = st.name;
        ss.appendChild(o);
      });
      ss.value = cur || "all";
    }
    var gc = $("at-genres");
    if (gc && f.genres) {
      gc.innerHTML = "";
      f.genres.forEach(function (g) {
        var lb = document.createElement("label"); lb.style.cssText = "display:block;margin:2px 0";
        var cb = document.createElement("input");
        cb.type = "checkbox"; cb.className = "at-genre-cb"; cb.value = String(g.id);
        cb.setAttribute("data-name", g.name);
        lb.appendChild(cb); lb.appendChild(document.createTextNode(" " + g.name));
        gc.appendChild(lb);
      });
      var gs = $("at-genre-search");
      if (gs) gs.addEventListener("input", function () {
        var q = gs.value.toLowerCase();
        Array.prototype.forEach.call(document.querySelectorAll(".at-genre-cb"), function (cb2) {
          var lb2 = cb2.parentElement;
          lb2.style.display = lb2.textContent.toLowerCase().indexOf(q) >= 0 ? "block" : "none";
        });
      });
    }
    var dl = $("at-taglist");
    if (dl && f.tags) {
      var frag = document.createDocumentFragment();
      f.tags.forEach(function (t) {
        var op = document.createElement("option");
        op.value = t.name; op.label = String(t.id) + " - " + (t.group || "");
        frag.appendChild(op);
      });
      dl.appendChild(frag);
    }
    log("Site filters load ho gaye: " + (f.genres || []).length + " genres, " +
        (f.tags || []).length + " tags, " + (f.types || []).length + " types. " +
        "Genre-wise mode ke liye Run mode = Genre-wise automation chuno.");
  }).catch(function (e) { log("Filters load fail (defaults use honge): " + e.message); });
}

function crawlByGenre(f) {
  var merged = { cards: {}, order: [] };
  return loadFilters().then(function (filters) {
    var list = (f.genreList && f.genreList.length) ? f.genreList : (filters.genres || []);
    if (!list.length) return crawlCards(f);
    var chain = Promise.resolve();
    list.forEach(function (g, gi) {
      chain = chain.then(function () {
        if (f.limit && merged.order.length >= f.limit) return merged;
        var per = Object.assign({}, f, { genre: g.name, genreIds: String(g.id),
          limit: f.limit ? (f.limit - merged.order.length) : 0 });
        log("📂 Category [" + (gi + 1) + "/" + list.length + "] " + g.name + " crawl shuru...");
        galStatus("📂 Category [" + (gi + 1) + "/" + list.length + "] " + g.name + " — saare pages auto-crawl ho rahe hain");
        return crawlCards(per).then(function (res) {
          var fresh = 0;
          res.order.forEach(function (id) {
            if (!merged.cards[id]) {
              var c = res.cards[id]; c.cat = g.name;
              merged.cards[id] = c; merged.order.push(id); fresh++;
            }
          });
          log("📂 " + g.name + " done: " + res.order.length + " titles, " + fresh +
              " naye (total " + merged.order.length + ")");
          return sleep(300);
        });
      });
    });
    return chain.then(function () { return merged; });
  });
}

function fallbackRecord(card, why) {
  return {
    seriesId: card.code, titleId: card.code, slug: card.code,
    url: BASE + "/manga/" + card.code, title: card.title, type: card.type,
    publicationStatus: PUB[card.statusRaw] || null, contentRating: null,
    year: card.year, score: card.score, rank: null, follows: null, views: null,
    author: null, authors: [], artists: [], genres: [], genreIds: [],
    tags: [], tagIds: [], altTitles: [], synopsis: null,
    posterUrl: card.poster, posterMedium: card.posterMedium, posterSmall: card.posterSmall,
    bannerUrl: null, bannerIsSeparate: false, bannerNote: "NO_BANNER_ON_SITE",
    chapters: [], chapterCount: 0, chapterListTotal: 0,
    status: [why || "SERIES_PAGE_FAILED"]
  };
}

function buildTitle(card, mode) {
  var code = card.code, flags = [];
  var rec = {
    seriesId: code, titleId: code, slug: code, url: BASE + "/manga/" + code,
    title: card.title, type: card.type,
    publicationStatus: PUB[card.statusRaw] || ((card.statusRaw || "").toLowerCase() || null),
    contentRating: null, year: card.year, score: card.score, rank: null,
    follows: null, views: null, author: null, authors: [], artists: [],
    genres: [], genreIds: [], tags: [], tagIds: [], altTitles: [], synopsis: null,
    posterUrl: card.poster, posterMedium: card.posterMedium, posterSmall: card.posterSmall,
    bannerUrl: null, bannerIsSeparate: false, bannerNote: "NO_BANNER_ON_SITE",
    chapters: [], chapterCount: 0, chapterListTotal: 0, status: flags
  };
  return getJSON("/api/manga/page?id=" + encodeURIComponent(code)).then(function (pd) {
    var mp = pd.mangaPage || {};
    if (!mp.title && !mp.id) throw new Error("empty mangaPage");
    if (mp.title) rec.title = mp.title;
    rec.type = mp.type || rec.type;
    rec.publicationStatus = PUB[mp.status] || ((mp.status || "").toLowerCase() || null);
    rec.year = yearOf(mp.released) || rec.year;
    if (mp.avgRating !== null && mp.avgRating !== undefined) rec.score = Math.round(mp.avgRating * 100) / 100;
    rec.views = mp.views || null;
    rec.contentRating = mp.isAdult ? "adult" : null;
    rec.authors = (mp.authors || []).filter(function (a) { return a.type === "Author"; }).map(function (a) { return a.name; });
    rec.artists = (mp.authors || []).filter(function (a) { return a.type === "Artist"; }).map(function (a) { return a.name; });
    rec.author = rec.authors.join(", ") || rec.artists.join(", ") || null;
    rec.genres = (mp.genres || []).map(function (g) { return g.name; });
    rec.genreIds = (mp.genres || []).map(function (g) { return String(g.id); });
    rec.tags = (mp.tags || []).map(function (t) { return t.name; });
    rec.tagIds = (mp.tags || []).map(function (t) { return String(t.id); });
    rec.synopsis = mp.synopsis || null;
    rec.altTitles = (mp.otherNames || []).filter(function (n) { return n && n !== rec.title; });
    var posterD = mp.poster || {};
    rec.posterUrl = cdnStatic(posterD.image) || rec.posterUrl;
    rec.posterMedium = cdnStatic(posterD.mediumImage) || rec.posterMedium || rec.posterUrl;
    rec.posterSmall = cdnStatic(posterD.smallImage) || rec.posterSmall || rec.posterUrl;
    if (mp.banner && mp.banner.url) {
      rec.bannerUrl = cdnStatic(mp.banner.url);
      rec.bannerIsSeparate = true; rec.bannerNote = null;
    } else { rec.bannerUrl = rec.posterUrl; }
    if (!rec.posterUrl) flags.push("MISSING_POSTER");
    rec.headerChapterCount = mp.totalChapterCount || null;
    if ((mp.medium || "").toLowerCase() === "novel") {
      flags.push("NOVEL_UNSUPPORTED");
      rec.chapterCount = mp.totalChapterCount || mp.distinctChapterCount || 0;
      return rec;
    }
    var scanScores = {};
    (mp.scanlators || []).forEach(function (s) { scanScores[s.id] = [s.score || 0, s.name || ""]; });
    return getJSON("/api/manga/allChapters?mangaId=" + encodeURIComponent(code))
      .catch(function () { flags.push("CHAPTER_LIST_PARTIAL"); return { chapters: mp.chapters || [] }; })
      .then(function (ad) {
        var raw = ad.chapters || [];
        rec.chapterListTotal = raw.length;
        var chapters = dedupeChapters(raw, scanScores);
        if (!chapters.length) flags.push("NO_CHAPTERS_ON_SITE");
        var wanted = chapters;
        if (mode === "latest" && chapters.length) wanted = [chapters[chapters.length - 1]];
        if (mode === "none") wanted = [];
        rec.chapterCount = mode === "none" ? chapters.length : 0;
        var chain = Promise.resolve();
        wanted.forEach(function (ch) {
          chain = chain.then(function () {
            var out = {
              chapterId: ch.id, numericId: null,
              number: (ch.number === null || ch.number === undefined) ? null : Number(ch.number),
              volume: null, label: ch.title || ("Chapter " + ch.number), language: "en",
              updatedAt: isoOf(ch.createdAt), url: BASE + "/read/" + code + "/" + ch.id,
              listedPages: ch.pageCount || null, imageCount: 0, images: [],
              scanId: ch.scanlationMangaId || null,
              scan: (scanScores[ch.scanlationMangaId] || [])[1] || null
            };
            if (mode === "none") { rec.chapters.push(out); return null; }
            return getJSON("/api/read/chapter?mangaId=" + encodeURIComponent(code) +
                           "&chapterId=" + encodeURIComponent(ch.id))
              .then(function (cd) {
                var built = buildImages((cd.readChapter || {}).pages || []);
                out.images = built.images; out.imageCount = built.images.length;
                if (ch.pageCount !== null && ch.pageCount !== undefined &&
                    built.images.length !== ch.pageCount && flags.indexOf("IMAGE_COUNT_MISMATCH") < 0)
                  flags.push("IMAGE_COUNT_MISMATCH");
                if (!built.seqOk && flags.indexOf("IMAGE_SEQUENCE_GAP") < 0) flags.push("IMAGE_SEQUENCE_GAP");
                if (!built.images.length && flags.indexOf("CHAPTER_IMAGES_MISSING") < 0)
                  flags.push("CHAPTER_IMAGES_MISSING");
                rec.chapters.push(out);
              })
              .catch(function (e) {
                if (flags.indexOf("CHAPTER_PAGE_FAILED") < 0) flags.push("CHAPTER_PAGE_FAILED");
                log("chapter fail " + code + "/" + ch.id + ": " + e.message);
                rec.chapters.push(out);
              })
              .then(function () { return sleep(60); });
          });
        });
        return chain.then(function () {
          if (mode !== "none") rec.chapterCount = rec.chapters.length;
          return rec;
        });
      });
  }).catch(function (e) {
    flags.push("SERIES_PAGE_FAILED");
    if (!rec.posterUrl && flags.indexOf("MISSING_POSTER") < 0) flags.push("MISSING_POSTER");
    log("series fail " + code + ": " + e.message);
    return rec;
  });
}

function waitUnpaused() {
  return new Promise(function (res) {
    (function chk() { if (!paused) res(); else setTimeout(chk, 250); })();
  });
}

function runLoop() {
  if (running) return;
  running = true; paused = false;
  (function next() {
    if (!state || state.idx >= state.queue.length) {
      running = false;
      if (pageScrollTimer) { clearInterval(pageScrollTimer); pageScrollTimer = null; }
      galStatus("✅ DONE — " + (state ? state.records.length : 0) + " titles");
      log("DONE — " + (state ? state.records.length : 0) + " titles. Export karo.");
      stats(); saveState();
      return;
    }
    waitUnpaused().then(function () {
      var code = state.queue[state.idx];
      var card = state.cards[code] || { code: code };
      return buildTitle(card, state.filters.mode).then(function (rec) {
        state.records.push(rec);
        state.idx++;
        saveState(); stats(); addLiveRow(rec);
        galStatus("⚙️ Processing " + state.idx + "/" + state.queue.length + ": " + (rec.title || ""));
        log("[" + state.idx + "/" + state.queue.length + "] " + rec.title +
            " flags=" + (rec.status.join("|") || "NONE"));
        return sleep(120);
      }).catch(function (e) {
        state.records.push(fallbackRecord(card));
        state.idx++; saveState(); stats(); addLiveRow(state.records[state.records.length - 1]);
        log("fail " + code + ": " + e.message);
      }).then(next);
    });
  })();
}

/* ---------------- CSV / ZIP export ---------------- */
function titlesCsv(records) {
  var rows = [["seriesId", "slug", "title", "type", "status", "score", "author",
               "genres", "posterUrl", "bannerUrl", "chapterCount", "flags"]];
  records.forEach(function (r) {
    rows.push([r.seriesId, r.slug, r.title, r.type, r.publicationStatus, r.score,
               r.author, (r.genres || []).join("|"), r.posterUrl, r.bannerUrl,
               r.chapterCount, (r.status || []).join("|")]);
  });
  return rows.map(function (r) { return r.map(csvEscape).join(","); }).join("\n") + "\n";
}
function chaptersCsv(records) {
  var rows = [["seriesId", "slug", "chapterId", "numericId", "number", "volume", "label",
               "language", "listedPages", "imageCount", "url"]];
  records.forEach(function (r) {
    (r.chapters || []).forEach(function (c) {
      rows.push([r.seriesId, r.slug, c.chapterId, c.numericId, c.number, c.volume,
                 c.label, c.language, c.listedPages, c.imageCount, c.url]);
    });
  });
  return rows.map(function (r) { return r.map(csvEscape).join(","); }).join("\n") + "\n";
}
function imagesCsv(records) {
  var rows = [["seriesId", "slug", "chapterId", "pageIndex", "url"]];
  records.forEach(function (r) {
    (r.chapters || []).forEach(function (c) {
      (c.images || []).forEach(function (im) {
        rows.push([r.seriesId, r.slug, c.chapterId, im.index, im.url]);
      });
    });
  });
  return rows.map(function (r) { return r.map(csvEscape).join(","); }).join("\n") + "\n";
}
function download(name, text, type) {
  var a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type: type || "text/plain" }));
  a.download = name; document.body.appendChild(a); a.click();
  setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 500);
}
function buildFiles() {
  return {
    "titles.json": JSON.stringify(state.records, null, 1),
    "titles.csv": titlesCsv(state.records),
    "chapters.csv": chaptersCsv(state.records),
    "chapter_images.csv": imagesCsv(state.records)
  };
}
function exportAll() {
  if (!state || !state.records.length) { log("Export ke liye pehle kuch crawl karo."); return; }
  var files = buildFiles();
  var done = function () { log("Export ho gaya (" + state.records.length + " titles)."); };
  if (window.JSZip) {
    var zip = new JSZip();
    Object.keys(files).forEach(function (k) { zip.file(k, files[k]); });
    zip.generateAsync({ type: "blob" }).then(function (blob) {
      var a = document.createElement("a");
      a.href = URL.createObjectURL(blob); a.download = "atsu_export.zip";
      document.body.appendChild(a); a.click();
      setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 500);
      done();
    });
  } else {
    Object.keys(files).forEach(function (k) {
      download(k, files[k], k.endsWith(".json") ? "application/json" : "text/csv");
    });
    done();
  }
}

/* ---------------- wiring ---------------- */
$("at-start").addEventListener("click", function () {
  var f = readFilters();
  log("Explore crawl shuru... filters=" + JSON.stringify(f));
  var gal0 = $("at-gallery"); if (gal0) gal0.style.display = "block";
  if ($("at-autoscroll") && $("at-autoscroll").checked && !pageScrollTimer) {
    pageScrollTimer = setInterval(function () {
      if (paused) return;
      if (Date.now() - lastUserInteract < 6000) return;
      try { window.scrollTo(0, document.body.scrollHeight); } catch (e) {}
    }, 2500);
  }
  var crawlPromise;
  if (f.runmode === "byGenre") crawlPromise = crawlByGenre(f);
  else if (f.runmode === "whole") crawlPromise = crawlCards(Object.assign({}, f, { genre: "", genreIds: "", tags: "" }));
  else crawlPromise = crawlCards(f);
  crawlPromise.then(function (res) {
    var order = res.order;
    if (f.limit) order = order.slice(0, f.limit);
    state = { queue: order, cards: res.cards, idx: 0, records: [], filters: f };
    saveState(); stats();
    log("Queue ready: " + order.length + " titles");
    runLoop();
  }).catch(function (e) { log("crawl fail: " + e.message); });
});
$("at-pause").addEventListener("click", function () { paused = true; stats(); log("Paused"); });
$("at-resume").addEventListener("click", function () {
  paused = false;
  if (state && state.idx < state.queue.length) { log("Resumed"); runLoop(); }
  stats();
});
$("at-export").addEventListener("click", exportAll);
$("at-gallery-btn").addEventListener("click", function () { var g = $("at-gallery"); if (g) g.style.display = "block"; });
var panelFull = false, panelPrevCss = "";
$("at-full-btn").addEventListener("click", function () {
  if (!panelFull) {
    panelPrevCss = panel.style.cssText;
    panel.style.cssText = "position:fixed;inset:0;width:auto;height:auto;max-height:none;z-index:1000002;background:#0d0f14;color:#e6e8ee;overflow-y:auto;font:13px/1.45 system-ui;padding:16px;border-radius:0";
    panelFull = true; this.textContent = "⛶ Exit Full UI";
  } else {
    panel.style.cssText = panelPrevCss;
    panelFull = false; this.textContent = "⛶ Full UI";
  }
});
$("at-gal-close").addEventListener("click", function () { var g = $("at-gallery"); if (g) g.style.display = "none"; });
$("at-gal-autoscroll").addEventListener("click", function () {
  galAutoScroll = !galAutoScroll;
  galUserHold = false;
  this.style.background = galAutoScroll ? "#15803d" : "#3a3f4f";
  galBtnTxt();
});
$("at-gal-search").addEventListener("input", function () {
  var q = this.value.toLowerCase();
  Array.prototype.forEach.call(document.querySelectorAll("#at-gal-grid > div"), function (el) {
    el.style.display = (el.getAttribute("data-title") || "").indexOf(q) >= 0 ? "" : "none";
  });
});
function dlOne(key, type) {
  if (!state || !state.records.length) { log("Download ke liye pehle kuch crawl karo."); return; }
  var f = buildFiles();
  download(key, f[key], type);
  log("Download ho gaya: " + key + " (" + state.records.length + " titles)");
}
$("at-dl-json").addEventListener("click", function () { dlOne("titles.json", "application/json"); });
$("at-dl-titles").addEventListener("click", function () { dlOne("titles.csv", "text/csv"); });
$("at-dl-chapters").addEventListener("click", function () { dlOne("chapters.csv", "text/csv"); });
$("at-dl-images").addEventListener("click", function () { dlOne("chapter_images.csv", "text/csv"); });
$("at-clear").addEventListener("click", function () {
  state = null; running = false; paused = false;
  idbDel().then(function () { $("at-log").textContent = ""; $("at-stats").textContent = "Ready (clear ho gaya)"; var tb0 = $("at-live-body"); if (tb0) tb0.innerHTML = ""; var gg = $("at-gal-grid"); if (gg) gg.innerHTML = ""; var gc2 = $("at-gal-count"); if (gc2) gc2.textContent = "Titles: 0"; });
});
idbGet().then(function (saved) {
  if (saved && saved.queue && saved.idx < saved.queue.length) {
    state = saved;
    log("Pichhla state mila: " + saved.records.length + "/" + saved.queue.length +
        " titles done — Resume dabao.");
    stats();
    saved.records.forEach(addLiveRow);
    saved.queue.slice(saved.idx).forEach(function (qid) {
      var qc = saved.cards[qid];
      if (qc) addGalleryCard({ seriesId: qid, title: qc.title, type: qc.type,
        posterUrl: (qc.posterSmall || qc.poster || "").replace("/static/static/", "/static/"), posterMedium: (qc.posterMedium || "").replace("/static/static/", "/static/"), chapters: [], status: [] }, "queued");
    });
  }
}).catch(function () {});
loadFilterOptions();
log("Atsu console ready. Filters set karke Start dabao.");
})();

