#!/usr/bin/env python3
"""
Anihosts Manga — Live Control Room & Integrated Master Catalog Dashboard
Serves:
  - Main Integrated Catalog (UNIFIED_MANGA_CATALOG/catalog_master.db — FTS5, strict real banners,
    zero-mixing verified chapters/images, 13 mapping IDs, live hot-snapshot rebuild button)
  - Separate Live Site Panels: Kuroiru + MangaDot LIVE + AniWorks LIVE
  - Source Tabs: Main Catalog, MangaDot LIVE, AniWorks LIVE, All Master, Kuroiru, ComicK, Kitsu, MangaBaka, K+MD
  - Unified Modal Inspector (poster + strict real banner + fallbacks + volume breakdown + 13 IDs + saved/live images)
"""

import argparse
import asyncio
import csv
from contextlib import contextmanager
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from aiohttp import web, ClientSession, ClientTimeout

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import config  # noqa: E402

CATALOG_DIR = config.OUTPUT_DIR
CATALOG_DB = config.CATALOG_DB
MAIN_DB = CATALOG_DIR / "main_verified.db"
SYNC_STATUS_FILE = config.STATUS_FILE
REBUILD_SCRIPT = config.PIPELINE_DIR / "rebuild_unified_catalog.py"
ENRICH_V2_SCRIPT = config.PIPELINE_DIR / "enrich_catalog_v2.py"
FINAL_LEGACY_DB = config.CATALOG_DB
CATALOG_EXPORTS = {
    "01_titles_metadata.csv",
    "02_mapping_ids.csv",
    "03_media_posters_banners.csv",
    "04_chapters.csv",
    "05_chapter_images.csv",
    "00_CATALOG_REPORT.md",
}

HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Anihosts Manga — Integrated Catalog &amp; Live Control Room</title>
<style>
  :root {
    --bg: #060b14;
    --panel: #0c1524;
    --panel-2: #111d33;
    --border: #1e2f4d;
    --border-bright: #2e4670;
    --text: #eaf1ff;
    --muted: #7f95ba;
    --cyan: #22d3ee;
    --green: #34d399;
    --emerald: #10b981;
    --orange: #fb923c;
    --purple: #c084fc;
    --red: #f43f5e;
    --yellow: #fbbf24;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: var(--bg); color: var(--text);
    font-family: Inter, ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    font-size: 13px;
  }
  header {
    display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
    padding: 12px 18px; background: #0a1220; border-bottom: 1px solid var(--border);
    position: sticky; top: 0; z-index: 30;
  }
  .brand { font-weight: 900; font-size: 16px; letter-spacing: .4px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .brand .k { color: var(--orange); }
  .brand .md { color: var(--cyan); }
  .brand .em { color: var(--green); }
  .sub { color: var(--muted); font-size: 11px; margin-top: 2px; }
  .hdr-actions { display: flex; gap: 7px; flex-wrap: wrap; align-items: center; }
  .btn {
    border: 1px solid var(--border-bright); background: var(--panel-2); color: var(--text);
    padding: 7px 11px; border-radius: 7px; font-weight: 700; font-size: 11.5px;
    cursor: pointer; text-decoration: none; display: inline-flex; align-items: center; gap: 6px;
  }
  .btn:hover { border-color: var(--cyan); color: #fff; }
  .btn:disabled { opacity: .5; cursor: wait; }
  .btn.sync { background: rgba(34,211,238,.12); border-color: rgba(34,211,238,.45); color: var(--cyan); }
  .btn.rebuild { background: rgba(16,185,129,.16); border-color: rgba(52,211,153,.55); color: var(--green); }
  .btn.rebuild:hover { background: rgba(16,185,129,.26); color: #fff; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--green); box-shadow: 0 0 8px var(--green); animation: pulse 1.2s infinite; }
  .dot.idle { background: var(--yellow); box-shadow: none; animation: none; }
  .dot.build { background: var(--cyan); box-shadow: 0 0 8px var(--cyan); animation: pulse .7s infinite; }
  @keyframes pulse { 0%,100%{opacity:1} 50%{opacity:.25} }

  main { max-width: 1580px; margin: 0 auto; padding: 14px 16px 36px; display: flex; flex-direction: column; gap: 12px; }

  /* Integrated Catalog Hero Panel */
  .hero-catalog {
    background: linear-gradient(135deg, #0b1f24 0%, #0c1524 55%, #121c33 100%);
    border: 1px solid rgba(52,211,153,.4); border-left: 4px solid var(--green);
    border-radius: 10px; padding: 12px 16px; display: flex; flex-direction: column; gap: 10px;
  }
  .hero-top { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
  .hero-title { font-size: 14.5px; font-weight: 900; color: #ecfdf5; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .hero-sub { font-size: 11px; color: #94a3b8; margin-top: 2px; }
  .hero-kpis {
    display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 8px;
  }
  @media (max-width: 1280px) { .hero-kpis { grid-template-columns: repeat(4, minmax(0, 1fr)); } }
  @media (max-width: 680px)  { .hero-kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  .hkpi { background: rgba(6,11,20,.65); border: 1px solid rgba(52,211,153,.2); border-radius: 7px; padding: 8px 10px; }
  .hkpi .v { font-size: 17px; font-weight: 800; color: #f8fbff; }
  .hkpi .v.g { color: var(--green); }
  .hkpi .v.c { color: var(--cyan); }
  .hkpi .v.p { color: var(--purple); }
  .hkpi .v.o { color: var(--orange); }
  .hkpi .l { font-size: 10px; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; margin-top: 2px; }
  .hero-exports { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; font-size: 11px; }
  .hero-exports a {
    color: #a7f3d0; background: rgba(16,185,129,.09); border: 1px solid rgba(52,211,153,.25);
    padding: 4px 8px; border-radius: 5px; text-decoration: none; font-weight: 700;
  }
  .hero-exports a:hover { border-color: var(--green); color: #fff; }
  .build-banner {
    background: rgba(6,11,20,.82); border: 1px solid rgba(34,211,238,.4); border-radius: 7px;
    padding: 7px 11px; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 11px; color: var(--cyan); display: none;
  }

  /* Three Separate Site Panels */
  .dual-grid {
    display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px;
  }
  @media (max-width: 1250px) { .dual-grid { grid-template-columns: 1fr 1fr; } }
  @media (max-width: 820px)  { .dual-grid { grid-template-columns: 1fr; } }

  .site-box {
    background: var(--panel); border: 1px solid var(--border); border-radius: 10px; overflow: hidden;
  }
  .site-box.kuroiru { border-top: 3px solid var(--orange); }
  .site-box.mangadot { border-top: 3px solid var(--cyan); }
  .site-box.aniworks { border-top: 3px solid var(--purple); }
  .site-head {
    display: flex; justify-content: space-between; align-items: center; gap: 8px;
    padding: 10px 14px; border-bottom: 1px solid var(--border);
  }
  .site-title { font-weight: 800; font-size: 13.5px; letter-spacing: .3px; }
  .site-title .tag { font-size: 10.5px; font-weight: 600; color: var(--muted); margin-left: 6px; }
  .pill-state {
    font-size: 10.5px; font-weight: 800; padding: 3px 8px; border-radius: 999px;
    display: inline-flex; align-items: center; gap: 6px;
  }
  .pill-state.live { background: rgba(52,211,153,.14); color: var(--green); border: 1px solid rgba(52,211,153,.4); }
  .pill-state.idle { background: rgba(148,163,184,.12); color: var(--muted); border: 1px solid var(--border); }
  .pill-state.build { background: rgba(34,211,238,.14); color: var(--cyan); border: 1px solid rgba(34,211,238,.45); }

  .mini-kpis {
    display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; padding: 12px 14px;
  }
  .mkpi {
    background: #09111f; border: 1px solid var(--border); border-radius: 7px; padding: 9px 11px;
  }
  .mkpi .v { font-size: 19px; font-weight: 800; color: #f8fbff; }
  .mkpi .v.cyan { color: var(--cyan); }
  .mkpi .v.green { color: var(--green); }
  .mkpi .v.orange { color: var(--orange); }
  .mkpi .v.purple { color: var(--purple); }
  .mkpi .v.red { color: var(--red); }
  .mkpi .l { font-size: 10.5px; color: var(--muted); margin-top: 2px; text-transform: uppercase; letter-spacing: .04em; }

  .prog-wrap { padding: 0 14px 12px; }
  .bar-bg { height: 7px; background: #19263e; border-radius: 999px; overflow: hidden; }
  .bar-fill { height: 100%; width: 0%; background: linear-gradient(90deg, #0ea5e9, #22d3ee); transition: width .4s ease; }
  .bar-fill.orange { background: linear-gradient(90deg, #ea580c, #fb923c); }
  .prog-meta { display: flex; justify-content: space-between; gap: 10px; flex-wrap: wrap; color: var(--muted); font-size: 11px; margin-top: 6px; }
  .last-item { color: #d8e5ff; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 100%; }

  /* Tabs & Gallery */
  .panel {
    background: var(--panel); border: 1px solid var(--border); border-radius: 10px; overflow: hidden;
  }
  .tabs-bar {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    padding: 10px 14px; border-bottom: 1px solid var(--border);
  }
  .tabs { display: flex; gap: 6px; flex-wrap: wrap; }
  .tab {
    background: #0a1220; color: var(--muted); border: 1px solid var(--border);
    padding: 7px 12px; border-radius: 7px; font-weight: 700; font-size: 11.5px; cursor: pointer;
    transition: border-color .12s, background .12s, color .12s;
  }
  .tab:hover { border-color: var(--border-bright); color: #fff; }
  .tab.active { background: var(--panel-2); color: #fff; border-color: var(--cyan); box-shadow: 0 0 0 1px rgba(34,211,238,.25); }
  .tab.cat { border-color: rgba(52,211,153,.4); color: #6ee7b7; }
  .tab.cat.active { background: rgba(16,185,129,.18); border-color: var(--green); color: #fff; box-shadow: 0 0 0 1px rgba(52,211,153,.35); }
  .tab.k.active { border-color: var(--orange); color: var(--orange); box-shadow: 0 0 0 1px rgba(251,146,60,.25); }
  .tab.m.active { border-color: var(--cyan); color: var(--cyan); }
  .tab.aw { border-color: rgba(192,132,252,.35); color: var(--purple); }
  .tab.aw.active { border-color: var(--purple); background: rgba(192,132,252,.14); color: #fff; }
  .controls { display: flex; flex-wrap: wrap; gap: 7px; align-items: center; }
  .controls input, .controls select {
    background: #08101c; color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 6px 9px; font-size: 12px; outline: none;
  }
  .controls input:focus, .controls select:focus { border-color: var(--cyan); }

  .cat-ctx {
    display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap;
    padding: 8px 14px; background: #08101d; border-bottom: 1px solid var(--border); font-size: 11.5px; color: var(--muted);
  }
  .cat-ctx strong { color: #eaf1ff; }
  .filter-pills { display: flex; gap: 5px; flex-wrap: wrap; }
  .fpill {
    background: #0e192d; border: 1px solid var(--border); color: var(--muted);
    padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 700; cursor: pointer;
  }
  .fpill:hover { color: #fff; border-color: var(--border-bright); }
  .fpill.active { background: rgba(52,211,153,.16); border-color: var(--green); color: var(--green); }

  .gallery {
    display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 10px; padding: 12px;
    min-height: 220px;
  }
  @media (max-width: 1380px) { .gallery { grid-template-columns: repeat(5, minmax(0, 1fr)); } }
  @media (max-width: 1080px) { .gallery { grid-template-columns: repeat(4, minmax(0, 1fr)); } }
  @media (max-width: 640px)  { .gallery { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  .tile {
    background: var(--panel-2); border: 1px solid var(--border); border-radius: 7px;
    overflow: hidden; cursor: pointer; transition: transform .14s, border-color .14s;
  }
  .tile:hover { transform: translateY(-2px); border-color: var(--cyan); }
  .img-wrap { position: relative; aspect-ratio: 2/3; background: #09111f; }
  .img-wrap img { width: 100%; height: 100%; object-fit: cover; display: block; }
  .b-tag {
    position: absolute; top: 5px; font-size: 9.5px; font-weight: 800; padding: 2px 6px;
    border-radius: 4px; background: rgba(6,11,20,.9); border: 1px solid rgba(255,255,255,.14);
  }
  .b-left { left: 5px; }
  .b-right { right: 5px; color: #cbd5e1; }
  .b-bot { position: absolute; bottom: 5px; left: 5px; right: 5px; display: flex; gap: 4px; flex-wrap: wrap; }
  .b-mini {
    font-size: 9px; font-weight: 800; padding: 1px 5px; border-radius: 3px;
    background: rgba(6,11,20,.92); border: 1px solid rgba(255,255,255,.14);
  }
  .tile .info { padding: 7px 8px; }
  .tile .t { font-weight: 700; font-size: 11.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .tile .m { font-size: 10.5px; color: var(--muted); margin-top: 2px; }
  .gallery-msg { grid-column: 1/-1; text-align: center; color: var(--muted); padding: 40px 16px; font-size: 13px; }
  .gallery-msg.err { color: var(--red); }
  .pager {
    display: flex; justify-content: center; align-items: center; gap: 10px;
    padding: 10px 12px 13px; border-top: 1px solid var(--border);
  }
  .pager button {
    background: var(--panel-2); color: var(--text); border: 1px solid var(--border-bright);
    border-radius: 6px; padding: 6px 12px; cursor: pointer; font-weight: 600; font-size: 12px;
  }
  .pager button:disabled { opacity: .4; cursor: not-allowed; }

  /* Three Separate Live Logs */
  .logs-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
  @media (max-width: 1150px) { .logs-grid { grid-template-columns: 1fr; } }
  .log-box {
    background: #050911; padding: 10px 12px; height: 220px; overflow: auto;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 11px; line-height: 1.5; color: var(--green); white-space: pre-wrap; word-break: break-word;
  }
  .log-dim { color: #7c91b5; }
  .log-err { color: var(--red); }
  .log-cyan { color: var(--cyan); }
  .log-warn { color: var(--yellow); }

  /* Modal */
  .modal-bg {
    position: fixed; inset: 0; background: rgba(2,6,14,.84); backdrop-filter: blur(4px);
    display: none; align-items: center; justify-content: center; padding: 16px; z-index: 60;
  }
  .modal-bg.open { display: flex; }
  .modal {
    width: min(980px, 100%); max-height: 92vh; overflow: auto;
    background: var(--panel); border: 1px solid var(--border-bright); border-radius: 12px; position: relative;
  }
  .modal-banner { width: 100%; height: 210px; object-fit: cover; display: block; background: #09111f; }
  .modal-banner-empty {
    width: 100%; height: 110px; background: linear-gradient(135deg, #09111f, #111d33);
    display: flex; align-items: center; justify-content: center; color: var(--muted); font-size: 12px; font-weight: 700;
  }
  .modal-close {
    position: absolute; top: 10px; right: 10px; width: 34px; height: 34px; border-radius: 50%;
    border: 1px solid rgba(255,255,255,.22); background: rgba(6,11,20,.88); color: #fff; font-size: 20px; cursor: pointer;
  }
  .modal-body { padding: 16px 20px 22px; }
  .detail-top { display: flex; gap: 16px; flex-wrap: wrap; margin-top: -58px; position: relative; }
  .detail-poster { width: 128px; aspect-ratio: 2/3; object-fit: cover; border-radius: 8px; border: 3px solid var(--panel); background: #09111f; }
  .detail-meta { flex: 1 1 300px; padding-top: 62px; }
  .id-row { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
  .id-chip { font-size: 11px; padding: 3px 8px; border-radius: 5px; background: #142036; border: 1px solid var(--border); color: #cbd5e1; }
  .id-chip.ok { border-color: rgba(52,211,153,.4); color: var(--green); }
  .id-chip.warn { border-color: rgba(251,191,36,.45); color: var(--yellow); }
  .links { display: flex; flex-wrap: wrap; gap: 7px; margin-top: 10px; }
  .links a { font-size: 12px; font-weight: 700; text-decoration: none; color: var(--cyan); padding: 5px 10px; border-radius: 6px; border: 1px solid var(--border-bright); background: #0d1a2e; }
  .ch-list { max-height: 290px; overflow: auto; border: 1px solid var(--border); border-radius: 8px; margin-top: 8px; }
  .ch-row { display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 8px 12px; border-bottom: 1px solid var(--border); font-size: 12px; }
  .ch-row a { color: #93c5fd; text-decoration: none; font-weight: 600; }
  .ch-row button { background: #122844; color: var(--cyan); border: 1px solid rgba(34,211,238,.35); border-radius: 5px; padding: 4px 9px; cursor: pointer; font-size: 11px; font-weight: 700; }
  .reader { margin-top: 12px; border: 1px solid var(--border-bright); border-radius: 8px; background: #050911; padding: 12px; }
  .reader-pages { display: flex; flex-direction: column; gap: 8px; align-items: center; max-height: 60vh; overflow: auto; }
  .reader-pages img { max-width: 100%; border-radius: 4px; }
  .url-box {
    margin-top: 12px; background: #070e1b; border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px;
    display: flex; flex-direction: column; gap: 6px; font-size: 11.5px;
  }
  .url-line { display: flex; gap: 8px; align-items: center; min-width: 0; }
  .url-line .k { color: var(--muted); min-width: 78px; font-weight: 700; text-transform: uppercase; font-size: 10px; }
  .url-line a { color: var(--cyan); text-decoration: none; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .url-line a:hover { text-decoration: underline; }
  .thumb-strip { display: flex; gap: 7px; overflow-x: auto; padding: 6px 0 2px; }
  .thumb-strip img { height: 68px; border-radius: 5px; border: 1px solid var(--border-bright); cursor: pointer; flex-shrink: 0; }
  .thumb-strip img.wide { height: 54px; aspect-ratio: 16/6; object-fit: cover; }
  .json-pre {
    background: #050911; border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px;
    max-height: 280px; overflow: auto; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 11px; color: #93c5fd; white-space: pre-wrap; word-break: break-all; margin: 8px 0 0;
  }
  .sec-title { display: flex; justify-content: space-between; align-items: center; margin-top: 14px; font-weight: 800; font-size: 12.5px; color: #dbeafe; }
  .mini-stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 7px; margin-top: 10px; }
  .ms { background: #08101e; border: 1px solid var(--border); border-radius: 7px; padding: 7px 9px; }
  .ms .v { font-size: 16px; font-weight: 800; color: var(--cyan); }
  .ms .l { font-size: 10px; color: var(--muted); text-transform: uppercase; }
  .toast {
    position: fixed; bottom: 18px; right: 18px; background: #10203a; border: 1px solid var(--cyan);
    color: #fff; padding: 10px 14px; border-radius: 8px; font-weight: 700; font-size: 12px;
    display: none; z-index: 80; box-shadow: 0 8px 28px rgba(0,0,0,.5);
  }
</style>
</head>
<body>
<header>
  <div>
    <div class="brand"><span class="em">&#9733; ANIHOSTS</span> <span class="k">MANGA</span> <span class="md">HUB</span> <span style="color:var(--muted);font-size:12px;font-weight:700">INTEGRATED &middot; LIVE</span></div>
    <div class="sub">Verified catalogue &middot; Staging sources &middot; Kuroiru &middot; ComicK &middot; Kitsu &middot; MangaBaka &middot; MangaDot LIVE &middot; AniWorks LIVE &middot; <span id="clock">--:--:--</span></div>
  </div>
  <div class="hdr-actions">
    <button class="btn rebuild" id="rebuildBtn" onclick="triggerCatalogRebuild()">&#x26A1; Rebuild staging library</button>
    <button class="btn sync" id="syncBtn" onclick="syncNow()">&#x21bb; Sync MD &rarr; Master</button>
    <a class="btn" href="/api/export/kuroiru_csv">&darr; Kuroiru CSV</a>
    <a class="btn" href="/api/export/mangadot_csv">&darr; MangaDot CSV</a>
    <a class="btn" href="/api/export/aniworks_csv">&darr; AniWorks CSV</a>
    <a class="btn" href="/api/export/csv">&darr; Combined CSV</a>
  </div>
</header>

<main>
  <!-- MAIN INTEGRATED CATALOG HERO PANEL -->
  <section class="hero-catalog">
    <div class="hero-top">
      <div>
        <div class="hero-title">
          &#9733; MAIN CATALOGUE · Verified comics
          <span class="pill-state idle" id="catState"><span class="dot idle"></span>CHECKING</span>
        </div>
        <div class="hero-sub" id="catMeta">Loading UNIFIED_MANGA_CATALOG/catalog_master.db...</div>
      </div>
      <div class="hero-exports">
        <span style="color:var(--muted);font-weight:700">STAGING EXPORTS</span>
        <a href="/api/export/staging/01_titles_metadata.csv">01 Metadata</a>
        <a href="/api/export/staging/02_mapping_ids.csv">02 IDs (13)</a>
        <a href="/api/export/staging/03_media_posters_banners.csv">03 Media</a>
        <a href="/api/export/staging/04_chapters.csv">04 Chapters</a>
        <a href="/api/export/staging/05_chapter_images.csv">05 Img URLs</a>
        <a href="/api/export/staging/00_CATALOG_REPORT.md">Report</a>
      </div>
    </div>
    <div class="hero-kpis" id="catKpis"></div>
    <div class="hero-sub" id="chapterProgress" hidden></div>
    <div class="build-banner" id="buildBanner"></div>
  </section>

  <!-- SEPARATE LIVE SITE PANELS -->
  <section class="dual-grid">
    <!-- KUROIRU PANEL -->
    <div class="site-box kuroiru">
      <div class="site-head">
        <div class="site-title" style="color:var(--orange)">SITE 1: KUROIRU <span class="tag">AniList + MangaDex + Kitsu</span></div>
        <span class="pill-state idle" id="kState"><span class="dot idle"></span>IDLE (SAVED DB)</span>
      </div>
      <div class="mini-kpis" id="kKpis"></div>
      <div class="prog-wrap">
        <div class="bar-bg"><div class="bar-fill orange" id="kBar" style="width:100%"></div></div>
        <div class="prog-meta">
          <span id="kMeta">Loaded from kuroiru_master.db</span>
          <span id="kUpdated">-</span>
        </div>
      </div>
    </div>

    <!-- MANGADOT PANEL -->
    <div class="site-box mangadot">
      <div class="site-head">
        <div class="site-title" style="color:var(--cyan)">SITE 2: MANGADOT <span class="tag">mangadot.net (live SQLite)</span></div>
        <span class="pill-state idle" id="mState"><span class="dot idle"></span>IDLE</span>
      </div>
      <div class="mini-kpis" id="mKpis"></div>
      <div class="prog-wrap">
        <div class="bar-bg"><div class="bar-fill" id="mBar"></div></div>
        <div class="prog-meta">
          <span id="mMeta">Starting...</span>
          <span id="mPct" style="color:var(--cyan);font-weight:800">0.00%</span>
        </div>
        <div class="prog-meta" style="margin-top:4px">
          <span class="last-item" id="mLatest">Latest: -</span>
          <span id="mUpdated">-</span>
        </div>
      </div>
    </div>

    <!-- ANIWORKS PANEL -->
    <div class="site-box aniworks">
      <div class="site-head">
        <div class="site-title" style="color:var(--purple)">SITE 3: ANIWORKS <span class="tag">v2.0 AUTO-CAT (live SQLite)</span></div>
        <span class="pill-state idle" id="aState"><span class="dot idle"></span>IDLE</span>
      </div>
      <div class="mini-kpis" id="aKpis"></div>
      <div class="prog-wrap">
        <div class="bar-bg"><div class="bar-fill" id="aBar" style="background:linear-gradient(90deg,#9333ea,#c084fc)"></div></div>
        <div class="prog-meta">
          <span id="aMeta">Waiting for aniworks.db...</span>
          <span id="aUpdated">-</span>
        </div>
        <div class="prog-meta" style="margin-top:4px">
          <span class="last-item" id="aLatest">Latest: -</span>
        </div>
      </div>
    </div>
  </section>

  <!-- SECOND ROW: ATSU LIVE + MANGADOT CHAPTERS LIVE + WEBTOONS -->
  <section class="dual-grid">
    <!-- ATSU PANEL -->
    <div class="site-box" style="border-top:3px solid #f59e0b">
      <div class="site-head">
        <div class="site-title" style="color:#fbbf24">SITE 4: ATSU.MOE <span class="tag">9 IDs + 4.75:1 Wide Banners</span></div>
        <span class="pill-state idle" id="atState"><span class="dot idle"></span>IDLE</span>
      </div>
      <div class="mini-kpis" id="atKpis"></div>
      <div class="prog-wrap">
        <div class="bar-bg"><div class="bar-fill" id="atBar" style="background:linear-gradient(90deg,#d97706,#fbbf24)"></div></div>
        <div class="prog-meta">
          <span id="atMeta">Waiting for atsu.db...</span>
          <span id="atUpdated">-</span>
        </div>
        <div class="prog-meta" style="margin-top:4px">
          <span class="last-item" id="atLatest">Latest: -</span>
        </div>
      </div>
    </div>

    <!-- MANGADOT CHAPTERS PANEL -->
    <div class="site-box" style="border-top:3px solid #06b6d4">
      <div class="site-head">
        <div class="site-title" style="color:#22d3ee">SITE 5: MANGADOT CH <span class="tag">Open EN Chapter Lists API</span></div>
        <span class="pill-state idle" id="mcState"><span class="dot idle"></span>IDLE</span>
      </div>
      <div class="mini-kpis" id="mcKpis"></div>
      <div class="prog-wrap">
        <div class="bar-bg"><div class="bar-fill" id="mcBar"></div></div>
        <div class="prog-meta">
          <span id="mcMeta">Waiting for mangadot_chapters.db...</span>
          <span id="mcPct" style="color:var(--cyan);font-weight:800">0.0%</span>
        </div>
      </div>
    </div>

    <!-- WEBTOONS PANEL -->
    <div class="site-box" style="border-top:3px solid #10b981">
      <div class="site-head">
        <div class="site-title" style="color:#34d399">SITE 6: WEBTOONS <span class="tag">webtoons.com/en (Originals)</span></div>
        <span class="pill-state idle" id="wtState"><span class="dot idle"></span>SAVED DB</span>
      </div>
      <div class="mini-kpis" id="wtKpis"></div>
      <div class="prog-wrap">
        <div class="bar-bg"><div class="bar-fill" id="wtBar" style="background:linear-gradient(90deg,#059669,#34d399)"></div></div>
        <div class="prog-meta">
          <span id="wtMeta">Waiting for webtoons.db...</span>
          <span id="wtUpdated">-</span>
        </div>
      </div>
    </div>
  </section>

  <!-- SEPARATE TABS FOR GALLERY -->
  <section class="panel">
    <div class="tabs-bar">
      <div class="tabs">
        <button class="tab cat active" id="tab-catalog" onclick="setTab('catalog')">&#9733; Main Catalogue (<span id="tc-cat">0</span>)</button>
        <button class="tab" id="tab-mangafire" onclick="setTab('mangafire')">MangaFire (<span id="tc-mangafire">0</span>)</button>
        <button class="tab" id="tab-staging" onclick="setTab('staging')">Staging library</button>
        <button class="tab" id="tab-tapas" onclick="setTab('tapas')">Tapas (<span id="tc-tapas">0</span>)</button>
        <button class="tab" id="tab-baetoon" onclick="setTab('baetoon')">BaeToon (<span id="tc-baetoon">0</span>)</button>
        <button class="tab" id="tab-lunarx" onclick="setTab('lunarx')" style="color:#c4b5fd">LunarX (<span id="tc-lx">0</span>)</button>
        <button class="tab" id="tab-yaoi" onclick="setTab('yaoi')" style="color:#ff6b9d">Yaoi (<span id="tc-yaoi">0</span>)</button>
        <button class="tab" id="tab-atsu_live" onclick="setTab('atsu_live')" style="border-color:rgba(251,191,36,.45);color:#fbbf24">&#x1F7E1; Atsu LIVE (<span id="tc-at">0</span>)</button>
        <button class="tab" id="tab-webtoons" onclick="setTab('webtoons')" style="border-color:rgba(52,211,153,.4);color:#34d399">Webtoons (<span id="tc-wt">0</span>)</button>
        <button class="tab m" id="tab-mangadot_live" onclick="setTab('mangadot_live')">&#x1F7E2; MangaDot LIVE (<span id="tc-md">0</span>)</button>
        <button class="tab aw" id="tab-aniworks_live" onclick="setTab('aniworks_live')">AniWorks (<span id="tc-aw">0</span>)</button>
        <button class="tab" id="tab-all" onclick="setTab('all')">All Master (<span id="tc-a">0</span>)</button>
        <button class="tab k" id="tab-kuroiru" onclick="setTab('kuroiru')">Kuroiru (<span id="tc-k">0</span>)</button>
        <button class="tab" id="tab-comick" onclick="setTab('comick')">ComicK (<span id="tc-ck">0</span>)</button>
        <button class="tab" id="tab-kitsu" onclick="setTab('kitsu')">Kitsu (<span id="tc-ki">0</span>)</button>
        <button class="tab" id="tab-mangabaka" onclick="setTab('mangabaka')">MangaBaka (<span id="tc-mb">0</span>)</button>
        <button class="tab" id="tab-both" onclick="setTab('both')">K+MD (<span id="tc-b">0</span>)</button>
      </div>
      <div class="controls">
        <input id="q" type="text" placeholder="Search title, author, genre or ID..." style="width:230px" />
        <select id="sort">
          <option value="chapters_asc">Fewest saved chapters first</option>
          <option value="quality_desc">Quality Score (Best)</option>
          <option value="score_desc">Top Rated</option>
          <option value="chapters_desc">Most Chapters</option>
          <option value="images_desc">Most Image URLs</option>
          <option value="sources_desc">Most Sources</option>
          <option value="updated_desc">Latest Added</option>
          <option value="title_asc">A–Z</option>
        </select>
        <button class="btn" onclick="page=1;loadGallery()">Refresh</button>
      </div>
    </div>
    <div class="cat-ctx" id="catCtx">
      <div id="catCtxText"><strong>&#9733; Main Catalog (Integrated)</strong> — Verified comics only</div>
      <div id="lxPanel" style="display:none;padding:10px;align-items:center;gap:12px;flex-wrap:wrap">
        <button class="fpill" id="lxSync" onclick="syncLunar()">Sync LunarX</button>
        <button class="fpill" id="yaoiSync" onclick="syncYaoi()">Sync Yaoi</button>
        <span id="lxStatus" aria-live="polite"></span>
      </div>
      <div class="filter-pills" id="catFilters" style="display:none">
        <button class="fpill" data-f="publish_ready" onclick="setCatFilter('publish_ready')" style="border-color:rgba(52,211,153,.55);color:#6ee7b7">Legacy candidates</button>
        <button class="fpill" data-f="gold" onclick="setCatFilter('gold')" style="border-color:rgba(251,191,36,.45);color:#fde68a">GOLD (Banner+Imgs)</button>
        <button class="fpill" data-f="silver" onclick="setCatFilter('silver')">SILVER (Ch 1→End)</button>
        <button class="fpill" data-f="partial" onclick="setCatFilter('partial')">Partial / Gaps</button>
        <button class="fpill" data-f="metadata" onclick="setCatFilter('metadata')">No Chapters (Meta)</button>
        <button class="fpill" data-f="real_banner" onclick="setCatFilter('real_banner')">Wide Banner</button>
        <button class="fpill" data-f="has_images" onclick="setCatFilter('has_images')">Has Imgs</button>
        <button class="fpill" data-f="all6" onclick="setCatFilter('all6')">6+ Src</button>
        <button class="fpill active" data-f="all" onclick="setCatFilter('all')">All DB Archive</button>
      </div>
    </div>
    <div class="gallery" id="gallery"></div>
    <div class="pager">
      <button id="prevBtn" onclick="if(page>1){page--;loadGallery()}">&larr; Prev</button>
      <span id="pageInfo" style="color:var(--muted)">Page 1</span>
      <button id="nextBtn" onclick="if(page<totalPages){page++;loadGallery()}">Next &rarr;</button>
    </div>
  </section>

  <!-- SEPARATE LIVE LOGS -->
  <section class="logs-grid">
    <div class="panel">
      <div class="site-head">
        <div class="site-title" style="color:var(--orange)">Kuroiru Logs</div>
        <span style="font-size:11px;color:var(--muted)" id="kLogMeta">task-109.log</span>
      </div>
      <div class="log-box" id="kLogs">Waiting...</div>
    </div>
    <div class="panel">
      <div class="site-head">
        <div class="site-title" style="color:var(--cyan)">MangaDot LIVE Logs</div>
        <span style="font-size:11px;color:var(--muted)" id="mLogMeta">auto-update 2s</span>
      </div>
      <div class="log-box" id="mLogs">Waiting...</div>
    </div>
    <div class="panel">
      <div class="site-head">
        <div class="site-title" style="color:var(--purple)">AniWorks Logs</div>
        <span style="font-size:11px;color:var(--muted)">task-427.log</span>
      </div>
      <div class="log-box" id="aLogs">Waiting...</div>
    </div>
    <div class="panel">
      <div class="site-head">
        <div class="site-title" style="color:#fbbf24">Atsu.moe LIVE Logs</div>
        <span style="font-size:11px;color:var(--muted)">task-932.log</span>
      </div>
      <div class="log-box" id="atLogs">Waiting...</div>
    </div>
    <div class="panel">
      <div class="site-head">
        <div class="site-title" style="color:#22d3ee">MangaDot Chapters LIVE Logs</div>
        <span style="font-size:11px;color:var(--muted)">task-933.log</span>
      </div>
      <div class="log-box" id="mcLogs">Waiting...</div>
    </div>
  </section>
</main>

<div class="modal-bg" id="modalBg" onclick="if(event.target===this)closeModal()">
  <div class="modal">
    <button class="modal-close" onclick="closeModal()">&times;</button>
    <div id="modalContent"></div>
  </div>
</div>
<div class="toast" id="toast"></div>

<script>
async function syncLunar() {
  const button = document.getElementById('lxSync');
  button.disabled = true;
  try {
    const r = await fetch('/api/lunarx/sync',{method:'POST',headers:{'X-Catalog':'lunarx'}});
    if (!r.ok) throw new Error('Sync unavailable or busy');
    loadStats();
  } catch(e) { toast(e.message); button.disabled = false; }
}
async function syncYaoi() {
  const button = document.getElementById('yaoiSync');
  button.disabled = true;
  try {
    const r = await fetch('/api/yaoi/sync',{method:'POST',headers:{'X-Catalog':'yaoi'}});
    if (!r.ok) throw new Error('Yaoi sync unavailable or busy');
    loadStats();
  } catch(e) { toast(e.message); button.disabled = false; }
}

let lastLunarRun = '';
const TAB_LABELS = {
  mangafire: 'MangaFire · local fallback snapshot',
  tapas: 'Tapas · Series and artwork · Partial episode export',
  baetoon: 'BaeToon · local fallback snapshot',
  lunarx: 'LunarX • Linked and new titles',
  yaoi: 'Yaoi.me · safe-rated metadata + posters',
  catalog: 'Main Catalogue · Verified chapters by volume · Partial series included',
  staging: 'Staging library · Includes unverified titles and provider imports',
  atsu_live:     '🟡 Atsu.moe LIVE — Direct feed from live atsu.db (9 exact IDs + HTTP 200 wide banners, auto-refresh 2s)',
  webtoons:      'Webtoons EN Originals — 630 series, 26,354 episodes, 202,542 page URLs (proxy Referer needed for images)',
  mangadot_live: '🟢 MangaDot LIVE — Direct feed from live mangadot.db (auto-refreshes every 2s on Page 1)',
  aniworks_live: 'AniWorks — Complete 85,568 titles (10,486 real 1920px wide banners)',
  all:           'All Master DB — Combined rows in kuroiru_master.db',
  kuroiru:       'Kuroiru — AniList + MangaDex + Kitsu titles',
  comick:        'ComicK — 82k+ titles imported from ComicK JSONL',
  kitsu:         'Kitsu — 63k+ titles imported from Kitsu dump',
  mangabaka:     'MangaBaka — 11.9k+ titles imported from MangaBaka CSV',
  both:          'K+MD Matched — Titles linked across both Kuroiru & MangaDot',
};

let activeTab = 'catalog';
let publishedChapters = null;
let catFilter = 'all';
let page = 1;
let totalPages = 1;
let activeChapters = [];
let activePayload = null;
let prevMdCount = null;
let prevMdTime = Date.now();
let mdRpmSmooth = 0;
let galleryReqId = 0;
let galleryAbort = null;
let galleryBusy = false;
let wasRebuilding = false;

function esc(v) {
  return String(v ?? '').replace(/[&<>"']/g, s => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[s]));
}
function safeUrl(u) {
  if (!u) return '';
  const s = String(u).trim();
  return (s.startsWith('https://') || s.startsWith('http://')) ? s : '';
}
function proxyImg(u) {
  const s = safeUrl(u);
  if (!s) return '';
  if (/(?:cdn\\.)?atsu\\.moe\\/|pstatic\\.net\\/|mangadex\\.network\\/|uploads\\.mangadex\\.org\\//i.test(s)) {
    return '/img?url=' + encodeURIComponent(s);
  }
  return s;
}
function fmtVolCh(vol, ch, title) {
  const v = String(vol ?? '').trim();
  const hasVol = v && v.toLowerCase() !== 'no vol' && v.toLowerCase() !== 'none';
  const base = hasVol ? `Vol ${esc(v)} · Ch ${esc(ch)}` : `Ch ${esc(ch)}`;
  return title ? `${base} — ${esc(title)}` : base;
}
function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.style.display = 'block';
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.style.display = 'none', 3600);
}

function setCatFilter(f) {
  catFilter = f;
  page = 1;
  document.querySelectorAll('#catFilters .fpill').forEach(el => {
    el.classList.toggle('active', el.dataset.f === f);
  });
  loadGallery(false);
}

function setTab(t) {
  if (galleryAbort) {
    try { galleryAbort.abort(); } catch (e) {}
    galleryAbort = null;
  }
  activeTab = t;
  page = 1;
  document.querySelectorAll('.tab').forEach(el => el.classList.remove('active'));
  const btn = document.getElementById('tab-' + t);
  if (btn) btn.classList.add('active');

  // Smart default sort per tab so each category immediately shows distinct relevant titles!
  const sortEl = document.getElementById('sort');
  document.getElementById('lxPanel').style.display = t === 'lunarx' ? 'flex' : 'none';
  if (['catalog','staging','lunarx','mangafire','baetoon','tapas','yaoi'].includes(t)) {
    sortEl.value = 'chapters_asc';
  } else if (t === 'mangadot_live' || t === 'aniworks_live') {
    sortEl.value = 'updated_desc';
  } else if (sortEl.value === 'chapters_asc' || sortEl.value === 'quality_desc' || sortEl.value === 'images_desc' || sortEl.value === 'sources_desc' || sortEl.value === 'updated_desc') {
    sortEl.value = 'score_desc';
  }

  document.getElementById('catFilters').style.display = (t === 'staging') ? 'flex' : 'none';
  document.getElementById('catCtxText').innerHTML = `<strong>${esc(TAB_LABELS[t] || t)}</strong>`;
  loadGallery(false);
}

async function triggerCatalogRebuild() {
  const btn = document.getElementById('rebuildBtn');
  btn.disabled = true;
  btn.textContent = 'Starting Rebuild...';
  try {
    const r = await fetch('/api/catalog/rebuild', { method: 'POST' });
    const d = await r.json();
    if (!r.ok && r.status !== 409) throw new Error(d.error || 'Failed to start rebuild');
    toast(d.status === 'already_running' ? 'Catalog rebuild already running...' : 'Hot-snapshot catalog rebuild started! Crawls stay live.');
    wasRebuilding = true;
    await loadStats();
  } catch (e) {
    toast('Rebuild error: ' + e.message);
  } finally {
    btn.disabled = false;
    btn.innerHTML = '&#x26A1; Rebuild staging library';
  }
}

async function syncNow() {
  const btn = document.getElementById('syncBtn');
  btn.disabled = true;
  btn.textContent = 'Syncing...';
  try {
    const r = await fetch('/api/sync', { method: 'POST' });
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || 'Sync failed');
    toast(`Synced! Master: ${d.total.toLocaleString()} | Matched K+MD: ${d.both_matched.toLocaleString()}`);
    await loadStats();
    if (activeTab !== 'mangadot_live' && activeTab !== 'aniworks_live') loadGallery(false);
  } catch (e) {
    toast('Sync error: ' + e.message);
  } finally {
    btn.disabled = false;
    btn.innerHTML = '&#x21bb; Sync MD &rarr; Master';
  }
}

async function loadStats() {
  let d;
  try {
    const r = await fetch('/api/stats');
    if (!r.ok) return;
    d = await r.json();
  } catch (e) {
    return;
  }
  const k = d.kuroiru;
  const m = d.mangadot;
  const aw = d.aniworks || { count: 0, poster_banner: 0, with_chapters: 0, failures: 0, db_mb: 0, running: false };
  const cat = d.catalog || {};
  const rb = cat.rebuild || {};

  document.getElementById('clock').textContent = new Date().toLocaleTimeString();

  // Main Integrated Catalog Hero
  const catState = document.getElementById('catState');
  const buildBanner = document.getElementById('buildBanner');
  if (rb.running) {
    catState.className = 'pill-state build';
    catState.innerHTML = '<span class="dot build"></span>REBUILDING LIVE...';
    buildBanner.style.display = 'block';
    buildBanner.textContent = `[LIVE REBUILD ${rb.elapsed_s || 0}s] ${rb.last_line || 'Snapshotting live SQLite databases...'}`;
    document.getElementById('rebuildBtn').disabled = true;
    wasRebuilding = true;
  } else {
    catState.className = 'pill-state ' + (cat.exists ? 'live' : 'idle');
    catState.innerHTML = cat.exists ? '<span class="dot"></span>LIBRARY ONLINE' : '<span class="dot idle"></span>NOT BUILT';
    document.getElementById('rebuildBtn').disabled = false;
    if (wasRebuilding && !rb.running) {
      wasRebuilding = false;
      toast(rb.exit_code === 0 ? 'Integrated Catalog rebuild COMPLETE!' : `Rebuild finished (code ${rb.exit_code})`);
      if (activeTab === 'catalog') loadGallery(false);
    }
    if (rb.last_line && rb.exit_code !== null && rb.exit_code !== 0) {
      buildBanner.style.display = 'block';
      buildBanner.textContent = `[LAST REBUILD EXIT ${rb.exit_code}] ${rb.last_line}`;
    } else {
      buildBanner.style.display = 'none';
    }
  }

  const autoSync = cat.auto_sync || {};
  const syncNote = autoSync.active
    ? `AUTO-SYNC: ${autoSync.phase === 'idle' ? 'WATCHING' : autoSync.phase} (cycle #${autoSync.cycle || 0}${autoSync.last_success_at ? ' • last ' + autoSync.last_success_at.slice(11,19) + 'Z' : ''})`
    : '';
  document.getElementById('catMeta').textContent = cat.exists
    ? Number(cat.publish_ready_total || 0).toLocaleString() + ' verified titles · ' + Number(cat.multiple_chapter_titles || 0).toLocaleString() + ' with multiple chapters · Series may be partial'
    : 'catalog_master.db not found — click Rebuild staging library.';

  document.getElementById('catKpis').innerHTML = [
    [Number(cat.publish_ready_total || 0).toLocaleString(), 'Main titles', 'g'],
    [Number(cat.total_verified_chapters || 0).toLocaleString(), 'Verified Chapters', 'c'],
    [Number(cat.total_verified_image_urls || 0).toLocaleString(), 'Verified pages', 'g'],
    [Number(cat.total_unique_manga || 0).toLocaleString(), 'Staging titles', ''],
    [Number(cat.posters_covered || 0).toLocaleString(), 'Staging posters', ''],
    [Number(cat.real_wide_banners || 0).toLocaleString(), 'Staging banners', 'p'],
    [Number(cat.chapters_with_images || 0).toLocaleString(), 'Staging with pages', 'o'],
  ].map(([v,l,c]) => `<div class="hkpi"><div class="v ${c}">${esc(v)}</div><div class="l">${esc(l)}</div></div>`).join('');
  const progress = document.getElementById('chapterProgress');
  const lines = [];
  for (const [key, label] of [['saved','Saved pages'],['missing','Missing pages']]) {
    const job = cat.chapter_jobs?.[key];
    if (!job) continue;
    const checked = Number(job.attempted) + (key === 'saved' ? Number(job.held || 0) : 0);
    lines.push(`${label} · ${job.phase} · ${checked.toLocaleString()} / ${Number(job.total).toLocaleString()} chapters checked · ${Number(job.passed).toLocaleString()} passed`);
  }
  progress.hidden = !lines.length;
  progress.textContent = lines.join('   |   ');
  const nextCount = cat.total_verified_chapters;
  if (nextCount != null && !galleryBusy) {
    if (publishedChapters !== null && nextCount !== publishedChapters && activeTab === 'catalog') loadGallery(true);
    publishedChapters = nextCount;
  }

  // Tab counts
  const sc = k.source_counts || {};
  const at = d.atsu || { count: 0, real_banners: 0, with_ids: 0, failures: 0, db_mb: 0, running: false };
  const mc = d.mangadot_chapters || { done: 0, total_target: 46038, en_chapters: 0, volumes: 0, db_mb: 0, running: false };
  const wt = d.webtoons || { count: 0, chapters: 0, eps_with_images: 0, img_urls: 0, db_mb: 0 };
  document.getElementById('tc-lx').textContent = Number(cat.lunarx_total || 0).toLocaleString();
  for (const src of ['mangafire','baetoon','tapas']) document.getElementById('tc-'+src).textContent = cat[src+'_total'] || 0;
  const lx = cat.lunarx_sync || {};
  document.getElementById('lxSync').disabled = !!lx.running;
  document.getElementById('lxStatus').textContent = [cat.lunarx_new || 0,'new titles ·',cat.lunarx_held || 0,'held for review ·', lx.message || 'Metadata only'].join(' ');
  if (lx.done && lx.done !== lastLunarRun && activeTab === 'lunarx') loadGallery(false);
  lastLunarRun = lx.done;
  document.getElementById('tc-cat').textContent = Number(cat.publish_ready_total || 0).toLocaleString();
  document.getElementById('tc-at').textContent = at.count.toLocaleString();
  document.getElementById('tc-wt').textContent = wt.count.toLocaleString();
  document.getElementById('tc-md').textContent = m.count.toLocaleString();
  document.getElementById('tc-aw').textContent = aw.count.toLocaleString();
  document.getElementById('tc-k').textContent = (sc.kuroiru || 0).toLocaleString();
  document.getElementById('tc-ck').textContent = (sc.comick || 0).toLocaleString();
  document.getElementById('tc-ki').textContent = (sc.kitsu || 0).toLocaleString();
  document.getElementById('tc-mb').textContent = (sc.mangabaka || 0).toLocaleString();
  document.getElementById('tc-b').textContent = k.both_matched.toLocaleString();
  document.getElementById('tc-a').textContent = k.total.toLocaleString();

  // KUROIRU KPIs
  document.getElementById('kKpis').innerHTML = [
    [k.total.toLocaleString(), 'Manga Saved', 'orange'],
    [k.total_chapters.toLocaleString(), 'Chapters', ''],
    [k.total_image_urls.toLocaleString(), 'Img URLs', 'green'],
    [k.real_banners.toLocaleString(), 'Real Banners', 'purple'],
    [k.all_mapped.toLocaleString(), 'AL+MAL+MD', ''],
    [`${k.db_mb.toFixed(1)} MB`, 'SQLite Size', ''],
  ].map(([v,l,c]) => `<div class="mkpi"><div class="v ${c}">${esc(v)}</div><div class="l">${esc(l)}</div></div>`).join('');
  document.getElementById('kMeta').textContent = `Posters: ${k.with_poster.toLocaleString()} • With Ch: ${k.with_chapters.toLocaleString()} • Ch w/ Img: ${k.chapters_with_images.toLocaleString()}`;
  document.getElementById('kUpdated').textContent = `Last DB write: ${k.last_updated || '-'}`;

  // MANGADOT live RPM estimate
  const now = Date.now();
  if (prevMdCount !== null && m.count > prevMdCount) {
    const dtMin = Math.max(0.01, (now - prevMdTime) / 60000);
    const instRpm = (m.count - prevMdCount) / dtMin;
    mdRpmSmooth = mdRpmSmooth ? Math.round(mdRpmSmooth * 0.6 + instRpm * 0.4) : Math.round(instRpm);
    prevMdCount = m.count;
    prevMdTime = now;
  } else if (prevMdCount === null) {
    prevMdCount = m.count;
    prevMdTime = now;
  }

  const mState = document.getElementById('mState');
  mState.className = 'pill-state ' + (m.running ? 'live' : 'idle');
  mState.innerHTML = m.running ? '<span class="dot"></span>LIVE CRAWLING' : '<span class="dot idle"></span>IDLE';

  const disc = Math.max(m.discovered || 51181, m.count);
  const pct = disc ? Math.min(100, (m.count / disc) * 100) : 0;
  document.getElementById('mKpis').innerHTML = [
    [m.count.toLocaleString(), 'Extracted (Live)', 'cyan'],
    [disc.toLocaleString(), 'Discovered', ''],
    [m.failures.toLocaleString(), 'Failed', m.failures ? 'red' : 'green'],
    [mdRpmSmooth || m.rpm || 0, 'Live RPM', 'green'],
    [k.both_matched.toLocaleString(), 'Synced K+MD', 'purple'],
    [`${m.db_mb.toFixed(2)} MB`, 'SQLite Size', ''],
  ].map(([v,l,c]) => `<div class="mkpi"><div class="v ${c}">${esc(v)}</div><div class="l">${esc(l)}</div></div>`).join('');

  document.getElementById('mBar').style.width = `${Math.max(pct, m.count ? 0.5 : 0).toFixed(2)}%`;
  document.getElementById('mPct').textContent = `${pct.toFixed(2)}%`;
  document.getElementById('mMeta').textContent = `Remaining: ${Math.max(0, disc - m.count).toLocaleString()} • Live DB updates every 2s`;
  document.getElementById('mLatest').textContent = m.latest_title ? `Latest: #${m.latest_id} ${m.latest_title}` : 'Latest: -';
  document.getElementById('mUpdated').textContent = `Last save: ${m.last_updated || '-'}`;

  // ANIWORKS live panel
  const aState = document.getElementById('aState');
  aState.className = 'pill-state ' + (aw.running ? 'live' : 'idle');
  aState.innerHTML = aw.running ? '<span class="dot"></span>LIVE CRAWLING' : '<span class="dot idle"></span>IDLE';
  const awPct = Math.min(100, (aw.count / 85568) * 100);
  document.getElementById('aKpis').innerHTML = [
    [aw.count.toLocaleString(), 'Extracted', 'purple'],
    [aw.poster_banner.toLocaleString(), 'Real Banners', 'cyan'],
    [aw.with_chapters.toLocaleString(), 'With Ch', 'green'],
    [aw.failures.toLocaleString(), 'Failed', aw.failures ? 'red' : 'green'],
    [`${aw.db_mb.toFixed(2)} MB`, 'SQLite Size', ''],
    [`${awPct.toFixed(1)}%`, 'Of 85.5k', ''],
  ].map(([v,l,c]) => `<div class="mkpi"><div class="v ${c}">${esc(v)}</div><div class="l">${esc(l)}</div></div>`).join('');
  document.getElementById('aBar').style.width = `${Math.max(awPct, aw.count ? 0.5 : 0).toFixed(2)}%`;
  document.getElementById('aMeta').textContent = aw.count ? `Live DB active • ${aw.count.toLocaleString()} / 85,568` : 'Waiting for aniworks.db...';
  document.getElementById('aLatest').textContent = aw.latest_title ? `Latest: ${aw.latest_title}` : 'Latest: -';
  document.getElementById('aUpdated').textContent = aw.last_updated || '-';

  // ATSU live panel
  const atState = document.getElementById('atState');
  atState.className = 'pill-state ' + (at.running ? 'live' : 'idle');
  atState.innerHTML = at.running ? '<span class="dot"></span>LIVE CRAWLING' : '<span class="dot idle"></span>IDLE';
  document.getElementById('atKpis').innerHTML = [
    [at.count.toLocaleString(), 'Extracted', 'orange'],
    [at.real_banners.toLocaleString(), 'Wide Banners', 'purple'],
    [at.with_ids.toLocaleString(), 'MAL+AL IDs', 'green'],
    [at.failures.toLocaleString(), 'Failed', at.failures ? 'red' : 'green'],
    [`${at.db_mb.toFixed(2)} MB`, 'SQLite Size', ''],
    [at.count ? `${Math.round(at.real_banners/Math.max(1,at.count)*100)}%` : '0%', 'Banner %', 'cyan'],
  ].map(([v,l,c]) => `<div class="mkpi"><div class="v ${c}">${esc(v)}</div><div class="l">${esc(l)}</div></div>`).join('');
  document.getElementById('atBar').style.width = `${Math.min(100, (at.count / 15000) * 100).toFixed(1)}%`;
  document.getElementById('atMeta').textContent = at.count ? `Live DB active • ${at.count.toLocaleString()} titles (9 IDs each)` : 'Waiting for atsu.db...';
  document.getElementById('atLatest').textContent = at.latest_title ? `Latest: ${at.latest_title}` : 'Latest: -';
  document.getElementById('atUpdated').textContent = at.last_updated || '-';

  // MANGADOT CHAPTERS live panel
  const mcState = document.getElementById('mcState');
  mcState.className = 'pill-state ' + (mc.running ? 'live' : 'idle');
  mcState.innerHTML = mc.running ? '<span class="dot"></span>LIVE CRAWLING' : '<span class="dot idle"></span>IDLE';
  const mcPct = Math.min(100, (mc.done / Math.max(1, mc.total_target)) * 100);
  document.getElementById('mcKpis').innerHTML = [
    [mc.done.toLocaleString(), 'Titles Done', 'cyan'],
    [mc.total_target.toLocaleString(), 'Target', ''],
    [mc.en_chapters.toLocaleString(), 'EN Chapters', 'green'],
    [mc.volumes.toLocaleString(), 'Volumes', 'purple'],
    [`${mc.db_mb.toFixed(1)} MB`, 'SQLite Size', ''],
    [`${mcPct.toFixed(1)}%`, 'Progress', 'cyan'],
  ].map(([v,l,c]) => `<div class="mkpi"><div class="v ${c}">${esc(v)}</div><div class="l">${esc(l)}</div></div>`).join('');
  document.getElementById('mcBar').style.width = `${Math.max(mcPct, mc.done ? 0.5 : 0).toFixed(2)}%`;
  document.getElementById('mcPct').textContent = `${mcPct.toFixed(1)}%`;
  document.getElementById('mcMeta').textContent = `Open JSON API • WebP bytes marked cf_gated_bytes=1`;

  // WEBTOONS panel
  document.getElementById('wtKpis').innerHTML = [
    [wt.count.toLocaleString(), 'Series', 'green'],
    [wt.chapters.toLocaleString(), 'Episodes', ''],
    [wt.eps_with_images.toLocaleString(), 'Ep w/ Imgs', 'cyan'],
    [wt.img_urls.toLocaleString(), 'Page URLs', 'green'],
    [`${wt.db_mb.toFixed(1)} MB`, 'SQLite Size', ''],
    ['100%', 'Posters', 'green'],
  ].map(([v,l,c]) => `<div class="mkpi"><div class="v ${c}">${esc(v)}</div><div class="l">${esc(l)}</div></div>`).join('');
  document.getElementById('wtBar').style.width = wt.count ? '100%' : '0%';
  document.getElementById('wtMeta').textContent = `Complete • Episode images need Referer: webtoons.com`;

  // Only auto-refresh live feed tabs when idle (never race with user tab clicks!)
  if (!galleryBusy && (activeTab === 'mangadot_live' || activeTab === 'aniworks_live' || activeTab === 'atsu_live') && page === 1 && !document.getElementById('q').value.trim()) {
    loadGallery(true);
  }
}

async function loadLogs() {
  try {
    const r = await fetch('/api/logs');
    if (!r.ok) return;
    const d = await r.json();
    renderLogBox('kLogs', d.kuroiru_lines);
    renderLogBox('mLogs', d.mangadot_lines);
    renderLogBox('aLogs', d.aniworks_lines);
    renderLogBox('atLogs', d.atsu_lines);
    renderLogBox('mcLogs', d.mdch_lines);
  } catch (e) {}
}
function renderLogBox(elId, lines) {
  const el = document.getElementById(elId);
  if (!lines || !lines.length) {
    el.innerHTML = '<span class="log-dim">No log lines yet.</span>';
    return;
  }
  const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
  el.innerHTML = lines.map(ln => {
    const cls = /fail|error|fatal/i.test(ln) ? 'log-err' : (/warn|retry/i.test(ln) ? 'log-warn' : (/200 OK|saved|discovered/i.test(ln) ? 'log-cyan' : ''));
    return `<div class="${cls}">${esc(ln)}</div>`;
  }).join('');
  if (atBottom) el.scrollTop = el.scrollHeight;
}

async function loadGallery(silent=false) {
  const myReq = ++galleryReqId;
  const tabAtStart = activeTab;
  const q = document.getElementById('q').value.trim();
  const sort = document.getElementById('sort').value;

  if (galleryAbort && !silent) {
    try { galleryAbort.abort(); } catch (e) {}
  }
  const ctrl = new AbortController();
  galleryAbort = ctrl;
  galleryBusy = true;

  const g = document.getElementById('gallery');
  if (!silent) {
    g.innerHTML = `<div class="gallery-msg">Loading <strong>${esc(tabAtStart.toUpperCase())}</strong>...</div>`;
  }

  let url = '';
  if (['catalog','staging','lunarx','mangafire','baetoon','tapas','yaoi'].includes(tabAtStart)) {
    url = (tabAtStart === 'catalog' ? '/api/catalog/list?' : '/api/staging/list?') + new URLSearchParams({ q, sort, filter: tabAtStart === 'staging' ? catFilter : tabAtStart, page: String(page), per_page: '24' });
  } else if (tabAtStart === 'atsu_live') {
    url = '/api/atsu/list?' + new URLSearchParams({ q, page: String(page), per_page: '24' });
  } else if (tabAtStart === 'webtoons') {
    url = '/api/webtoons/list?' + new URLSearchParams({ q, page: String(page), per_page: '24' });
  } else if (tabAtStart === 'mangadot_live') {
    url = '/api/mangadot/list?' + new URLSearchParams({ q, page: String(page), per_page: '24' });
  } else if (tabAtStart === 'aniworks_live') {
    url = '/api/aniworks/list?' + new URLSearchParams({ q, page: String(page), per_page: '24' });
  } else {
    const src = tabAtStart === 'all' ? '' : tabAtStart;
    url = '/api/manga?' + new URLSearchParams({ q, source: src, sort, page: String(page), per_page: '24' });
  }

  try {
    const r = await fetch(url, { signal: ctrl.signal });
    const d = await r.json();
    if (myReq !== galleryReqId || tabAtStart !== activeTab) return; // stale response — drop!
    if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);

    totalPages = Math.max(1, Math.ceil((d.total || 0) / (d.per_page || 24)));
    if (page > totalPages) page = totalPages;

    if (!d.items || !d.items.length) {
      if (tabAtStart === 'catalog' && !q) g.innerHTML = '<div class="gallery-msg">No verified chapters available yet. <button class="btn" onclick="setTab(&quot;staging&quot;)">Browse staging library</button></div>';
      else g.innerHTML = `<div class="gallery-msg">No records found for this filter${q ? ` ("${esc(q)}")` : ''}.</div>`;
    } else {
      g.innerHTML = d.items.map(m => {
        const p = safeUrl(m.poster || m.banner_preview);
        const isCat = ['catalog','staging','lunarx','mangafire','baetoon','tapas','yaoi'].includes(tabAtStart);
        const isLiveAt = tabAtStart === 'atsu_live';
        const isWt = tabAtStart === 'webtoons';
        const isLiveMd = tabAtStart === 'mangadot_live';
        const isLiveAw = tabAtStart === 'aniworks_live';
        const srcs = m.sources || (isLiveMd ? ['mangadot'] : (isLiveAw ? ['aniworks'] : (isLiveAt ? ['atsu'] : (isWt ? ['webtoons'] : ['kuroiru']))));
        const badge = isLiveAt ? (m.has_real_banner ? 'ATSU WB' : 'ATSU') : (isWt ? 'WT' : (isLiveAw ? 'AW' : (srcs.length >= 2 ? `${srcs.length} SRC` : (srcs[0] || 'k').slice(0, 2).toUpperCase())));
        const bCol = isLiveAt ? '#fbbf24' : (isWt ? '#34d399' : (isLiveAw ? '#c084fc' : (srcs.length >= 5 ? '#34d399' : (srcs.length >= 3 ? '#22d3ee' : '#fb923c'))));
        const sc = m.score ? Number(m.score).toFixed(0) : '—';
        const ch = m.saved_chapters ?? m.chapter_count ?? 0;
        const clickAttr = isCat
          ? `data-catid="${esc(m.id)}"`
          : (isLiveAt ? `data-atid="${esc(m.id)}"` : (isWt ? `data-wtid="${esc(m.id)}"` : (isLiveMd ? `data-mdid="${esc(m.id)}"` : (isLiveAw ? `data-awid="${esc(m.id)}"` : `data-id="${esc(m.id)}"`))));
        const tierCol = m.catalog_tier === 'GOLD_READY' ? '#fde68a' : (m.catalog_tier === 'SILVER_COMPLETE' ? '#34d399' : (m.catalog_tier === 'PARTIAL_GAPS' ? '#fb923c' : '#94a3b8'));
        const tierLbl = m.catalog_tier === 'VERIFIED_PARTIAL' ? 'VERIFIED PARTIAL' : m.catalog_tier === 'VERIFIED' ? 'VERIFIED' : m.catalog_tier === 'GOLD_READY' ? 'GOLD' : (m.catalog_tier === 'SILVER_COMPLETE' ? 'SILVER' : (m.catalog_tier === 'PARTIAL_GAPS' ? 'PARTIAL' : (m.catalog_tier ? 'META' : '')));
        const botBadges = isCat ? `<div class="b-bot">
            ${tierLbl ? `<span class="b-mini" style="color:${tierCol}">${tierLbl}</span>` : ''}
            ${m.has_real_wide_banner ? '<span class="b-mini" style="color:#c084fc">WB</span>' : ''}
            ${m.saved_image_urls > 0 ? `<span class="b-mini" style="color:#34d399">${esc(m.saved_image_urls)} IMG</span>` : ''}
            ${m.franchise_role && m.franchise_role !== 'main' ? `<span class="b-mini" style="color:#93c5fd">${esc(m.franchise_role.toUpperCase().slice(0,5))}</span>` : ''}
          </div>` : '';
        return `
          <div class="tile" ${clickAttr}>
            <div class="img-wrap">
              ${p ? `<img loading="lazy" style="${m.poster ? '' : 'object-fit:contain'}" src="${esc(proxyImg(p))}" alt="${esc(m.title)}" />` : ''}
              <span class="b-tag b-left" style="color:${bCol}">${esc(badge)}</span>
              <span class="b-tag b-right">${esc(isLiveMd ? '#'+m.id : (m.type || 'Manga'))}</span>
              ${botBadges}
            </div>
            <div class="info">
              <div class="t" title="${esc(m.title)}">${esc(m.title)}</div>
              <div class="m">Ch: ${esc(ch)} &middot; &#9733; ${esc(sc)} ${m.year ? '&middot; ' + esc(m.year) : ''}</div>
            </div>
          </div>
        `;
      }).join('');
      g.querySelectorAll('.tile').forEach(el => {
        if (el.dataset.catid) el.addEventListener('click', () => openCatalogDetail(el.dataset.catid));
        else if (el.dataset.atid) el.addEventListener('click', () => openAtsuDetail(el.dataset.atid));
        else if (el.dataset.wtid) el.addEventListener('click', () => openCatalogDetail('wt_' + el.dataset.wtid));
        else if (el.dataset.mdid) el.addEventListener('click', () => openMdDetail(el.dataset.mdid));
        else if (el.dataset.awid) el.addEventListener('click', () => openAwDetail(el.dataset.awid));
        else el.addEventListener('click', () => openDetail(el.dataset.id));
      });
    }
    document.getElementById('pageInfo').textContent = `Page ${page} / ${totalPages} (${Number(d.total || 0).toLocaleString()} titles)`;
    document.getElementById('prevBtn').disabled = page <= 1;
    document.getElementById('nextBtn').disabled = page >= totalPages;
  } catch (e) {
    if (e.name === 'AbortError') return;
    if (myReq !== galleryReqId) return;
    g.innerHTML = `<div class="gallery-msg err">Failed to load ${esc(tabAtStart)}: ${esc(e.message)}<br/><button class="btn" style="margin-top:10px" onclick="loadGallery(false)">Retry</button></div>`;
  } finally {
    if (myReq === galleryReqId) galleryBusy = false;
  }
}

function copyActiveJson() {
  if (!activePayload) return;
  navigator.clipboard.writeText(JSON.stringify(activePayload, null, 2))
    .then(() => toast('Formatted JSON copied!'))
    .catch(() => toast('Copy blocked by browser'));
}

function renderUnifiedModal(m) {
  activePayload = m;
  activeChapters = m.chapters || [];
  const poster = safeUrl(m.primary_poster || m.poster);
  const realWide = Boolean(m.has_real_wide_banner);
  const banner = safeUrl(m.primary_banner || '');
  const fallbackPosterBanner = safeUrl(m.poster_as_banner_fallback || '');
  const fbPosters = (m.fallback_posters || []).map(safeUrl).filter(Boolean);
  const fbBanners = (m.fallback_banners || []).map(safeUrl).filter(Boolean);
  const ids = m.mapping_ids || {};
  const urls = m.site_urls || {};
  const cnts = m.counts || {};
  const vb = m.volume_breakdown || {};

  const idChips = Object.entries(ids)
    .filter(([,v]) => v !== null && v !== undefined && String(v) !== '')
    .map(([k,v]) => `<span class="id-chip ok">${esc(k.toUpperCase())}: ${esc(String(v).length > 14 ? String(v).slice(0,12)+'…' : v)}</span>`)
    .join('');

  const linkBtns = Object.entries(urls)
    .filter(([,u]) => safeUrl(u))
    .map(([k,u]) => `<a href="${esc(safeUrl(u))}" target="_blank" rel="noopener noreferrer">${esc(k)} &#8599;</a>`)
    .join('');

  const volEntries = Object.entries(vb);
  const onlyNoVol = volEntries.length === 1 && volEntries[0][0].toLowerCase() === 'no vol';
  const volChips = onlyNoVol
    ? `<span class="id-chip">Single-sequence (no volume split): ${esc(volEntries[0][1])} chapters</span>`
    : volEntries.slice(0, 30)
        .map(([v,c]) => `<span class="id-chip">${v.toLowerCase() === 'no vol' ? 'Unvolumed' : 'Vol ' + esc(v)}: ${esc(c)} ch</span>`).join('');

  const fbPosterHtml = fbPosters.length ? `
    <div style="font-size:11px;color:var(--muted);margin-top:6px">Fallback Posters (${fbPosters.length}) — click to open</div>
    <div class="thumb-strip">${fbPosters.map(u => `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer"><img loading="lazy" src="${esc(proxyImg(u))}" title="${esc(u)}" /></a>`).join('')}</div>` : '';

  const fbBannerHtml = fbBanners.length ? `
    <div style="font-size:11px;color:var(--muted);margin-top:6px">Fallback Wide Banners (${fbBanners.length}) — click to open</div>
    <div class="thumb-strip">${fbBanners.map(u => `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer"><img class="wide" loading="lazy" src="${esc(proxyImg(u))}" title="${esc(u)}" /></a>`).join('')}</div>` : '';

  const bannerStatusBadge = (banner && realWide)
    ? `<span class="id-chip ok">REAL WIDE BANNER (${esc(m.primary_banner_source || 'Verified')})</span>`
    : (fallbackPosterBanner || banner
        ? `<span class="id-chip warn">NO REAL WIDE BANNER — POSTER FALLBACK ONLY</span>`
        : `<span class="id-chip warn">NO BANNER AVAILABLE</span>`);

  const jsonPreview = JSON.stringify({
    manga_id: m.id,
    title: m.title,
    quality_score: m.quality_score ?? null,
    sources: m.sources || [],
    primary_poster: poster,
    fallback_posters: fbPosters,
    has_real_wide_banner: realWide,
    primary_banner: banner,
    primary_banner_source: m.primary_banner_source || m.banner_source || '',
    poster_as_banner_fallback: fallbackPosterBanner,
    fallback_banners: fbBanners,
    counts: cnts,
    volume_breakdown: vb,
    mapping_ids: ids,
    site_urls: urls,
    chapters_sample: activeChapters.slice(0, 3),
    total_chapters_in_response: activeChapters.length,
  }, null, 2);

  document.getElementById('modalContent').innerHTML = `
    ${banner ? `<img class="modal-banner" src="${esc(proxyImg(banner))}" alt="" />` : '<div class="modal-banner-empty">No real wide banner (portrait poster kept separate!)</div>'}
    <div class="modal-body">
      <div class="detail-top">
        ${poster ? `<img class="detail-poster" src="${esc(proxyImg(poster))}" alt="" />` : ''}
        <div class="detail-meta">
          <h2 style="margin:0;font-size:21px">${esc(m.title)}</h2>
          <div style="color:var(--muted);font-size:12px;margin-top:3px">${esc([m.title_romaji, m.title_native, m.type, m.status, m.year].filter(Boolean).join(' • '))}</div>
          ${Object.entries(m.provider_counts || {}).map(([src,num]) => '<div class="id-row">'+esc(src)+' · '+esc(String(num))+' provider listings (reported, may include translations)</div>').join('')}
          ${m.tapas_method ? '<div class="id-row">Tapas match · ' + esc(m.tapas_method) + '</div>' : ''}
          <div class="id-row">${bannerStatusBadge}${m.quality_score != null ? `<span class="id-chip ok">QUALITY: ${esc(m.quality_score)}/100</span>` : ''}${idChips || '<span class="id-chip">No external IDs</span>'}</div>
          <div class="links">${linkBtns}</div>
        </div>
      </div>

      <div class="mini-stats">
        <div class="ms"><div class="v">${esc(cnts.volumes ?? 0)}</div><div class="l">Volumes</div></div>
        <div class="ms"><div class="v">${esc((cnts.total_chapters ?? 0).toLocaleString())}</div><div class="l">Total Ch</div></div>
        <div class="ms"><div class="v" style="color:var(--green)">${esc((cnts.saved_chapters ?? activeChapters.length).toLocaleString())}</div><div class="l">Saved Ch</div></div>
        <div class="ms"><div class="v" style="color:var(--orange)">${esc((cnts.chapters_with_images ?? 0).toLocaleString())}</div><div class="l">Ch w/ Img</div></div>
        <div class="ms"><div class="v" style="color:var(--green)">${esc((cnts.image_url_count ?? 0).toLocaleString())}</div><div class="l">Img URLs</div></div>
        <div class="ms"><div class="v" style="color:var(--purple)">${esc(fbPosters.length + fbBanners.length)}</div><div class="l">Fallbacks</div></div>
      </div>

      <div class="url-box">
        <div class="url-line"><span class="k">Poster</span>${poster ? `<a href="${esc(poster)}" target="_blank" rel="noopener noreferrer">${esc(poster)}</a>` : '<span style="color:var(--muted)">—</span>'}</div>
        <div class="url-line"><span class="k">Wide Banner</span>${banner ? `<a href="${esc(banner)}" target="_blank" rel="noopener noreferrer">[${esc(m.primary_banner_source || '-')}] ${esc(banner)}</a>` : `<span style="color:var(--yellow)">None (no portrait poster misused as banner)</span>`}</div>
        ${fallbackPosterBanner ? `<div class="url-line"><span class="k">Poster Fb</span><a href="${esc(fallbackPosterBanner)}" target="_blank" rel="noopener noreferrer">${esc(fallbackPosterBanner)}</a></div>` : ''}
        ${fbPosterHtml}
        ${fbBannerHtml}
      </div>

      ${m.completeness ? (() => {
        const c = m.completeness;
        const tc = c.catalog_tier === 'GOLD_READY' ? '#fde68a' : (c.catalog_tier === 'SILVER_COMPLETE' ? '#34d399' : (c.catalog_tier === 'PARTIAL_GAPS' ? '#fb923c' : '#94a3b8'));
        return `<div class="url-box" style="border-color:${tc}55">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
            <strong style="color:${tc}">READINESS TIER: ${esc(c.catalog_tier)} ${c.publish_ready ? '✓ PUBLISH READY' : '— HELD BACK'}</strong>
            <span style="color:var(--muted);font-size:11px">Ch ${esc(c.min_ch ?? '—')} → ${esc(c.max_ch ?? '—')} / Expected ${esc(c.canonical_expected || 0)} • Coverage ${esc(c.coverage_pct)}% • Pages ${esc(c.pages_coverage_pct)}%</span>
          </div>
          <div class="bar-bg" style="margin-top:4px"><div class="bar-fill" style="width:${Math.min(100, c.coverage_pct || 0)}%;background:${tc}"></div></div>
          <div style="font-size:11px;color:var(--muted);margin-top:4px">Reason: ${esc(c.tier_reason)} ${c.inflated_reported > (c.canonical_expected || 0) * 1.8 ? `• Raw multi-lang upload count ignored: ${esc(c.inflated_reported)}` : ''}</div>
        </div>`;
      })() : ''}

      ${(m.franchise_members && m.franchise_members.length) ? (() => {
        const off = m.franchise_members.filter(x => x.is_official);
        const dj = m.franchise_members.filter(x => !x.is_official);
        const renderChip = x => `<button class="fpill ${x.manga_id === m.id ? 'active' : ''}" onclick="openCatalogDetail('${esc(x.manga_id)}')" title="${esc(x.title)}">${esc(x.role.toUpperCase())}: ${esc(x.title.slice(0,30))} (${esc(x.saved_chapters || 0)}/${esc(x.canonical_expected || 0)})</button>`;
        return `<div class="sec-title"><span>Franchise &amp; Subparts (${off.length} official${dj.length ? ` • ${dj.length} doujinshi hidden` : ''})</span></div>
        <div class="filter-pills" style="margin-top:6px">${off.slice(0, 24).map(renderChip).join('')}</div>`;
      })() : ''}

      ${m.description ? `<p style="color:#c1cfe8;line-height:1.55;margin-top:12px">${esc(m.description)}</p>` : ''}
      ${volChips ? `<div class="sec-title"><span>Volume Breakdown (${Object.keys(vb).length} groups)</span></div><div class="id-row">${volChips}</div>` : ''}

      <div class="sec-title">
        <span>Verified Zero-Mixing Chapters (${activeChapters.length})</span>
        <input style="background:#08101c;color:var(--text);border:1px solid var(--border);border-radius:6px;padding:5px 9px;font-size:12px" placeholder="Filter chapter / vol..." oninput="renderChapters(this.value)" />
      </div>
      <div class="ch-list" id="chList"></div>
      <div class="reader" id="readerBox" style="display:none"></div>

      <div class="sec-title">
        <span>Structured Response JSON (poster + banner + fallbacks + 13 ids + chapters)</span>
        <button class="btn" onclick="copyActiveJson()">Copy JSON</button>
      </div>
      <pre class="json-pre">${esc(jsonPreview)}</pre>
    </div>`;
  renderChapters('');
  document.getElementById('modalBg').classList.add('open');
}

async function openAtsuDetail(atId) {
  try {
    const r = await fetch('/api/atsu/item/' + encodeURIComponent(atId));
    if (!r.ok) return;
    renderUnifiedModal(await r.json());
  } catch (e) { toast('Error loading Atsu item: ' + e.message); }
}

async function openCatalogDetail(id) {
  try {
    const r = await fetch((activeTab === 'catalog' ? '/api/catalog/item/' : '/api/staging/item/') + encodeURIComponent(id));
    if (!r.ok) { toast('Item not found in catalog_master.db'); return; }
    renderUnifiedModal(await r.json());
  } catch (e) { toast('Error loading item: ' + e.message); }
}

async function openMdDetail(mdId) {
  try {
    const r = await fetch('/api/mangadot/item/' + encodeURIComponent(mdId));
    if (!r.ok) return;
    renderUnifiedModal(await r.json());
  } catch (e) { toast('Error loading MangaDot item: ' + e.message); }
}

async function openAwDetail(awId) {
  try {
    const r = await fetch('/api/aniworks/item/' + encodeURIComponent(awId));
    if (!r.ok) return;
    renderUnifiedModal(await r.json());
  } catch (e) { toast('Error loading AniWorks item: ' + e.message); }
}

function showSavedImages(idx) {
  const ch = activeChapters[idx];
  const urls = (ch && (ch.image_urls || ch.imageUrls) || []).map(safeUrl).filter(Boolean);
  const box = document.getElementById('readerBox');
  if (!urls.length) { box.style.display = 'block'; box.innerHTML = '<div style="color:var(--yellow)">No saved image URLs in DB for this chapter. Try "Read Live".</div>'; return; }
  box.style.display = 'block';
  box.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
      <strong style="color:var(--green)">Saved DB Images — ${fmtVolCh(ch.volume, ch.chapter, ch.title)} (${urls.length} URLs)</strong>
      <button class="btn" onclick="document.getElementById('readerBox').style.display='none'">Close</button>
    </div>
    <div class="url-box" style="max-height:110px;overflow:auto;margin-top:0;margin-bottom:10px">${urls.map((u,i) => `<div class="url-line"><span class="k">P${i+1}</span><a href="${esc(proxyImg(u))}" target="_blank" rel="noopener noreferrer">${esc(u)}</a></div>`).join('')}</div>
    <div class="reader-pages">${urls.map(u => `<img loading="lazy" src="${esc(proxyImg(u))}" alt="page" />`).join('')}</div>`;
}

function renderChapters(filter='') {
  const q = filter.trim().toLowerCase();
  const indexed = activeChapters.map((c, idx) => ({ c, idx }))
    .filter(({c}) => !q || `${c.volume} ${c.chapter} ${c.title}`.toLowerCase().includes(q));
  const el = document.getElementById('chList');
  if (!el) return;
  if (!indexed.length) { el.innerHTML = '<div class="ch-row" style="color:var(--muted)">No chapters saved yet.</div>'; return; }
  el.innerHTML = indexed.slice(0, 350).map(({c, idx}) => {
    const label = fmtVolCh(c.volume, c.chapter, c.title);
    const url = safeUrl(c.chapter_url);
    const savedCnt = (c.image_urls || c.imageUrls || []).length;
    const isWt = (c.source === 'webtoons') || /webtoons\\.com/i.test(url);
    return `<div class="ch-row">
      ${url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${label}</a>` : `<span>${label}</span>`}
      <span style="display:flex;gap:6px;align-items:center;flex-shrink:0">
        <span style="color:var(--muted)">${esc(c.pages||savedCnt||0)}p</span>
        ${savedCnt ? `<button style="color:var(--green);border-color:rgba(52,211,153,.4)" onclick="showSavedImages(${idx})">Saved (${savedCnt})</button>` : ''}
        ${c.md_id ? `<button onclick="loadChapterPages('${esc(c.md_id)}','${esc(label)}')">Read Live</button>` : ''}
        ${(isWt && !savedCnt && url) ? `<button style="color:#34d399;border-color:rgba(52,211,153,.45)" onclick="loadWebtoonPages('${esc(url)}','${esc(label)}')">Load Ep Imgs</button>` : ''}
      </span></div>`;
  }).join('');
}

async function loadWebtoonPages(epUrl, label) {
  const box = document.getElementById('readerBox');
  box.style.display = 'block';
  box.innerHTML = `<div style="color:#34d399">Fetching Webtoons episode image URLs...</div>`;
  try {
    const r = await fetch('/api/webtoons/episode/pages?url=' + encodeURIComponent(epUrl));
    const d = await r.json();
    if (!r.ok || !d.pages || !d.pages.length) { box.innerHTML = `<div style="color:var(--red)">Could not load Webtoons pages (${esc(d.error || r.status)}).</div>`; return; }
    box.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
        <strong style="color:#34d399">Webtoons Live — ${label} (${d.pages.length} image URLs via /img proxy)</strong>
        <button class="btn" onclick="document.getElementById('readerBox').style.display='none'">Close</button>
      </div>
      <div class="url-box" style="max-height:110px;overflow:auto;margin-top:0;margin-bottom:10px">${d.pages.map((u,i) => `<div class="url-line"><span class="k">P${i+1}</span><a href="${esc(proxyImg(u))}" target="_blank" rel="noopener noreferrer">${esc(u)}</a></div>`).join('')}</div>
      <div class="reader-pages">${d.pages.map(u => `<img loading="lazy" src="${esc(proxyImg(u))}" alt="page" />`).join('')}</div>`;
  } catch (e) {
    box.innerHTML = `<div style="color:var(--red)">Error: ${esc(e.message)}</div>`;
  }
}

async function loadChapterPages(cid, label) {
  const box = document.getElementById('readerBox');
  box.style.display = 'block';
  box.innerHTML = `<div style="color:var(--cyan)">Loading fresh MangaDex pages...</div>`;
  try {
    const r = await fetch('/api/chapter/' + encodeURIComponent(cid) + '/pages');
    const d = await r.json();
    if (!r.ok || !d.pages || !d.pages.length) { box.innerHTML = `<div style="color:var(--red)">Could not load live pages (${esc(d.error || r.status)}).</div>`; return; }
    box.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
        <strong style="color:var(--cyan)">Live MangaDex — ${label} (${d.pages.length} URLs)</strong>
        <button class="btn" onclick="document.getElementById('readerBox').style.display='none'">Close</button>
      </div>
      <div class="url-box" style="max-height:110px;overflow:auto;margin-top:0;margin-bottom:10px">${d.pages.map((u,i) => `<div class="url-line"><span class="k">P${i+1}</span><a href="${esc(proxyImg(u))}" target="_blank" rel="noopener noreferrer">${esc(u)}</a></div>`).join('')}</div>
      <div class="reader-pages">${d.pages.map(u => safeUrl(u) ? `<img loading="lazy" src="${esc(proxyImg(u))}" alt="page" />` : '').join('')}</div>`;
  } catch (e) {
    box.innerHTML = `<div style="color:var(--red)">Error: ${esc(e.message)}</div>`;
  }
}

async function openDetail(id) {
  try {
    const r = await fetch('/api/manga/' + encodeURIComponent(id));
    if (!r.ok) return;
    renderUnifiedModal(await r.json());
  } catch (e) { toast('Error loading detail: ' + e.message); }
}

function closeModal() { document.getElementById('modalBg').classList.remove('open'); }
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeModal(); });
document.getElementById('q').addEventListener('keydown', e => { if (e.key === 'Enter') { page = 1; loadGallery(false); } });
document.getElementById('sort').addEventListener('change', () => { page = 1; loadGallery(false); });

document.getElementById('catCtxText').innerHTML = `<strong>${esc(TAB_LABELS.catalog)}</strong>`;
loadStats(); loadLogs(); if (['#staging','#lunarx','#mangafire','#baetoon','#tapas'].includes(location.hash)) setTab(location.hash.slice(1)); else setTab('catalog');
setInterval(() => { loadStats(); loadLogs(); }, 2000);
</script>
</body>
</html>
"""

DISC_RE = re.compile(r"Discovered=(\d+)")


@contextmanager
def connect_ro(db_path: Path):
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def abs_mdot(u):
    if not u:
        return ""
    s = str(u).strip()
    if s.startswith("http"):
        return s
    return f"https://mangadot.net{s if s.startswith('/') else '/' + s}"


def read_tail_lines(path: Path, max_lines=60):
    if not path or not path.exists():
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    out = []
    for raw_line in text.splitlines():
        parts = [p.strip() for p in raw_line.split("\r") if p.strip()]
        if parts:
            ln = parts[-1]
            if not any(ch in ln for ch in ("╭", "╰", "┌", "└", "─", "│")):
                out.append(ln)
    return out[-max_lines:]


def fts_match_expr(raw_q: str) -> str:
    tokens = re.findall(r"[0-9A-Za-z]+", raw_q)
    if not tokens:
        return ""
    return " AND ".join(f'"{t}"*' for t in tokens[:8])


def db_recently_written(db_path: Path, max_age_s: float = 60.0) -> bool:
    if not db_path:
        return False
    now = time.time()
    for candidate in (db_path, db_path.with_name(db_path.name + "-wal")):
        if candidate.exists():
            try:
                if (now - candidate.stat().st_mtime) < max_age_s:
                    return True
            except OSError:
                pass
    return False


def make_app(master_db: Path, mangadot_db: Path, kuroiru_log: Path, mangadot_log: Path,
             aniworks_db: Path = None, aniworks_log: Path = None) -> web.Application:
    app = web.Application()
    k_cache = {"sig": None, "data": None}
    rebuild_state = {
        "running": False,
        "started_at": 0.0,
        "exit_code": None,
        "last_line": "",
        "log_path": master_db.parent / "_catalog_rebuild.log",
    }

    def run_rebuild_bg():
        log_path = rebuild_state["log_path"]
        try:
            scripts = [REBUILD_SCRIPT]
            if ENRICH_V2_SCRIPT.exists():
                scripts.append(ENRICH_V2_SCRIPT)
            rc = 0
            with open(log_path, "w", encoding="utf-8", errors="replace") as lf:
                for sc in scripts:
                    rebuild_state["last_line"] = f"Running {sc.name}..."
                    proc = subprocess.Popen(
                        [sys.executable, "-u", str(sc)],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                    )
                    for line in proc.stdout:
                        s = line.strip()
                        if s:
                            rebuild_state["last_line"] = s[:220]
                        lf.write(line)
                        lf.flush()
                    rc = proc.wait()
                    if rc != 0:
                        break
            rebuild_state["exit_code"] = rc
        except Exception as exc:
            rebuild_state["exit_code"] = -1
            rebuild_state["last_line"] = f"Error: {exc}"
        finally:
            rebuild_state["running"] = False

    def main_current():
        if not MAIN_DB.exists(): return False
        with connect_ro(MAIN_DB) as conn:
            return not conn.execute("SELECT 1 FROM titles LEFT JOIN verified USING(manga_id) WHERE checked_at IS NULL OR checked_at<? LIMIT 1",(time.time()-86400,)).fetchone()

    def get_catalog_stats():
        rb = {
            "running": rebuild_state["running"],
            "elapsed_s": int(time.time() - rebuild_state["started_at"]) if rebuild_state["running"] else 0,
            "exit_code": rebuild_state["exit_code"],
            "last_line": rebuild_state["last_line"],
        }
        auto_sync = {}
        if SYNC_STATUS_FILE.exists():
            try:
                auto_sync = json.loads(SYNC_STATUS_FILE.read_text(encoding="utf-8"))
            except Exception:
                auto_sync = {}
        if not CATALOG_DB.exists():
            return {"exists": False, "db_mb": 0, "rebuild": rb, "auto_sync": auto_sync}
        try:
            with connect_ro(CATALOG_DB) as conn:
                audit = {k: v for k, v in conn.execute("SELECT key, value FROM audit")}
            audit["legacy_candidates"] = audit.get("publish_ready_total",0)
            audit.update(publish_ready_total=0, total_verified_chapters=0,
                         total_verified_image_urls=0, multiple_chapter_titles=0, chapter_jobs={})
            if main_current():
                with connect_ro(MAIN_DB) as main:
                    counts=main.execute("""SELECT count(*), coalesce(sum(saved_chapters),0),
                        coalesce(sum(saved_image_urls),0), coalesce(sum(saved_chapters>1),0)
                        FROM titles JOIN verified USING(manga_id)""").fetchone()
                    (audit["publish_ready_total"],audit["total_verified_chapters"],
                     audit["total_verified_image_urls"],audit["multiple_chapter_titles"])=counts
            for key,filename in (("saved","main_backfill_status.json"),("missing","missing_pages_status.json")):
                try:
                    status=json.loads((CATALOG_DIR/filename).read_text(encoding="utf8"))
                    job={k:status[k] for k in ("phase","attempted","passed","held","total","updated")}
                    if job["phase"] in ("checking","publishing") and time.time()-job["updated"]>360:
                        job["phase"]="no recent update"
                    audit["chapter_jobs"][key]=job
                except (OSError,KeyError,ValueError,TypeError):
                    continue
            audit["exists"] = True
            audit["db_mb"] = os.path.getsize(CATALOG_DB) / (1024 * 1024)
            audit["rebuild"] = rb
            audit["auto_sync"] = auto_sync
            audit["lunarx_sync"] = dict(lunar_state)
            return audit
        except sqlite3.Error as exc:
            return {"exists": True, "error": str(exc), "db_mb": 0, "rebuild": rb, "auto_sync": auto_sync}

    def read_catalog_item(manga_id: str, source_db=CATALOG_DB):
        if not CATALOG_DB.exists():
            return None
        try:
            with connect_ro(source_db) as fc:
                t = fc.execute("SELECT * FROM titles WHERE manga_id = ?", (manga_id,)).fetchone()
                if not t:
                    return None
                mp = fc.execute("SELECT * FROM mappings WHERE manga_id = ?", (manga_id,)).fetchone()
                providers = {}
                if source_db==MAIN_DB:
                    extra=fc.execute("SELECT ids FROM verified_ids WHERE manga_id=?",(manga_id,)).fetchone()
                    if extra: providers.update(json.loads(extra[0]))
                reported_counts = {}
                if fc.execute("SELECT 1 FROM sqlite_master WHERE name='provider_counts'").fetchone():
                    reported_counts = dict(fc.execute("SELECT provider,episode_total FROM provider_counts WHERE manga_id=?", (manga_id,)))
                tapas = None
                if fc.execute("SELECT 1 FROM sqlite_master WHERE name='tapas_links'").fetchone():
                    tapas = fc.execute("SELECT tapas_id,method FROM tapas_links WHERE manga_id=?", (manga_id,)).fetchone()
                    if tapas:
                        providers["tapas"] = tapas[0]
                if fc.execute("SELECT 1 FROM sqlite_master WHERE name='provider_fallbacks'").fetchone():
                    for src,tid,bundles in fc.execute("SELECT provider,title_id,bundles FROM provider_fallbacks WHERE manga_id=?", (manga_id,)):
                        providers[src] = tid
                        for b in json.loads(bundles):
                            providers[src+" fallback ch "+b["number"]] = str(len(b["pages"]))+" pages"
                lunar = None
                if fc.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lunarx_links'").fetchone():
                    lunar = fc.execute("SELECT lunarx_id FROM lunarx_links WHERE manga_id=?", (manga_id,)).fetchone()
                ma = fc.execute("SELECT * FROM media_assets WHERE manga_id = ?", (manga_id,)).fetchone()
                ch_rows = fc.execute(
                    "SELECT chapter_id, source, chapter_url, volume, chapter_number, title, language, pages, scanlation_group, published_at "
                    "FROM chapters WHERE manga_id = ? ORDER BY CAST(volume AS REAL), CAST(chapter_number AS REAL)",
                    (manga_id,),
                ).fetchall()
                img_by_ch = {}
                for source, cid, url in fc.execute(
                    "SELECT source, chapter_id, image_url FROM chapter_images WHERE manga_id = ? ORDER BY source, chapter_id, page_no",
                    (manga_id,),
                ):
                    img_by_ch.setdefault((source,cid), []).append(url)
                completeness = None
                franchise_members = []
                if fc.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chapter_completeness'").fetchone():
                    cc_r = fc.execute("SELECT * FROM chapter_completeness WHERE manga_id = ?", (manga_id,)).fetchone()
                    if cc_r:
                        completeness = dict(cc_r)
                        completeness["publish_ready"] = source_db == MAIN_DB
                if fc.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='franchise_members'").fetchone():
                    fm_id = fc.execute("SELECT franchise_id FROM franchise_members WHERE manga_id = ? LIMIT 1", (manga_id,)).fetchone()
                    if fm_id:
                        franchise_members = [dict(x) for x in fc.execute("""
                            SELECT fm.manga_id, fm.role, fm.is_official, fm.reading_order,
                                   t2.title, t2.type, t2.year,
                                   COALESCE(cc2.saved_chapters, 0) AS saved_chapters,
                                   COALESCE(cc2.canonical_expected, 0) AS canonical_expected,
                                   COALESCE(cc2.catalog_tier, 'METADATA_ONLY') AS catalog_tier
                            FROM franchise_members fm
                            JOIN titles t2 ON t2.manga_id = fm.manga_id
                            LEFT JOIN chapter_completeness cc2 ON cc2.manga_id = fm.manga_id
                            WHERE fm.franchise_id = ?
                            ORDER BY fm.is_official DESC, fm.reading_order ASC, t2.source_count DESC
                        """, (fm_id[0],)).fetchall()]
        except sqlite3.Error:
            return None

        chapters = [{
            "md_id": c["chapter_id"] if (c["source"] or "").lower() == "mangadex" else "",
            "source": c["source"],
            "chapter_url": c["chapter_url"],
            "volume": c["volume"],
            "chapter": c["chapter_number"],
            "title": c["title"],
            "language": c["language"],
            "pages": c["pages"],
            "scanlation_group": c["scanlation_group"],
            "published_at": c["published_at"],
            "image_urls": img_by_ch.get((c["source"],c["chapter_id"]), []),
        } for c in ch_rows]

        vb = {}
        vols = set()
        for c in chapters:
            vk = str(c["volume"] or "No Vol")
            vb[vk] = vb.get(vk, 0) + 1
            if vk != "No Vol":
                vols.add(vk)

        fb_posters = json.loads(ma["fallback_posters_json"] or "[]") if ma else []
        fb_banners = json.loads(ma["fallback_banners_json"] or "[]") if ma else []
        has_real = bool(ma["has_real_wide_banner"]) if ma else False
        mp_d = dict(mp) if mp else {}

        mapping_ids = {
            **providers,
            "lunarx": lunar[0] if lunar else None,
            "mal": mp_d.get("mal_id"),
            "anilist": mp_d.get("anilist_id"),
            "mangadex": mp_d.get("mangadex_id"),
            "kitsu": mp_d.get("kitsu_id"),
            "comick": mp_d.get("comick_id"),
            "mangabaka": mp_d.get("mangabaka_id"),
            "mangadot": mp_d.get("mangadot_id"),
            "aniworks": mp_d.get("aniworks_id"),
            "mangaupdates": mp_d.get("mangaupdates_id"),
            "anime_planet": mp_d.get("anime_planet_id"),
            "shikimori": mp_d.get("shikimori_id"),
            "ann": mp_d.get("ann_id"),
            "anidb": mp_d.get("anidb_id"),
        }
        site_urls = {
            "Tapas": "https://tapas.io/series/" + tapas[0] if tapas else "",
            "Kuroiru": mp_d.get("kuroiru_url") or "",
            "AniList": f"https://anilist.co/manga/{mp_d['anilist_id']}" if mp_d.get("anilist_id") else "",
            "MAL": f"https://myanimelist.net/manga/{mp_d['mal_id']}" if mp_d.get("mal_id") else "",
            "MangaDex": mp_d.get("mangadex_url") or "",
            "MangaDot": mp_d.get("mangadot_url") or "",
            "AniWorks": mp_d.get("aniworks_url") or "",
            "Kitsu": mp_d.get("kitsu_url") or "",
            "ComicK": mp_d.get("comick_url") or "",
            "MangaBaka": mp_d.get("mangabaka_url") or "",
        }
        return {
            "id": t["manga_id"],
            "title": t["title"],
            "title_en": t["title_en"],
            "title_romaji": t["title_romaji"],
            "title_native": t["title_native"],
            "type": t["type"],
            "status": t["status"],
            "year": t["year"],
            "score": t["score"],
            "quality_score": t["quality_score"],
            "genres": t["genres"],
            "tags": t["tags"],
            "author": t["author"],
            "description": t["description"],
            "sources": [s for s in (t["sources"] or "").split("+") if s],
            "primary_poster": (ma["primary_poster"] if ma else t["primary_poster"]) or "",
            "fallback_posters": fb_posters,
            "has_real_wide_banner": has_real,
            "primary_banner": (ma["primary_banner"] if ma else t["primary_banner"]) or "",
            "primary_banner_source": (ma["primary_banner_source"] if ma else t["primary_banner_source"]) or "",
            "poster_as_banner_fallback": (ma["poster_as_banner_fallback"] if ma else t["poster_as_banner_fallback"]) or "",
            "fallback_banners": fb_banners,
            "mapping_ids": mapping_ids,
            "provider_counts": reported_counts,
            "tapas_method": tapas[1] if tapas else None,
            "site_urls": site_urls,
            "volume_breakdown": vb,
            "counts": {
                "volumes": max(int(t["total_volumes"] or 0), len(vols)),
                "total_chapters": max(int(t["total_chapters"] or 0), len(chapters)),
                "saved_chapters": len(chapters),
                "chapters_with_images": int(t["chapters_with_images"] or 0),
                "image_url_count": int(t["saved_image_urls"] or 0),
            },
            "completeness": completeness,
            "franchise_members": franchise_members,
            "chapters": chapters,
        }

    def get_kuroiru_stats():
        if not master_db.exists():
            return {
                "total": 0, "with_chapters": 0, "with_poster": 0, "real_banners": 0,
                "all_mapped": 0, "total_chapters": 0, "chapters_with_images": 0,
                "total_image_urls": 0, "both_matched": 0, "source_counts": {}, "db_mb": 0, "last_updated": "",
            }
        wal = master_db.with_name(master_db.name + "-wal")
        st = master_db.stat()
        ws = (wal.stat().st_mtime_ns, wal.stat().st_size) if wal.exists() else (0, 0)
        sig = (st.st_mtime_ns, st.st_size, ws)
        if k_cache["sig"] == sig and k_cache["data"] is not None:
            return k_cache["data"]

        with connect_ro(master_db) as conn:
            row = conn.execute("""
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN length(chapters_json) > 2 THEN 1 ELSE 0 END) AS with_chapters,
                    SUM(CASE WHEN poster IS NOT NULL AND poster != '' THEN 1 ELSE 0 END) AS with_poster,
                    SUM(CASE WHEN banner_source IN ('AniList', 'Kitsu') THEN 1 ELSE 0 END) AS real_banners,
                    SUM(CASE WHEN mal_id IS NOT NULL AND anilist_id IS NOT NULL AND mangadex_id IS NOT NULL AND mangadex_id != '' THEN 1 ELSE 0 END) AS all_mapped,
                    MAX(updated_at) AS last_updated
                FROM manga
            """).fetchone()

            total_ch = 0
            ch_w_img = 0
            tot_img = 0
            for (cj,) in conn.execute("SELECT chapters_json FROM manga WHERE length(chapters_json) > 2"):
                try:
                    cl = json.loads(cj)
                    total_ch += len(cl)
                    for c in cl:
                        iu = c.get("image_urls") or []
                        if iu:
                            ch_w_img += 1
                            tot_img += len(iu)
                except Exception:
                    pass

            both_matched = 0
            source_counts = {}
            has_sm = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='site_mappings'").fetchone()
            if has_sm:
                for src, cnt in conn.execute("SELECT source, COUNT(DISTINCT manga_id) FROM site_mappings GROUP BY source"):
                    source_counts[src] = cnt
                both_matched = conn.execute(
                    "SELECT COUNT(*) FROM (SELECT manga_id FROM site_mappings WHERE source IN ('kuroiru','mangadot') GROUP BY manga_id HAVING COUNT(DISTINCT source)=2)"
                ).fetchone()[0]

        data = {
            "total": row["total"] or 0,
            "with_chapters": row["with_chapters"] or 0,
            "with_poster": row["with_poster"] or 0,
            "real_banners": row["real_banners"] or 0,
            "all_mapped": row["all_mapped"] or 0,
            "total_chapters": total_ch,
            "chapters_with_images": ch_w_img,
            "total_image_urls": tot_img,
            "both_matched": both_matched,
            "source_counts": source_counts,
            "db_mb": os.path.getsize(master_db) / (1024 * 1024),
            "last_updated": (row["last_updated"] or "")[:19].replace("T", " "),
        }
        k_cache["sig"] = sig
        k_cache["data"] = data
        return data

    def get_mangadot_stats():
        lines = read_tail_lines(mangadot_log, 80)
        discovered = 51181
        for ln in lines:
            m = DISC_RE.search(ln)
            if m:
                discovered = int(m.group(1))
        stopped_markers = (
            "Queue ended:",
            "Stopped by user",
            "No manga IDs discovered",
            "Fatal error:",
        )
        running_from_log = bool(lines) and not any(
            any(mk in ln for mk in stopped_markers) for ln in lines[-6:]
        )
        if running_from_log and mangadot_log and mangadot_log.exists():
            try:
                if (time.time() - mangadot_log.stat().st_mtime) > 120:
                    running_from_log = False
            except OSError:
                pass
        # Also detect active external MangaDot process by recent DB/WAL writes!
        running = running_from_log or db_recently_written(mangadot_db, 60.0)

        if not mangadot_db or not mangadot_db.exists():
            return {
                "count": 0, "failures": 0, "discovered": discovered, "running": running,
                "db_mb": 0, "latest_id": None, "latest_title": "", "last_updated": "", "rpm": 0,
            }
        with connect_ro(mangadot_db) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM manga WHERE status='completed'").fetchone()[0]
            fails = conn.execute("SELECT COUNT(*) FROM failures").fetchone()[0]
            lr = conn.execute("SELECT id, title, updated_at FROM manga ORDER BY updated_at DESC, rowid DESC LIMIT 1").fetchone()
        return {
            "count": cnt,
            "failures": fails,
            "discovered": discovered,
            "running": running,
            "db_mb": os.path.getsize(mangadot_db) / (1024 * 1024),
            "latest_id": lr["id"] if lr else None,
            "latest_title": lr["title"] if lr else "",
            "last_updated": (lr["updated_at"] or "")[:19] if lr else "",
            "rpm": 0,
        }

    def get_aniworks_stats():
        lines = read_tail_lines(aniworks_log, 60)
        running = (
            (bool(lines) and not any("AniWorks complete" in ln or "STOPPED:" in ln for ln in lines[-4:]))
            or db_recently_written(aniworks_db, 60.0)
        )
        if not aniworks_db or not aniworks_db.exists():
            return {
                "count": 0, "poster_banner": 0, "with_poster": 0, "with_chapters": 0,
                "failures": 0, "db_mb": 0, "running": running, "latest_title": "", "last_updated": "",
            }
        with connect_ro(aniworks_db) as conn:
            row = conn.execute("""
                SELECT COUNT(*), SUM(has_poster),
                       SUM(CASE WHEN has_poster=1 AND has_real_banner=1 THEN 1 ELSE 0 END),
                       SUM(CASE WHEN chapter_count > 0 THEN 1 ELSE 0 END)
                FROM manga
            """).fetchone()
            fails = conn.execute("SELECT COUNT(*) FROM failures").fetchone()[0]
            lr = conn.execute("SELECT title, updated_at FROM manga ORDER BY updated_at DESC, rowid DESC LIMIT 1").fetchone()
        return {
            "count": row[0] or 0,
            "with_poster": row[1] or 0,
            "poster_banner": row[2] or 0,
            "with_chapters": row[3] or 0,
            "failures": fails or 0,
            "db_mb": os.path.getsize(aniworks_db) / (1024 * 1024),
            "running": running,
            "latest_title": lr[0] if lr else "",
            "last_updated": (lr[1] or "")[:19].replace("T", " ") if lr else "",
        }

    async def index(_request):
        return web.Response(text=HTML, content_type="text/html")

    stats_lock = asyncio.Lock()
    stats_cache = {}

    async def api_stats(_request):
        async with stats_lock:
            if time.monotonic() >= stats_cache.get("until", 0):
                stats_cache["payload"] = await asyncio.to_thread(collect_stats)
                stats_cache["until"] = time.monotonic()+8
            return web.json_response(stats_cache["payload"])

    def collect_stats():
        return {
            "catalog": get_catalog_stats(),
            "kuroiru": get_kuroiru_stats(),
            "mangadot": get_mangadot_stats(),
            "aniworks": get_aniworks_stats(),
            "atsu": get_atsu_stats(),
            "mangadot_chapters": get_mdch_stats(),
            "webtoons": get_webtoons_stats(),
        }

    def get_atsu_stats():
        atsu_db = master_db.parent / "atsu.db"
        running = db_recently_written(atsu_db, 45.0)
        if not atsu_db.exists():
            return {"count": 0, "real_banners": 0, "with_ids": 0, "failures": 0, "db_mb": 0, "running": running, "latest_title": "", "last_updated": ""}
        try:
            with connect_ro(atsu_db) as conn:
                r = conn.execute("SELECT COUNT(*), SUM(has_real_banner), SUM(CASE WHEN mal_id IS NOT NULL OR anilist_id IS NOT NULL THEN 1 ELSE 0 END) FROM manga").fetchone()
                fails = conn.execute("SELECT COUNT(*) FROM failures").fetchone()[0]
                lr = conn.execute("SELECT title, updated_at FROM manga ORDER BY updated_at DESC, rowid DESC LIMIT 1").fetchone()
            return {
                "count": r[0] or 0, "real_banners": r[1] or 0, "with_ids": r[2] or 0,
                "failures": fails or 0, "db_mb": os.path.getsize(atsu_db) / (1024 * 1024),
                "running": running, "latest_title": lr[0] if lr else "",
                "last_updated": (lr[1] or "")[:19].replace("T", " ") if lr else "",
            }
        except sqlite3.Error:
            return {"count": 0, "real_banners": 0, "with_ids": 0, "failures": 0, "db_mb": 0, "running": running, "latest_title": "", "last_updated": ""}

    def get_mdch_stats():
        mc_db = master_db.parent / "mangadot_chapters.db"
        running = db_recently_written(mc_db, 45.0)
        if not mc_db.exists():
            return {"done": 0, "total_target": 46038, "en_chapters": 0, "volumes": 0, "db_mb": 0, "running": running}
        try:
            with connect_ro(mc_db) as conn:
                r = conn.execute("SELECT COUNT(*), SUM(en_unique_chapters), SUM(volume_count) FROM manga_ch_status").fetchone()
            return {
                "done": r[0] or 0, "total_target": 46038,
                "en_chapters": r[1] or 0, "volumes": r[2] or 0,
                "db_mb": os.path.getsize(mc_db) / (1024 * 1024), "running": running,
            }
        except sqlite3.Error:
            return {"done": 0, "total_target": 46038, "en_chapters": 0, "volumes": 0, "db_mb": 0, "running": running}

    def get_webtoons_stats():
        wt_db = master_db.parent / "webtoons.db"
        if not wt_db.exists():
            return {"count": 0, "chapters": 0, "eps_with_images": 0, "img_urls": 0, "db_mb": 0}
        try:
            with connect_ro(wt_db) as conn:
                r = conn.execute("SELECT COUNT(*), SUM(chapter_count), SUM(episodes_with_images), SUM(total_image_urls) FROM manga").fetchone()
            return {
                "count": r[0] or 0, "chapters": r[1] or 0,
                "eps_with_images": r[2] or 0, "img_urls": r[3] or 0,
                "db_mb": os.path.getsize(wt_db) / (1024 * 1024),
            }
        except sqlite3.Error:
            return {"count": 0, "chapters": 0, "eps_with_images": 0, "img_urls": 0, "db_mb": 0}

    async def api_atsu_list(request):
        atsu_db = master_db.parent / "atsu.db"
        if not atsu_db.exists():
            return web.json_response({"total": 0, "page": 1, "per_page": 24, "items": []})
        q = request.query.get("q", "").strip()
        try:
            page = max(1, int(request.query.get("page", "1")))
        except ValueError:
            page = 1
        per_page = min(100, max(1, int(request.query.get("per_page", "24"))))
        offset = (page - 1) * per_page
        where, params = [], []
        if q:
            where.append("(title LIKE ? OR id = ? OR CAST(mal_id AS TEXT) = ? OR CAST(anilist_id AS TEXT) = ?)")
            params.extend([f"%{q}%", q, q, q])
        wsql = ("WHERE " + " AND ".join(where)) if where else ""
        with connect_ro(atsu_db) as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM manga {wsql}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT id, title, poster, type, year, rating, total_chapters, has_real_banner FROM manga {wsql} ORDER BY updated_at DESC, rowid DESC LIMIT ? OFFSET ?",
                [*params, per_page, offset],
            ).fetchall()
        return web.json_response({
            "total": total, "page": page, "per_page": per_page,
            "items": [{
                "id": r[0], "title": r[1], "poster": r[2], "type": r[3] or "Manga",
                "year": r[4], "score": r[5], "chapter_count": r[6] or 0,
                "has_real_banner": bool(r[7]), "sources": ["atsu"],
            } for r in rows],
        })

    async def api_atsu_item(request):
        aid = request.match_info["id"]
        atsu_db = master_db.parent / "atsu.db"
        if not atsu_db.exists():
            raise web.HTTPNotFound(text="Atsu DB not found")
        with connect_ro(atsu_db) as conn:
            r = conn.execute("SELECT * FROM manga WHERE id = ?", (aid,)).fetchone()
        if not r:
            raise web.HTTPNotFound(text="Not found")
        poster = r["poster"] or ""
        has_real = bool(r["has_real_banner"]) and bool(r["banner"])
        return web.json_response({
            "id": f"atsu_{r['id']}", "title": r["title"], "title_romaji": r["english_title"] or "",
            "title_native": "", "type": r["type"], "status": r["status"], "year": r["year"],
            "description": r["synopsis"] or "", "sources": ["atsu"],
            "primary_poster": poster, "fallback_posters": [],
            "has_real_wide_banner": has_real, "primary_banner": r["banner"] if has_real else "",
            "primary_banner_source": f"Atsu ({r['banner_ratio']}:1)" if has_real else "",
            "poster_as_banner_fallback": poster if (not has_real and poster) else "",
            "fallback_banners": [],
            "mapping_ids": {
                "atsu": r["id"], "mal": r["mal_id"], "anilist": r["anilist_id"],
                "kitsu": r["kitsu_id"], "mangaupdates": r["mangaupdates_id"],
                "anime_planet": r["ap_id"], "mangabaka": r["mangabaka_id"],
                "ann": r["ann_id"], "comick": r["comick_hid"], "novelupdates": r["novelupdates_id"],
            },
            "site_urls": {
                "Atsu": f"https://atsu.moe/manga/{r['id']}",
                "MAL": f"https://myanimelist.net/manga/{r['mal_id']}" if r["mal_id"] else "",
                "AniList": f"https://anilist.co/manga/{r['anilist_id']}" if r["anilist_id"] else "",
            },
            "volume_breakdown": {},
            "counts": {
                "volumes": 0, "total_chapters": int(r["total_chapters"] or 0),
                "saved_chapters": 0, "chapters_with_images": 0, "image_url_count": 0,
            },
            "chapters": [],
        })

    async def api_webtoons_list(request):
        wt_db = master_db.parent / "webtoons.db"
        if not wt_db.exists():
            return web.json_response({"total": 0, "page": 1, "per_page": 24, "items": []})
        q = request.query.get("q", "").strip()
        try:
            page = max(1, int(request.query.get("page", "1")))
        except ValueError:
            page = 1
        per_page = min(100, max(1, int(request.query.get("per_page", "24"))))
        offset = (page - 1) * per_page
        where, params = [], []
        if q:
            where.append("(title LIKE ? OR genre LIKE ? OR id = ?)")
            params.extend([f"%{q}%", f"%{q}%", q])
        wsql = ("WHERE " + " AND ".join(where)) if where else ""
        with connect_ro(wt_db) as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM manga {wsql}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT id, title, poster, genre, rating, chapter_count FROM manga {wsql} ORDER BY total_image_urls DESC, chapter_count DESC LIMIT ? OFFSET ?",
                [*params, per_page, offset],
            ).fetchall()
        return web.json_response({
            "total": total, "page": page, "per_page": per_page,
            "items": [{
                "id": r[0], "title": r[1], "poster": r[2], "type": r[3] or "Webtoon",
                "year": "", "score": float(r[4]) * 10 if r[4] else None,
                "chapter_count": r[5] or 0, "sources": ["webtoons"],
            } for r in rows],
        })

    lunar_state = {"running": False}
    yaoi_state = {"running": False}

    def sync_lunar():
        script = Path(__file__).resolve().parents[1] / "tools" / "lunarx_match.py"
        try:
            with subprocess.Popen([sys.executable, "-B", "-u", str(script), "--fetch", "--apply"],
                                  stdout=subprocess.PIPE, text=True) as process:
                for line in process.stdout:
                    line = line.strip()
                    lunar_state["message"] = ("Page " + line.split()[0] + " · " + line.split()[1] + " safe records") if line[:1].isdigit() else line
                if process.wait():
                    lunar_state["message"] = "Sync failed. Check provider availability."
        except OSError:
            lunar_state["message"] = "Unable to start importer."
        finally:
            lunar_state.update(running=False, done=time.time())

    def sync_yaoi():
        script = Path(__file__).resolve().parents[1] / "tools" / "yaoi_import.py"
        if not script.exists():
            yaoi_state["message"] = "Yaoi importer not found."
            yaoi_state.update(running=False, done=time.time())
            return
        try:
            with subprocess.Popen([sys.executable, "-B", "-u", str(script), "--refresh"],
                                  stdout=subprocess.PIPE, text=True) as process:
                for line in process.stdout:
                    line = line.strip()
                    if line:
                        yaoi_state["message"] = line
                if process.wait():
                    yaoi_state["message"] = "Yaoi sync failed. Check ZIP availability in Downloads."
        except OSError:
            yaoi_state["message"] = "Unable to start Yaoi importer."
        finally:
            yaoi_state.update(running=False, done=time.time())

    async def api_lunar_sync(request):
        if request.remote not in ("127.0.0.1", "::1") or request.headers.get("X-Catalog") != "lunarx":
            raise web.HTTPForbidden()
        if lunar_state["running"] or rebuild_state["running"]:
            raise web.HTTPConflict()
        lunar_state.update(running=True, message="Fetching metadata...")
        asyncio.get_running_loop().run_in_executor(None, sync_lunar)
        return web.json_response({"started": True})

    async def api_yaoi_sync(request):
        if request.remote not in ("127.0.0.1", "::1") or request.headers.get("X-Catalog") != "yaoi":
            raise web.HTTPForbidden()
        if yaoi_state["running"] or rebuild_state["running"]:
            raise web.HTTPConflict()
        yaoi_state.update(running=True, message="Importing Yaoi snapshot...")
        asyncio.get_running_loop().run_in_executor(None, sync_yaoi)
        return web.json_response({"started": True})

    async def api_catalog_stats(_request):
        stats=get_catalog_stats()
        result={k:stats.get(k,0) for k in ("publish_ready_total","total_verified_chapters",
                "total_verified_image_urls","multiple_chapter_titles")}
        result.update(total_unique_manga=result["publish_ready_total"],staging_total=stats.get("total_unique_manga",0),
                      chapter_jobs=stats.get("chapter_jobs",{}))
        return web.json_response(result)

    async def api_catalog_rebuild(_request):
        if rebuild_state["running"] or lunar_state["running"]:
            return web.json_response({"status": "already_running", "last_line": rebuild_state["last_line"]}, status=409)
        if not REBUILD_SCRIPT.exists():
            return web.json_response({"error": f"Missing {REBUILD_SCRIPT}"}, status=500)
        rebuild_state["running"] = True
        rebuild_state["started_at"] = time.time()
        rebuild_state["exit_code"] = None
        rebuild_state["last_line"] = "Starting hot-snapshot catalog rebuild..."
        asyncio.get_running_loop().run_in_executor(None, run_rebuild_bg)
        return web.json_response({"status": "started"})

    async def api_catalog_list(request):
        if not CATALOG_DB.exists():
            return web.json_response({"error": "catalog_master.db not found — click Rebuild staging library."}, status=503)
        q = request.query.get("q", "").strip()
        staging = request.path.startswith("/api/staging/")
        source_db = CATALOG_DB if staging else MAIN_DB
        if not source_db.exists() or (source_db == MAIN_DB and not main_current()):
            return web.json_response({"total":0,"page":1,"per_page":24,"items":[]})
        flt = request.query.get("filter","all").strip().lower() if staging else "verified"
        sort_key = request.query.get("sort", "chapters_asc").strip().lower()
        try:
            page = max(1, int(request.query.get("page", "1")))
        except ValueError:
            page = 1
        per_page = min(100, max(1, int(request.query.get("per_page", "24"))))
        offset = (page - 1) * per_page

        where, params = [], []
        if flt == "tapas":
            where.append("t.manga_id IN (SELECT manga_id FROM tapas_links)")
        elif flt in ("mangafire", "baetoon"):
            where.append("t.manga_id IN (SELECT manga_id FROM provider_fallbacks WHERE provider=?)")
            params.append(flt)
        elif flt == "yaoi":
            where.append("t.manga_id IN (SELECT manga_id FROM provider_fallbacks WHERE provider='yaoi')")
        elif flt == "lunarx":
            where.append("t.manga_id IN (SELECT manga_id FROM lunarx_links)")
        elif flt == "publish_ready":
            where.append("COALESCE(cc.publish_ready, 0) = 1 AND COALESCE(fm.is_official, 1) = 1")
        elif flt == "gold":
            where.append("cc.catalog_tier = 'GOLD_READY'")
        elif flt == "silver":
            where.append("cc.catalog_tier = 'SILVER_COMPLETE'")
        elif flt == "partial":
            where.append("cc.catalog_tier = 'PARTIAL_GAPS'")
        elif flt == "metadata":
            where.append("cc.catalog_tier = 'METADATA_ONLY'")
        elif flt == "real_banner":
            where.append("t.has_real_wide_banner = 1")
        elif flt == "has_images":
            where.append("t.saved_image_urls > 0")
        elif flt == "has_chapters":
            where.append("t.saved_chapters > 0")
        elif flt == "multi3":
            where.append("t.source_count >= 3")
        elif flt == "all6":
            where.append("t.source_count >= 6")

        join_sql = "LEFT JOIN chapter_completeness cc ON cc.manga_id = t.manga_id LEFT JOIN (SELECT manga_id,MIN(role) role,MIN(is_official) is_official FROM franchise_members GROUP BY manga_id) fm ON fm.manga_id=t.manga_id"
        if q:
            expr = fts_match_expr(q)
            if expr and not q.startswith(("mal_", "al_", "mdot_", "aw_", "ck_", "ki_", "mb_")) and not q.isdigit():
                join_sql = "JOIN manga_fts f ON f.manga_id = t.manga_id " + join_sql
                where.append("manga_fts MATCH ?")
                params.append(expr)
            else:
                like = f"%{q}%"
                where.append("(t.title LIKE ? OR t.title_romaji LIKE ? OR t.manga_id = ? OR t.manga_id = ? OR t.manga_id = ?)")
                params.extend([like, like, q, f"mal_{q}", f"al_{q}"])

        wsql = ("WHERE " + " AND ".join(where)) if where else ""
        order_map = {
            "quality_desc": "COALESCE(cc.publish_ready, 0) DESC, t.quality_score DESC, t.source_count DESC, COALESCE(t.score, 0) DESC",
            "score_desc": "COALESCE(t.score, 0) DESC, t.quality_score DESC",
            "chapters_asc": "CASE WHEN t.saved_chapters>0 THEN 0 ELSE 1 END, t.saved_chapters ASC, t.title COLLATE NOCASE, t.manga_id",
            "chapters_desc": "t.saved_chapters DESC, t.quality_score DESC",
            "images_desc": "t.saved_image_urls DESC, t.saved_chapters DESC",
            "sources_desc": "t.source_count DESC, t.quality_score DESC",
            "updated_desc": "t.quality_score DESC, t.source_count DESC",
            "title_asc": "t.title COLLATE NOCASE ASC",
        }
        order_sql = order_map.get(sort_key, order_map["quality_desc"])

        try:
            with connect_ro(source_db) as conn:
                total = conn.execute(f"SELECT COUNT(*) FROM titles t {join_sql} {wsql}", params).fetchone()[0]
                rows = conn.execute(
                    f"""SELECT t.manga_id, t.title, t.type, t.year, t.score, t.quality_score,
                               t.sources, t.source_count, t.primary_poster, t.primary_banner, t.has_real_wide_banner,
                               t.saved_chapters, t.total_chapters, t.saved_image_urls,
                               cc.catalog_tier, cc.publish_ready, fm.role AS franchise_role
                        FROM titles t {join_sql} {wsql}
                        ORDER BY {order_sql} LIMIT ? OFFSET ?""",
                    [*params, per_page, offset],
                ).fetchall()
        except sqlite3.Error as exc:
            return web.json_response({"error": f"Catalog busy/error: {exc}"}, status=503)

        items = [{
            "id": r["manga_id"],
            "title": r["title"],
            "type": r["type"] or "Manga",
            "year": r["year"],
            "score": r["score"],
            "quality_score": r["quality_score"],
            "sources": [s for s in (r["sources"] or "").split("+") if s],
            "source_count": r["source_count"],
            "poster": r["primary_poster"], "banner_preview": r["primary_banner"],
            "has_real_wide_banner": bool(r["has_real_wide_banner"]),
            "saved_chapters": r["saved_chapters"] or 0,
            "total_chapters": r["total_chapters"] or 0,
            "saved_image_urls": r["saved_image_urls"] or 0,
            "catalog_tier": r["catalog_tier"],
            "publish_ready": not staging,
            "franchise_role": r["franchise_role"],
        } for r in rows]
        return web.json_response({"total": total, "page": page, "per_page": per_page, "items": items})

    async def api_catalog_item(request):
        rid = request.match_info["id"]
        source_db = CATALOG_DB if request.path.startswith("/api/staging/") else MAIN_DB
        if not source_db.exists() or (source_db == MAIN_DB and not main_current()): raise web.HTTPNotFound()
        item = read_catalog_item(rid,source_db)
        if not item:
            raise web.HTTPNotFound(text="Not found in catalog_master.db")
        return web.json_response(item)

    async def api_export_catalog_file(request):
        name = request.match_info["name"]
        if name not in CATALOG_EXPORTS:
            raise web.HTTPNotFound(text="Unknown export")
        path = CATALOG_DIR / name
        if not path.exists():
            raise web.HTTPNotFound(text="Export not generated yet")
        return web.FileResponse(
            path,
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    async def api_logs(_request):
        tasks_dir = master_db.parent.parent / ".system_generated" / "tasks"
        return web.json_response({
            "kuroiru_lines": read_tail_lines(kuroiru_log, 80),
            "mangadot_lines": read_tail_lines(mangadot_log, 80),
            "aniworks_lines": read_tail_lines(aniworks_log, 80),
            "atsu_lines": read_tail_lines(tasks_dir / "task-932.log", 80),
            "mdch_lines": read_tail_lines(tasks_dir / "task-933.log", 80),
        })

    async def api_aniworks_list(request):
        if not aniworks_db or not aniworks_db.exists():
            return web.json_response({"total": 0, "page": 1, "per_page": 24, "items": []})
        q = request.query.get("q", "").strip()
        try:
            page = max(1, int(request.query.get("page", "1")))
        except ValueError:
            page = 1
        per_page = min(100, max(1, int(request.query.get("per_page", "24"))))
        offset = (page - 1) * per_page
        where, params = [], []
        if q:
            where.append("(title LIKE ? OR id LIKE ?)")
            params.extend([f"%{q}%", f"%{q}%"])
        wsql = ("WHERE " + " AND ".join(where)) if where else ""
        with connect_ro(aniworks_db) as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM manga {wsql}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT id, title, poster, type, year, chapter_count FROM manga {wsql} "
                f"ORDER BY updated_at DESC, rowid DESC LIMIT ? OFFSET ?",
                [*params, per_page, offset],
            ).fetchall()
        return web.json_response({
            "total": total, "page": page, "per_page": per_page,
            "items": [{
                "id": r[0], "title": r[1], "poster": r[2], "type": r[3] or "Manga",
                "year": r[4], "chapter_count": r[5] or 0, "score": None, "sources": ["aniworks"],
            } for r in rows],
        })

    async def api_aniworks_item(request):
        rid = request.match_info["id"]
        if not aniworks_db or not aniworks_db.exists():
            raise web.HTTPNotFound(text="AniWorks DB not configured")
        with connect_ro(aniworks_db) as conn:
            r = conn.execute("SELECT * FROM manga WHERE id = ?", (rid,)).fetchone()
        if not r:
            raise web.HTTPNotFound(text="Not found")
        # Try linking to catalog_master.db first for full 6-source media + chapters + 13 IDs
        if CATALOG_DB.exists():
            try:
                with connect_ro(CATALOG_DB) as cc:
                    mrow = cc.execute("SELECT manga_id FROM mappings WHERE aniworks_id = ? LIMIT 1", (rid,)).fetchone()
                if mrow:
                    cat_item = read_catalog_item(mrow[0])
                    if cat_item:
                        return web.json_response(cat_item)
            except sqlite3.Error:
                pass
        chaps = []
        try:
            for c in json.loads(r["chapters_json"] or "[]"):
                chaps.append({
                    "md_id": "", "chapter_url": c.get("url") or "",
                    "volume": "No Vol", "chapter": c.get("title") or "",
                    "title": c.get("title") or "", "pages": 0, "image_urls": [],
                })
        except Exception:
            pass
        poster = r["poster"] or ""
        has_real = bool(r["has_real_banner"]) and "/manga_banner/" in (r["banner"] or "")
        banner = r["banner"] if has_real else ""
        return web.json_response({
            "id": f"aw_{r['id']}", "title": r["title"], "title_romaji": "", "title_native": "",
            "type": r["type"], "status": r["status"], "year": r["year"],
            "description": r["description"], "sources": ["aniworks"],
            "primary_poster": poster, "fallback_posters": [],
            "has_real_wide_banner": has_real,
            "primary_banner": banner,
            "primary_banner_source": "AniWorks" if has_real else "",
            "poster_as_banner_fallback": poster if (not has_real and poster) else "",
            "fallback_banners": [],
            "mapping_ids": {"aniworks": r["id"]},
            "site_urls": {"AniWorks": r["url"] or ""},
            "volume_breakdown": {},
            "counts": {
                "volumes": 0, "total_chapters": int(r["chapter_count"] or 0),
                "saved_chapters": len(chaps), "chapters_with_images": 0, "image_url_count": 0,
            },
            "chapters": chaps,
        })

    async def api_export_aniworks_csv(_request):
        buf = io.StringIO()
        w = csv.writer(buf, quoting=csv.QUOTE_ALL)
        w.writerow([
            "ID", "Title", "URL", "Has_Poster", "Has_Real_Banner", "Chapter_Count",
            "Type", "Status", "Year", "Genres", "Poster_URL", "Banner_URL", "Description",
        ])
        cnt = 0
        if aniworks_db and aniworks_db.exists():
            with connect_ro(aniworks_db) as conn:
                for r in conn.execute(
                    "SELECT id, title, url, has_poster, has_real_banner, chapter_count, type, status, "
                    "year, genres_json, poster, banner, description FROM manga ORDER BY updated_at DESC"
                ):
                    cnt += 1
                    w.writerow([
                        r[0], r[1], r[2], "YES" if r[3] else "NO", "YES" if r[4] else "NO",
                        r[5], r[6], r[7], r[8], r[9], r[10], r[11], r[12],
                    ])
        return web.Response(
            body=("\ufeff" + buf.getvalue()).encode("utf-8"),
            content_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="aniworks_live_{cnt}.csv"'},
        )

    async def api_mangadot_list(request):
        if not mangadot_db or not mangadot_db.exists():
            return web.json_response({"total": 0, "page": 1, "per_page": 24, "items": []})
        q = request.query.get("q", "").strip()
        try:
            page = max(1, int(request.query.get("page", "1")))
        except ValueError:
            page = 1
        per_page = min(100, max(1, int(request.query.get("per_page", "24"))))
        offset = (page - 1) * per_page

        where, params = ["status='completed'"], []
        if q:
            where.append("(title LIKE ? OR CAST(id AS TEXT) = ?)")
            params.extend([f"%{q}%", q])
        wsql = "WHERE " + " AND ".join(where)

        with connect_ro(mangadot_db) as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM manga {wsql}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT id, title, metadata, updated_at FROM manga {wsql} ORDER BY updated_at DESC, rowid DESC LIMIT ? OFFSET ?",
                [*params, per_page, offset],
            ).fetchall()

        items = []
        for r in rows:
            try:
                meta = json.loads(r["metadata"] or "{}")
            except Exception:
                meta = {}
            items.append({
                "id": r["id"],
                "title": r["title"] or meta.get("title") or f"#{r['id']}",
                "poster": abs_mdot(meta.get("photo") or ""),
                "score": meta.get("rating"),
                "year": meta.get("year") or "",
                "chapter_count": meta.get("chapter_count") or 0,
                "sources": ["mangadot"],
            })
        return web.json_response({"total": total, "page": page, "per_page": per_page, "items": items})

    def build_unified_response(rid: str, extra_mdot=None):
        # Prefer the latest 6-source atomic UNIFIED_MANGA_CATALOG whenever present!
        cat_item = read_catalog_item(rid)
        if cat_item:
            if extra_mdot:
                p_m = abs_mdot(extra_mdot.get("photo") or "")
                if p_m and p_m != cat_item["primary_poster"] and p_m not in cat_item["fallback_posters"]:
                    cat_item["fallback_posters"].append(p_m)
            return cat_item

        with connect_ro(master_db) as conn:
            r = conn.execute("SELECT * FROM manga WHERE id = ?", (rid,)).fetchone()
            sm_rows = conn.execute(
                "SELECT source, external_id, external_url, extra_json FROM site_mappings WHERE manga_id = ?", (rid,)
            ).fetchall()
        if not r:
            return None
        rec = dict(r)
        for fn, default in [("genres", "[]"), ("tags", "[]"), ("synonyms", "[]"), ("volume_breakdown", "{}")]:
            try:
                rec[fn] = json.loads(rec.get(fn) or default)
            except Exception:
                rec[fn] = json.loads(default)
        try:
            chapters = json.loads(rec.pop("chapters_json", None) or "[]")
        except Exception:
            chapters = []

        sm = {}
        for sr in sm_rows:
            try:
                ex = json.loads(sr["extra_json"] or "{}")
            except Exception:
                ex = {}
            sm[sr["source"]] = {"id": sr["external_id"], "url": sr["external_url"], "extra": ex}

        primary_poster = rec.get("poster") or ""
        banner_src = rec.get("banner_source") or ""
        has_real = banner_src in ("AniList", "Kitsu", "MangaDot", "AniWorks") and bool(rec.get("banner"))
        primary_banner = rec.get("banner") if has_real else ""
        fb_posters, fb_banners = [], []
        if extra_mdot:
            p_m = abs_mdot(extra_mdot.get("photo") or "")
            if p_m and p_m != primary_poster:
                fb_posters.append(p_m)

        rec.update({
            "sources": sorted(sm.keys()) or ["kuroiru"],
            "primary_poster": primary_poster,
            "fallback_posters": fb_posters,
            "has_real_wide_banner": has_real,
            "primary_banner": primary_banner,
            "primary_banner_source": banner_src if has_real else "",
            "poster_as_banner_fallback": primary_poster if (not has_real and primary_poster) else "",
            "fallback_banners": fb_banners,
            "mapping_ids": {
                "mal": rec.get("mal_id"), "anilist": rec.get("anilist_id"),
                "mangadex": rec.get("mangadex_id"),
            },
            "site_urls": {
                "Kuroiru": rec.get("kuroiru_url") or "",
                "MangaDex": rec.get("mangadex_url") or "",
            },
            "counts": {
                "volumes": int(rec.get("total_volumes") or 0),
                "total_chapters": max(int(rec.get("total_chapters") or 0), len(chapters)),
                "saved_chapters": len(chapters),
                "chapters_with_images": sum(1 for c in chapters if c.get("image_urls")),
                "image_url_count": sum(len(c.get("image_urls") or []) for c in chapters),
            },
            "chapters": chapters,
        })
        return rec

    async def api_mangadot_item(request):
        mid = request.match_info["id"]
        with connect_ro(mangadot_db) as conn:
            r = conn.execute("SELECT id, title, metadata FROM manga WHERE id = ?", (int(mid),)).fetchone()
        if not r:
            raise web.HTTPNotFound(text="Not found")
        meta = json.loads(r["metadata"] or "{}")
        # Link directly to catalog_master.db first!
        if CATALOG_DB.exists():
            try:
                with connect_ro(CATALOG_DB) as cc:
                    mrow = cc.execute("SELECT manga_id FROM mappings WHERE mangadot_id = ? LIMIT 1", (str(mid),)).fetchone()
                    if not mrow and meta.get("anilist_id"):
                        mrow = cc.execute("SELECT manga_id FROM mappings WHERE anilist_id = ? LIMIT 1", (int(meta["anilist_id"]),)).fetchone()
                    if not mrow and meta.get("mal_id"):
                        mrow = cc.execute("SELECT manga_id FROM mappings WHERE mal_id = ? LIMIT 1", (int(meta["mal_id"]),)).fetchone()
                if mrow:
                    cat_item = read_catalog_item(mrow[0])
                    if cat_item:
                        return web.json_response(cat_item)
            except sqlite3.Error:
                pass

        poster = abs_mdot(meta.get("photo") or "")
        banner = abs_mdot(meta.get("banner_image") or "")
        has_real = bool(banner)
        return web.json_response({
            "id": f"mdot_{mid}",
            "title": meta.get("title") or r["title"],
            "title_romaji": meta.get("title_romanized") or "",
            "title_native": meta.get("title_native") or "",
            "type": meta.get("country_of_origin") or "",
            "status": meta.get("status") or "",
            "year": meta.get("year") or "",
            "description": meta.get("description") or "",
            "sources": ["mangadot"],
            "primary_poster": poster,
            "fallback_posters": [],
            "has_real_wide_banner": has_real,
            "primary_banner": banner,
            "primary_banner_source": "MangaDot" if has_real else "",
            "poster_as_banner_fallback": poster if (not has_real and poster) else "",
            "fallback_banners": [],
            "mapping_ids": {
                "mangadot": mid, "anilist": meta.get("anilist_id"), "mal": meta.get("mal_id"),
                "mangadex": meta.get("mangadex_id"), "kitsu": meta.get("kitsu_id"),
                "mangaupdates": meta.get("mangaupdates_id"), "anime_planet": meta.get("anime_planet_id"),
                "shikimori": meta.get("shikimori_id"), "ann": meta.get("ann_id"),
                "mangabaka": meta.get("mangabaka_id"),
            },
            "site_urls": {
                "MangaDot": f"https://mangadot.net/manga/{mid}",
                "AniList": f"https://anilist.co/manga/{meta['anilist_id']}" if meta.get("anilist_id") else "",
                "MAL": f"https://myanimelist.net/manga/{meta['mal_id']}" if meta.get("mal_id") else "",
            },
            "volume_breakdown": {},
            "counts": {
                "volumes": 0, "total_chapters": int(meta.get("chapter_count") or 0),
                "saved_chapters": 0, "chapters_with_images": 0, "image_url_count": 0,
            },
            "chapters": [],
        })

    async def api_manga(request):
        q = request.query.get("q", "").strip()
        source = request.query.get("source", "").strip().lower()
        sort_key = request.query.get("sort", "score_desc")
        try:
            page = max(1, int(request.query.get("page", "1")))
        except ValueError:
            page = 1
        per_page = min(100, max(1, int(request.query.get("per_page", "24"))))

        where, params = [], []
        if q:
            like = f"%{q}%"
            where.append("(title LIKE ? OR title_romaji LIKE ? OR title_en LIKE ? OR author LIKE ? OR CAST(mal_id AS TEXT) = ? OR CAST(anilist_id AS TEXT) = ? OR id = ?)")
            params.extend([like, like, like, like, q, q, f"mdot_{q}"])
        if source == "both":
            where.append("id IN (SELECT manga_id FROM site_mappings WHERE source IN ('kuroiru','mangadot') GROUP BY manga_id HAVING COUNT(DISTINCT source)=2)")
        elif source in ("kuroiru", "mangadot", "comick", "kitsu", "mangabaka", "aniworks"):
            where.append("id IN (SELECT manga_id FROM site_mappings WHERE source=?)")
            params.append(source)

        wsql = ("WHERE " + " AND ".join(where)) if where else ""
        order_map = {
            "updated_desc": "updated_at DESC",
            "score_desc": "COALESCE(score, 0) DESC, title ASC",
            "quality_desc": "COALESCE(score, 0) DESC, title ASC",
            "chapters_desc": "COALESCE(total_chapters, 0) DESC, COALESCE(score, 0) DESC",
            "images_desc": "COALESCE(total_chapters, 0) DESC, COALESCE(score, 0) DESC",
            "sources_desc": "COALESCE(score, 0) DESC, title ASC",
            "title_asc": "title COLLATE NOCASE ASC",
        }
        order_sql = order_map.get(sort_key, order_map["score_desc"])
        offset = (page - 1) * per_page

        with connect_ro(master_db) as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM manga {wsql}", params).fetchone()[0]
            rows = conn.execute(
                f"""SELECT id, mal_id, anilist_id, title, type, year, status, score, poster, chapters_json
                    FROM manga {wsql} ORDER BY {order_sql} LIMIT ? OFFSET ?""",
                [*params, per_page, offset],
            ).fetchall()
            src_map = {}
            if rows:
                ids = [r["id"] for r in rows]
                ph = ",".join("?" for _ in ids)
                for mid, src in conn.execute(f"SELECT manga_id, source FROM site_mappings WHERE manga_id IN ({ph})", ids):
                    src_map.setdefault(mid, []).append(src)

        items = []
        for r in rows:
            sc = 0
            cj = r["chapters_json"]
            if cj and len(cj) > 2:
                try:
                    sc = len(json.loads(cj))
                except Exception:
                    pass
            items.append({
                "id": r["id"], "title": r["title"], "type": r["type"], "year": r["year"],
                "score": r["score"], "saved_chapters": sc, "poster": r["poster"],
                "sources": src_map.get(r["id"], ["kuroiru"]),
            })
        return web.json_response({"total": total, "page": page, "per_page": per_page, "items": items})

    async def api_detail(request):
        rid = request.match_info["id"]
        rec = build_unified_response(rid)
        if not rec:
            raise web.HTTPNotFound(text="Not found")
        return web.json_response(rec)

    async def api_chapter_pages(request):
        cid = request.match_info["cid"]
        if not re.fullmatch(r"[0-9a-fA-F-]{10,64}", cid):
            return web.json_response({"error": "invalid chapter id"}, status=400)
        from urllib.parse import quote
        target_url = f"https://api.mangadex.org/at-home/server/{cid}"
        proxies = [
            "https://mute-resonance-7947.anifixmaurya.workers.dev/?url=",
            "https://noisy-star-51d5.mauryadivyansh598.workers.dev/?url=",
            "https://manga.anshika-maurya5656.workers.dev/?url=",
            "https://manga.study-self7812.workers.dev/?url=",
            "https://weathered-smoke-c472.cyngcreator1234.workers.dev/?url=",
        ]
        urls_to_try = [target_url] + [p + quote(target_url, safe="") for p in proxies]
        last_err = "unavailable"
        async with ClientSession(timeout=ClientTimeout(total=12)) as session:
            for try_url in urls_to_try:
                try:
                    async with session.get(try_url) as resp:
                        if not resp.ok:
                            last_err = f"HTTP {resp.status}"
                            continue
                        data = await resp.json()
                        base = data.get("baseUrl", "")
                        ch = data.get("chapter") or {}
                        h = ch.get("hash", "")
                        files = ch.get("data") or []
                        if base and h and files:
                            return web.json_response({"pages": [f"{base}/data/{h}/{f}" for f in files]})
                except Exception as exc:
                    last_err = str(exc)
        return web.json_response({"error": last_err}, status=502)

    async def api_sync(_request):
        sync_script = config.PIPELINE_DIR / "sync_combined.py"
        if not sync_script.exists():
            return web.json_response({"error": "sync_combined.py not found"}, status=500)
        sys.path.insert(0, str(sync_script.parent))
        import sync_combined
        await asyncio.to_thread(sync_combined.sync, master_db, mangadot_db, None)
        k_cache["sig"] = None
        ks = get_kuroiru_stats()
        return web.json_response(ks)

    async def api_export_kuroiru_csv(_request):
        buf = io.StringIO()
        w = csv.writer(buf, quoting=csv.QUOTE_ALL)
        w.writerow([
            "ID", "MAL_ID", "AniList_ID", "MangaDex_ID", "Title", "Type", "Genres", "Author",
            "Year", "Status", "Score", "Volumes", "Chapters_Count", "Chapter_Image_URLs_Count",
            "Poster", "Banner", "Banner_Source", "Kuroiru_URL", "MangaDex_URL", "Description", "Chapters_JSON",
        ])
        cnt = 0
        with connect_ro(master_db) as conn:
            for r in conn.execute("SELECT * FROM manga WHERE id NOT LIKE 'mdot_%'"):
                cnt += 1
                try:
                    chaps = json.loads(r["chapters_json"] or "[]")
                except Exception:
                    chaps = []
                img_cnt = sum(len(c.get("image_urls") or []) for c in chaps)
                w.writerow([
                    r["id"], r["mal_id"], r["anilist_id"], r["mangadex_id"], r["title"], r["type"],
                    r["genres"], r["author"], r["year"], r["status"], r["score"], r["total_volumes"],
                    len(chaps), img_cnt, r["poster"], r["banner"], r["banner_source"],
                    r["kuroiru_url"], r["mangadex_url"], r["description"], r["chapters_json"],
                ])
        return web.Response(
            body=("\ufeff" + buf.getvalue()).encode("utf-8"),
            content_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="kuroiru_only_{cnt}.csv"'},
        )

    async def api_export_mangadot_csv(_request):
        buf = io.StringIO()
        w = csv.writer(buf, quoting=csv.QUOTE_ALL)
        w.writerow([
            "MangaDot_ID", "MangaDot_URL", "Title", "Title_Romanized", "Title_Native",
            "AniList_ID", "MAL_ID", "MangaDex_ID", "Kitsu_ID", "MangaUpdates_ID", "AnimePlanet_ID",
            "Shikimori_ID", "ANN_ID", "MangaBaka_ID", "Year", "Status", "Rating", "Chapters",
            "Poster_URL", "Banner_URL", "Genres", "Description",
        ])
        cnt = 0
        if mangadot_db and mangadot_db.exists():
            with connect_ro(mangadot_db) as conn:
                for mid, title, raw in conn.execute("SELECT id, title, metadata FROM manga WHERE status='completed' ORDER BY id"):
                    cnt += 1
                    try:
                        m = json.loads(raw or "{}")
                    except Exception:
                        m = {}
                    w.writerow([
                        mid, f"https://mangadot.net/manga/{mid}", title,
                        m.get("title_romanized") or "", m.get("title_native") or "",
                        m.get("anilist_id") or "", m.get("mal_id") or "", m.get("mangadex_id") or "",
                        m.get("kitsu_id") or "", m.get("mangaupdates_id") or "", m.get("anime_planet_id") or "",
                        m.get("shikimori_id") or "", m.get("ann_id") or "", m.get("mangabaka_id") or "",
                        m.get("year") or "", m.get("status") or "", m.get("rating") or "", m.get("chapter_count") or 0,
                        abs_mdot(m.get("photo") or ""), abs_mdot(m.get("banner_image") or ""),
                        ", ".join(m.get("genres") or []) if isinstance(m.get("genres"), list) else (m.get("genres") or ""),
                        m.get("description") or "",
                    ])
        return web.Response(
            body=("\ufeff" + buf.getvalue()).encode("utf-8"),
            content_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="mangadot_live_{cnt}.csv"'},
        )

    async def api_export_combined_csv(_request):
        sync_script = config.PIPELINE_DIR / "sync_combined.py"
        sys.path.insert(0, str(sync_script.parent))
        import sync_combined
        tmp = master_db.with_name("combined_export_tmp.csv")
        def build():
            with sqlite3.connect(f"file:{master_db.as_posix()}?mode=ro", uri=True) as mc:
                mc.row_factory = sqlite3.Row
                sync_combined.export_combined_csv(mc, tmp)
            return tmp.read_bytes()
        data = await asyncio.to_thread(build)
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return web.Response(
            body=data,
            content_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="kuroiru_mangadot_combined.csv"'},
        )

    async def api_img_proxy(request):
        from urllib.parse import urlparse
        raw_url = request.query.get("url", "").strip()
        if not raw_url:
            raise web.HTTPBadRequest(text="missing url")
        parsed = urlparse(raw_url)
        host = (parsed.hostname or "").lower()
        allowed_suffixes = (
            ".atsu.moe", ".pstatic.net", ".mangadex.network", ".anilist.co",
            ".kitsu.app", ".kitsu.io", ".comick.pictures", ".mangabaka.dev", ".aniworks.net",
        )
        allowed_exact = {
            "atsu.moe", "cdn.atsu.moe", "uploads.mangadex.org", "s4.anilist.co",
            "media.kitsu.app", "media.kitsu.io", "meo.comick.pictures",
            "images.mangabaka.dev", "cdn.mangabaka.dev", "static.kuroiru.co",
        }
        if parsed.scheme != "https" or (host not in allowed_exact and not any(host.endswith(s) for s in allowed_suffixes)):
            raise web.HTTPForbidden(text="host not allowed")
        hdrs = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/133.0.0.0 Safari/537.36",
            "Accept": "image/avif,image/webp,image/*,*/*;q=0.8",
        }
        if host.endswith(".pstatic.net") or "webtoons.com" in host:
            hdrs["Referer"] = "https://www.webtoons.com/"
        elif "atsu.moe" in host:
            hdrs["Referer"] = "https://atsu.moe/"
        elif "mangadex" in host:
            hdrs["Referer"] = "https://mangadex.org/"
        try:
            async with ClientSession(timeout=ClientTimeout(total=15)) as session:
                async with session.get(raw_url, headers=hdrs, allow_redirects=True) as resp:
                    if not resp.ok:
                        return web.Response(status=resp.status, text=f"upstream {resp.status}")
                    body = await resp.read()
                    ct = resp.headers.get("Content-Type", "image/jpeg")
                    return web.Response(
                        body=body,
                        content_type=ct.split(";")[0],
                        headers={
                            "Cache-Control": "public, max-age=86400",
                            "Cross-Origin-Resource-Policy": "cross-origin",
                            "Access-Control-Allow-Origin": "*",
                        },
                    )
        except Exception as exc:
            return web.Response(status=502, text=str(exc))

    async def api_webtoons_episode_pages(request):
        import html as htmllib
        from urllib.parse import urlparse
        ep_url = request.query.get("url", "").strip()
        parsed = urlparse(ep_url)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() not in ("www.webtoons.com", "m.webtoons.com"):
            return web.json_response({"error": "invalid webtoons url"}, status=400)
        hdrs = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/133.0.0.0 Safari/537.36",
            "Referer": "https://www.webtoons.com/",
        }
        try:
            async with ClientSession(timeout=ClientTimeout(total=15)) as session:
                async with session.get(ep_url, headers=hdrs) as resp:
                    if not resp.ok:
                        return web.json_response({"error": f"HTTP {resp.status}"}, status=resp.status)
                    html = await resp.text()
            pages = [htmllib.unescape(u) for u in re.findall(r'class="_images"[^>]+data-url="([^"]+)"', html)]
            return web.json_response({"pages": pages})
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=502)

    app.router.add_get("/", index)
    app.router.add_get("/img", api_img_proxy)
    app.router.add_get("/api/webtoons/episode/pages", api_webtoons_episode_pages)
    app.router.add_get("/api/stats", api_stats)
    app.router.add_get("/api/logs", api_logs)
    app.router.add_post("/api/lunarx/sync", api_lunar_sync)
    app.router.add_post("/api/yaoi/sync", api_yaoi_sync)
    app.router.add_get("/api/catalog/stats", api_catalog_stats)
    app.router.add_get("/api/staging/list", api_catalog_list)
    app.router.add_get("/api/staging/item/{id}", api_catalog_item)
    app.router.add_get("/api/catalog/list", api_catalog_list)
    app.router.add_get("/api/catalog/item/{id}", api_catalog_item)
    app.router.add_post("/api/catalog/rebuild", api_catalog_rebuild)
    app.router.add_get("/api/export/staging/{name}", api_export_catalog_file)
    app.router.add_get("/api/mangadot/list", api_mangadot_list)
    app.router.add_get("/api/mangadot/item/{id}", api_mangadot_item)
    app.router.add_get("/api/aniworks/list", api_aniworks_list)
    app.router.add_get("/api/aniworks/item/{id}", api_aniworks_item)
    app.router.add_get("/api/atsu/list", api_atsu_list)
    app.router.add_get("/api/atsu/item/{id}", api_atsu_item)
    app.router.add_get("/api/webtoons/list", api_webtoons_list)
    app.router.add_get("/api/manga", api_manga)
    app.router.add_get("/api/manga/{id}", api_detail)
    app.router.add_get("/api/chapter/{cid}/pages", api_chapter_pages)
    app.router.add_post("/api/sync", api_sync)
    app.router.add_get("/api/export/kuroiru_csv", api_export_kuroiru_csv)
    app.router.add_get("/api/export/mangadot_csv", api_export_mangadot_csv)
    app.router.add_get("/api/export/aniworks_csv", api_export_aniworks_csv)
    app.router.add_get("/api/export/csv", api_export_combined_csv)
    return app


def main():
    p = argparse.ArgumentParser(description="Multi-site live dashboard (Unified Catalog + Kuroiru + MangaDot + AniWorks)")
    p.add_argument("--db", default=str(config.KUROIRU_DB), help="Master Kuroiru SQLite DB")
    p.add_argument("--mangadot-db", default=str(config.MANGADOT_DB), help="Live MangaDot SQLite DB")
    p.add_argument("--aniworks-db", default=str(config.ANIWORKS_DB), help="Live AniWorks SQLite DB (optional)")
    p.add_argument("--log", default="", help="Kuroiru log file")
    p.add_argument("--mangadot-log", default="", help="MangaDot log file")
    p.add_argument("--aniworks-log", default="", help="AniWorks log file")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8787)
    args = p.parse_args()

    master_db = Path(args.db).resolve()
    md_db = Path(args.mangadot_db).resolve()
    aw_db = Path(args.aniworks_db).resolve() if args.aniworks_db else None
    k_log = Path(args.log).resolve() if args.log else None
    m_log = Path(args.mangadot_log).resolve() if args.mangadot_log else None
    a_log = Path(args.aniworks_log).resolve() if args.aniworks_log else None
    print(f"Unified 6-Source Live Dashboard at http://{args.host}:{args.port}")
    web.run_app(make_app(master_db, md_db, k_log, m_log, aw_db, a_log), host=args.host, port=args.port, print=None)


if __name__ == "__main__":
    main()











