#!/usr/bin/env python3
"""
FANFOX + MANGAKATANA + ATSU — ek script, teen verified sites (koi pip nahi; Atsu engine curl binary use karta hai)
==============================================================================
FanFox (fanfox.net) aur MangaKatana (mangakatana.com) — ye dono sites is
script me LIVE-VERIFIED hain (poori chapter-image sequences + flags clean).
Ek hi file chalao, dono crawl honge; output alag-alag folders me.

POWER features:
  * Bilkul stdlib (urllib) — `pip install` kuch nahi chahiye, kahin bhi chalega
  * Parallel workers (titles ek saath, --workers)
  * Rate-limiter (--delay-ms: requests ke beech minimum gap, polite + safe)
  * Retry with backoff + Retry-After respect (429/5xx par)
  * Skip-if-exists:<site>/titles.json pehle se hai to site skip (override: --force)
  * Har title ke saath data-quality flags — galat/missing data silently nahi

FanFox mechanism: directory saari genres crawl → series page parse →
chapterfun.ashx ka packed-JS unpack (guidkey) → har page ka sliding-window
request → arr[0] = us page ki image, filename /pNNN se sequence verify.
MangaKatana mechanism: /manga/page/<n> listing → series (status class se) →
chapter page ka `thzq` JS array (token URLs, expires — turant record karo).

Output (per site): <out-root>/fanfox/ aur <out-root>/mangakatana/ me
  titles.json / titles.csv / chapters.csv / chapter_images.csv

Usage:
  python3 fanfox_mangakatana.py                                  # DONO full library, ALL chapters (bahut lambaa!)
  python3 fanfox_mangakatana.py --sites fanfox --limit-titles 3 --chapter-mode latest   # pehle test
  python3 fanfox_mangakatana.py --sites mangakatana --genre action --chapter-mode latest
  python3 fanfox_mangakatana.py --sites atsu --genre Adventure --status completed --type Manga.Manhwa.Manhua --limit-titles 3 --chapter-mode latest
  python3 fanfox_mangakatana.py --genre adventure --pages 2 --limit-titles 10
  python3 fanfox_mangakatana.py --chapter-mode none              # sirf metadata
  python3 fanfox_mangakatana.py --workers 8 --delay-ms 100 --validate-images

Options:
  --sites fanfox,mangakatana,atsu   kaunsi sites (default: teeno)
  --chapter-mode all|latest|none   (default: all)
  --limit-titles N             per-site title cap (0 = unlimited)
  --pages N                    listing pages cap (0 = unlimited)
  --genre SLUG                 sirf ye genre (dono sites par)
  --status / --sort            FanFox only (all|completed|ongoing|updated /
                               popularity|az|rating|latest|news)
  --url URL                    FanFox custom directory URL
  --workers N                  parallel title workers (default 4)
  --delay-ms N                 requests ke beech min gap (default: FanFox 0,
                               MangaKatana 150; explicit 0 = band)
  --validate-images            har image HTTP-check (slow)
  --validate-posters           poster HTTP-check (MangaKatana; FanFox par
                               poster check hamesha on hai — proven behavior)
  --out-root DIR               output root (default: ./duo_output)
  --force                      existing output overwrite karo (warna skip)

⚠️ Bina flags ke run = teeno POORI libraries, saare chapters — FanFox akela
saari genres crawl karta hai isliye ghanto lag sakte hain. Pehle hamesha
--limit-titles 3 --chapter-mode latest se smoke-test karo.
"""
import argparse
import csv
import html as html_lib
import json
import re
import sys
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# --------------------------------------------------------------------------- #
# Shared: rate limiter + HTTP
# --------------------------------------------------------------------------- #
class RateLimiter:
    """Requests ke beech minimum gap (ms). Thread-safe."""
    def __init__(self, min_gap_ms=0):
        self.gap = max(0, min_gap_ms) / 1000.0
        self._lock = threading.Lock()
        self._next_ok = 0.0

    def wait(self):
        if self.gap <= 0:
            return
        with self._lock:
            now = time.time()
            start = max(now, self._next_ok)
            self._next_ok = start + self.gap
        delay = start - time.time()
        if delay > 0:
            time.sleep(delay)


_FF_LIM = None   # FanFox rate limiter (run start par set)
_MK_LIM = None   # MangaKatana rate limiter


def _get_text(url, referer=None, retries=3, timeout=30, limiter=None):
    """Text fetch with retry/backoff + Retry-After. Returns (text, status)."""
    headers = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9",
               "Accept": "text/html,application/xhtml+xml"}
    if referer:
        headers["Referer"] = referer
    last = None
    for attempt in range(retries):
        if limiter:
            limiter.wait()
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", errors="ignore"), r.status
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                ra = e.headers.get("Retry-After") if e.headers else None
                try:
                    wait_s = min(float(ra), 60.0) if ra else 1.5 * (attempt + 1)
                except Exception:
                    wait_s = 1.5 * (attempt + 1)
                time.sleep(wait_s)
                continue
            raise
        except Exception as e:  # timeout / conn reset
            last = e
            if attempt < retries - 1:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise
    raise last


def _http_ok(url, referer=None):
    """Poster/image reachable hai ya nahi (Range GET, poora download nahi)."""
    headers = {"User-Agent": UA, "Range": "bytes=0-2047"}
    if referer:
        headers["Referer"] = referer
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as r:
            r.read(2048)
            return r.status in (200, 206)
    except urllib.error.HTTPError as e:
        return e.code in (200, 206)
    except Exception:
        return False


def _clean(s):
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", " ", s)
    s = html_lib.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


# --------------------------------------------------------------------------- #
# FANFOX (fanfox.net) — proven engine
# --------------------------------------------------------------------------- #
FF_BASE = "https://fanfox.net"
FF_GENRES_FALLBACK = [
    "action", "adventure", "comedy", "drama", "fantasy", "martial-arts",
    "shounen", "horror", "supernatural", "harem", "psychological", "romance",
    "school-life", "shoujo", "mystery", "sci-fi", "seinen", "tragedy",
    "ecchi", "sports", "slice-of-life", "mature", "shoujo-ai", "webtoons",
    "doujinshi", "one-shot", "smut", "yaoi", "josei", "historical",
    "shounen-ai", "gender-bender", "adult", "yuri", "mecha", "lolicon",
    "shotacon",
]


def ff_fetch(url, referrer=None, retries=3, timeout=30):
    return _get_text(url, referer=referrer, retries=retries, timeout=timeout, limiter=_FF_LIM)


# --- Dean Edwards packer unpacker (dono variants auto-detect) ---
def _js_unescape(s):
    def rep(m):
        c = m.group(1)
        return {"n": "\n", "t": "\t", "r": "\r"}.get(c, c)
    return re.sub(r"\\(.)", rep, s)


def _packer_enc(c, a):
    pre = _packer_enc(c // a, a) if c >= a else ""
    r = c % a
    if r > 35:
        suf = chr(r + 29)
    elif r < 10:
        suf = str(r)
    else:
        suf = chr(r - 10 + ord("a"))
    return pre + suf


_FF_PACKED_RE = re.compile(
    r"\}\('((?:[^'\\]|\\.)*)',(\d+),(\d+),'((?:[^'\\]|\\.)*)'\.split\('\|'\)")


def ff_unpack_packed(text):
    m = _FF_PACKED_RE.search(text)
    return ff_unpack_block(m, text) if m else None


def ff_unpack_block(m, full_text):
    # Packer apna regex khud batata hai: \b<tok>\b  ya  \b<tok>\w*\b
    window = full_text[max(0, m.start() - 600):m.start() + 50]
    use_w = "\\w*" in window
    payload = _js_unescape(m.group(1))
    radix, count = int(m.group(2)), int(m.group(3))
    words = _js_unescape(m.group(4)).split("|")
    out = payload
    for i in range(count - 1, -1, -1):
        if i < len(words) and words[i]:
            w = words[i]
            pat = r"\b" + re.escape(_packer_enc(i, radix)) + (r"\w*\b" if use_w else r"\b")
            out = re.sub(pat, lambda _m, w=w: w, out)
    return out


def ff_extract_guidkey(chapter_html):
    """Chapter page ke packed block se dm5 guidkey nikalo."""
    m = re.search(r'id="dm5_key"[^>]*value="([^"]+)"', chapter_html)
    if m and m.group(1).strip():
        return m.group(1).strip()
    dec = ff_unpack_packed(chapter_html)
    if dec:
        gm = re.search(r"guidkey\s*=\s*((?:'[^']*'\s*\+?\s*)+)", dec)
        if gm:
            return "".join(re.findall(r"'([^']*)'", gm.group(1)))
    return None


# --- Directory (listing) parsing ---
_FF_CARD_RE = re.compile(
    r'<a\s+href="(/manga/([a-z0-9_]+)/)"[^>]*title="([^"]*)"[^>]*>\s*'
    r'<img[^>]+class="manga-list-1-cover"[^>]+src="([^"]+)"', re.I)
_FF_SUB_RE = re.compile(
    r'manga-list-1-item-subtitle">\s*<a\s+href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_FF_SCORE_RE = re.compile(r'class="item-score">\s*([\d.]+)\s*<', re.I)


def ff_parse_directory_page(html_text):
    cards = {}
    order = []
    for m in _FF_CARD_RE.finditer(html_text):
        slug = m.group(2)
        if slug in cards:
            continue
        window = html_text[m.end():m.end() + 2500]
        sub = _FF_SUB_RE.search(window)
        sc = _FF_SCORE_RE.search(window)
        latest_url = None
        latest_label = None
        if sub:
            latest_url = urllib.parse.urljoin(FF_BASE, html_lib.unescape(sub.group(1).strip()))
            latest_label = _clean(sub.group(2))
        cards[slug] = {
            "slug": slug,
            "title": html_lib.unescape(m.group(3).strip()),
            "poster": html_lib.unescape(m.group(4).strip()),
            "latestChapterUrl": latest_url,
            "latestChapterLabel": latest_label,
            "score": float(sc.group(1)) if sc else None,
        }
        order.append(slug)
    return [cards[s] for s in order]


def ff_directory_last_page(html_text, slug_pattern):
    nums = [int(n) for n in re.findall(slug_pattern, html_text)]
    return max(nums) if nums else 1


def ff_genre_page_url(genre, status, sort, page):
    path = f"{FF_BASE}/directory/{genre}/"
    if status and status != "all":
        path += f"{status}/"
    if page and page > 1:
        path += f"{page}.html"
    q = {"az": "az", "rating": "rating", "latest": "latest", "news": "news"}.get(sort)
    if q:
        path += f"?{q}"
    return path


def ff_discover_genres():
    try:
        html_text, _ = ff_fetch(f"{FF_BASE}/directory/")
        found = []
        for g in re.findall(r'href="/directory/([a-z0-9-]+)/"', html_text):
            if g not in ("updated", "completed", "ongoing") and g not in found:
                found.append(g)
        return found or FF_GENRES_FALLBACK
    except Exception as e:
        print(f"[fanfox] genre discovery fail ({e}) — fallback list use hogi", flush=True)
        return FF_GENRES_FALLBACK


# --- Series page parsing ---
_FF_CHAPTER_HREF_RE = re.compile(
    r'href="(/manga/([a-z0-9_]+)/(?:v([^/"]+)/)?c([0-9]+(?:\.[0-9]+)?)/1\.html)"')


def ff_parse_series_page(html_text, slug):
    info = {"flags": []}
    m = re.search(r'class="detail-info-right-title-font">([^<]+)<', html_text)
    info["title"] = html_lib.unescape(m.group(1).strip()) if m else None

    m = re.search(r'class="detail-info-right-title-tip">\s*([^<]+?)\s*<', html_text)
    pub = _clean(m.group(1)).lower() if m else ""
    info["publicationStatus"] = "completed" if "complet" in pub else ("ongoing" if pub else None)

    m = re.search(r'class="item-score">\s*([\d.]+)\s*<', html_text)
    info["score"] = float(m.group(1)) if m else None

    m = re.search(r'/search/author/[^"]*"[^>]*title="([^"]+)"', html_text)
    if not m:
        m = re.search(r'/search/author/[^"]*"[^>]*>([^<]+)<', html_text)
    info["author"] = html_lib.unescape(m.group(1).strip()) if m else None

    genres = []
    gm = re.search(r'class="detail-info-right-tag-list">(.*?)</p>', html_text, re.S)
    if gm:
        for href, name in re.findall(r'href="/directory/([a-z0-9-]+)/"[^>]*title="([^"]+)"', gm.group(1)):
            genres.append(html_lib.unescape(name))
    info["genres"] = genres

    syn = None
    m = re.search(r'class="fullcontent">(.*?)</p>', html_text, re.S)
    if m:
        syn = _clean(m.group(1))
    if not syn:
        m = re.search(r'class="detail-info-right-content">(.*?)<a ', html_text, re.S)
        if m:
            syn = _clean(m.group(1))
    info["synopsis"] = syn or None

    poster = None
    comic_id = None
    m = re.search(r'(https?:)?//[a-z0-9.-]*mfcdn\.net/store/manga/(\d+)/cover\.jpg[^"\']*', html_text)
    if m:
        comic_id = m.group(2)
        poster = "https:" + m.group(0) if m.group(0).startswith("//") else m.group(0)
    info["comicId"] = comic_id
    info["poster"] = poster

    m = re.search(r'Last Updated:\s*([A-Za-z]{3}\s*\d{1,2},\s*\d{4})', html_text)
    info["lastUpdated"] = m.group(1).strip() if m else None

    chapters = []
    seen = set()
    region = html_text
    cm = re.search(r'id="chapterlist">(.*?)(?:id="comment-box|FACEBOOK COMMENTS)', html_text, re.S | re.I)
    if cm and cm.group(1) is not None:
        region = cm.group(1)
    for m in _FF_CHAPTER_HREF_RE.finditer(region):
        href, cslug, vol, num_raw = m.group(1), m.group(2), m.group(3), m.group(4)
        if cslug != slug or href in seen:
            continue
        seen.add(href)
        win = region[m.end():m.end() + 500]
        lm = re.search(r'class="title3">(.*?)</p>', win, re.S)
        dm = re.search(r'class="title2">(.*?)</p>', win, re.S)
        label = _clean(lm.group(1)) if lm else f"Ch.{num_raw}"
        updated = _clean(dm.group(1)) if dm else None
        try:
            number = float(num_raw)
        except ValueError:
            number = None
        chapters.append({
            "url": FF_BASE + href,
            "volume": vol,
            "numberRaw": num_raw,
            "number": number,
            "label": label,
            "updatedAt": updated,
            "chapterId": f"v{vol}-c{num_raw}" if vol else f"c{num_raw}",
            "numericId": None,
            "listedPages": None,
            "images": [],
        })
    info["chapters"] = chapters
    return info


# --- Chapter images (chapterfun.ashx sliding window) ---
def ff_parse_chapterfun_code(code):
    """Decoded chapterfun JS se image URLs (order = window order)."""
    pixm = re.search(r'var pix\s*=\s*"([^"]+)"', code)
    pix = pixm.group(1) if pixm else None
    basem = re.search(r'pvalue\[i\]\s*=\s*"([^"]+)"\s*\+pvalue\[i\]', code)
    base0 = basem.group(1) if basem else pix
    arrm = re.search(r'pvalue\s*=\s*\[([^\]]*)\]', code)
    frags = re.findall(r'"([^"]+)"', arrm.group(1)) if arrm else []
    urls = []
    for i, frag in enumerate(frags):
        base = base0 if i == 0 else pix
        if base is None:
            continue
        u = base + frag
        urls.append("https:" + u if u.startswith("//") else u)
    return urls


def ff_fetch_chapter_images(chapter_url, checkpoint=None):
    """
    Returns (images, flags, numeric_id, imagecount)
    images: [{"index": 1, "url": ...}, ...]  (requested page index ke hisaab se)
    """
    flags = []
    html_text, _ = ff_fetch(chapter_url, chapter_url)
    m_cid = re.search(r'var comicid\s*=\s*(\d+)', html_text)
    m_ch = re.search(r'var chapterid\s*=\s*(\d+)', html_text)
    m_ic = re.search(r'var imagecount\s*=\s*(\d+)', html_text)
    if not (m_ch and m_ic):
        return [], ["CHAPTER_PAGE_FAILED"], None, None
    chapterid = m_ch.group(1)
    imagecount = int(m_ic.group(1))
    key = ff_extract_guidkey(html_text)
    if not key:
        return [], ["GUIDKEY_NOT_FOUND"], chapterid, imagecount
    by_index = {}
    for page in range(1, imagecount + 1):
        if checkpoint:
            checkpoint()
        cf_url = urllib.parse.urljoin(
            chapter_url, f"chapterfun.ashx?cid={chapterid}&page={page}&key={key}")
        try:
            resp, _ = ff_fetch(cf_url, referrer=chapter_url, retries=2)
        except Exception as exc:
            if checkpoint and getattr(exc, "code", None) in (401, 403, 429):
                raise
            continue
        code = ff_unpack_packed(resp)
        if not code:
            continue
        urls = ff_parse_chapterfun_code(code)
        if urls:
            by_index[page] = urls[0]  # window ka pehla = is page ki image
    images = []
    for idx in range(1, imagecount + 1):
        if idx in by_index:
            images.append({"index": idx, "url": by_index[idx]})
    if len(images) != imagecount:
        flags.append("IMAGE_COUNT_MISMATCH")
    for im in images:
        fm = re.search(r"/p(\d+)\.", im["url"])
        if fm and int(fm.group(1)) != im["index"]:
            flags.append("IMAGE_SEQUENCE_GAP")
            break
    if not images:
        flags.append("CHAPTERFUN_FAILED")
    return images, flags, chapterid, imagecount


def ff_build_title(card, o):
    slug = card["slug"]
    url = f"{FF_BASE}/manga/{slug}/"
    flags = []
    rec = {
        "seriesId": None,
        "titleId": None,
        "slug": slug,
        "url": url,
        "title": card.get("title"),
        "type": None,
        "publicationStatus": None,
        "contentRating": None,
        "year": None,
        "score": card.get("score"),
        "rank": None,
        "follows": None,
        "author": None,
        "genres": [],
        "tags": [],
        "synopsis": None,
        "posterUrl": None,
        "posterMedium": None,
        "posterSmall": None,
        "bannerUrl": None,
        "bannerIsSeparate": False,
        "bannerNote": "NO_BANNER_ON_SITE",
        "latestChapterFromCard": {"label": card.get("latestChapterLabel"),
                                  "url": card.get("latestChapterUrl")},
        "status": flags,
        "chapters": [],
        "chapterCount": 0,
    }
    try:
        shtml, _ = ff_fetch(url, url)
    except Exception as e:
        flags.append("SERIES_PAGE_FAILED")
        rec["posterUrl"] = card.get("poster")
        print(f"  [fanfox FAIL] series page {slug}: {e}", flush=True)
        return rec
    info = ff_parse_series_page(shtml, slug)
    if not pilot_match(o, [info.get("title")],info.get("genres")): raise ValueError("source identity or rating mismatch")
    if info.get("title"):
        rec["title"] = info["title"]
    rec["publicationStatus"] = info.get("publicationStatus")
    if info.get("score") is not None:
        rec["score"] = info["score"]
    rec["author"] = info.get("author")
    rec["genres"] = info.get("genres") or []
    rec["synopsis"] = info.get("synopsis")
    rec["seriesId"] = info.get("comicId") or slug
    rec["titleId"] = rec["seriesId"]
    rec["lastUpdated"] = info.get("lastUpdated")
    poster = info.get("poster") or card.get("poster")
    if poster:
        poster = "https:" + poster if poster.startswith("//") else poster
        if poster.startswith("http://"):
            poster = "https://" + poster[len("http://"):]
    rec["posterUrl"] = poster
    rec["posterMedium"] = poster
    rec["posterSmall"] = poster
    rec["bannerUrl"] = poster
    if not poster:
        flags.append("MISSING_POSTER")
    elif not _http_ok(poster, url):
        flags.append("POSTER_UNREACHABLE")

    chapters = info.get("chapters") or []
    if not chapters:
        flags.append("NO_CHAPTERS_ON_SITE")
    seen_ids = set()
    for ch in chapters:
        if ch["chapterId"] in seen_ids:
            flags.append("DUPLICATE_CHAPTER_ID")
            break
        seen_ids.add(ch["chapterId"])

    rec["chapterListTotal"] = len(chapters)
    mode = o.chapter_mode
    if mode == "latest" and chapters:
        latest_url = card.get("latestChapterUrl")
        pick = None
        for ch in chapters:
            if latest_url and ch["url"] == latest_url:
                pick = ch
                break
        chapters = [pick or chapters[0]]
    elif mode == "none":
        chapters = []

    for ch in chapters:
        out_ch = {
            "chapterId": ch["chapterId"],
            "numericId": ch.get("numericId"),
            "number": ch["number"],
            "volume": ch["volume"],
            "label": ch["label"],
            "language": "en",
            "updatedAt": ch["updatedAt"],
            "url": ch["url"],
            "listedPages": None,
            "imageCount": 0,
            "images": [],
        }
        if mode != "none":
            try:
                images, cflags, numeric_id, icount = ff_fetch_chapter_images(ch["url"])
            except Exception as e:
                images, cflags, numeric_id, icount = [], ["CHAPTER_PAGE_FAILED"], None, None
                print(f"  [fanfox FAIL] chapter {slug} {ch['label']}: {e}", flush=True)
            for f in cflags:
                if f not in flags:
                    flags.append(f)
            out_ch["numericId"] = numeric_id
            out_ch["listedPages"] = icount
            out_ch["images"] = images
            out_ch["imageCount"] = len(images)
            if o.validate_images and images:
                bad = any(not _http_ok(im["url"], ch["url"]) for im in images)
                if bad and "IMAGE_UNREACHABLE" not in flags:
                    flags.append("IMAGE_UNREACHABLE")
        rec["chapters"].append(out_ch)

    rec["chapterCount"] = len(chapters)
    return rec


def ff_crawl_cards(o):
    """Saari listings crawl karke deduped cards do."""
    cards = {}
    order = []

    def add_page(html_text):
        new = 0
        for card in ff_parse_directory_page(html_text):
            if card["slug"] not in cards:
                cards[card["slug"]] = card
                order.append(card["slug"])
                new += 1
        return new

    if o.url:
        m = re.search(r"/(\d+)\.html(\?.*)?$", o.url)
        base_url = o.url
        start = 1
        if m:
            start = int(m.group(1))
            base_url = o.url[:m.start(1)] + "{N}" + o.url[m.end(1):]
        html_text, _ = ff_fetch(o.url)
        last = ff_directory_last_page(
            html_text, r'href="/directory/[^"]*/(\d+)\.html"') if "/directory/" in o.url else start
        last = max(last, start)
        end = min(last, start + o.pages - 1) if o.pages else last
        print(f"[fanfox crawl] custom URL pages {start}..{end}", flush=True)
        add_page(html_text)
        for p in range(start + 1, end + 1):
            u = base_url.replace("{N}", str(p))
            try:
                h, _ = ff_fetch(u)
            except Exception as e:
                print(f"[fanfox crawl] page {p} fail: {e}", flush=True)
                break
            if add_page(h) == 0:
                print(f"[fanfox crawl] page {p}: koi nayi series nahi — ruk gaya", flush=True)
                break
            print(f"[fanfox crawl] page {p}: total {len(order)}", flush=True)
        return [cards[s] for s in order]

    genres = [o.genre] if o.genre else ff_discover_genres()
    print(f"[fanfox crawl] genres={len(genres)} status={o.status} sort={o.sort}", flush=True)
    for genre in genres:
        first_url = ff_genre_page_url(genre, o.status, o.sort, 1)
        try:
            html_text, _ = ff_fetch(first_url)
        except Exception as e:
            print(f"[fanfox crawl] {genre} page1 fail: {e}", flush=True)
            continue
        pattern = rf'href="/directory/{re.escape(genre)}/(?:{o.status}/)?(\d+)\.html"'
        if o.status == "all":
            pattern = rf'href="/directory/{re.escape(genre)}/(\d+)\.html"'
        last = ff_directory_last_page(html_text, pattern)
        end = min(last, o.pages) if o.pages else last
        got = add_page(html_text)
        print(f"[fanfox crawl] {genre}: last={last} page1 new={got} total={len(order)}", flush=True)
        for p in range(2, end + 1):
            u = ff_genre_page_url(genre, o.status, o.sort, p)
            try:
                h, _ = ff_fetch(u)
            except Exception as e:
                print(f"[fanfox crawl] {genre} p{p} fail: {e}", flush=True)
                break
            if add_page(h) == 0:
                print(f"[fanfox crawl] {genre} p{p}: koi nayi series nahi — ruk gaya", flush=True)
                break
            if p % 10 == 0:
                print(f"[fanfox crawl] {genre} p{p}: total {len(order)}", flush=True)
    return [cards[s] for s in order]


def ff_fallback_record(card):
    return {"seriesId": card["slug"], "titleId": card["slug"],
            "slug": card["slug"], "url": f"{FF_BASE}/manga/{card['slug']}/",
            "title": card.get("title"), "type": None,
            "publicationStatus": None, "contentRating": None, "year": None,
            "score": card.get("score"), "rank": None, "follows": None,
            "author": None, "genres": [], "tags": [], "synopsis": None,
            "posterUrl": card.get("poster"), "posterMedium": card.get("poster"),
            "posterSmall": card.get("poster"), "bannerUrl": card.get("poster"),
            "bannerIsSeparate": False, "bannerNote": "NO_BANNER_ON_SITE",
            "status": ["SERIES_PAGE_FAILED"], "chapters": [], "chapterCount": 0}


# --------------------------------------------------------------------------- #
# MANGAKATANA (mangakatana.com) — proven engine
# --------------------------------------------------------------------------- #
MK_BASE = "https://mangakatana.com"


def mk_fetch_text(url):
    text, _ = _get_text(url, limiter=_MK_LIM)
    return text


def mk_abs_url(u):
    if not u:
        return u
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("/"):
        return MK_BASE + u
    return u


_MK_MANGA_RE = re.compile(r'href="(https://mangakatana\.com/manga/([a-z0-9-]+)\.(\d+))"[^>]*>(.*?)</a>', re.S)
_MK_TITLE_INNER_RE = re.compile(r'(?:<img[^>]+alt="([^"]*)")', re.S)


def mk_parse_cards(page_html):
    """Listing page se (slug, numericId, title, poster) dicts, dedup order-preserving."""
    cards = {}
    for m in _MK_MANGA_RE.finditer(page_html):
        url, slug, nid, inner = m.group(1), m.group(2), m.group(3), m.group(4)
        key = (slug, nid)
        card = cards.setdefault(key, {"slug": slug, "numericId": nid, "url": url,
                                      "title": None, "poster": None})
        title = ""
        am = _MK_TITLE_INNER_RE.search(inner)
        if am:
            title = _clean(am.group(1))
        if not title:
            title = _clean(inner)
        imgm = re.search(r'<img[^>]+(?:src|data-src)="([^"]+)"', inner)
        poster = mk_abs_url(imgm.group(1)) if imgm else None
        # The image link often comes first with alt="[Cover]". The next
        # anchor for exactly this slug and ID carries the actual title.
        if title and title.casefold() not in ("[cover]", "cover") and not card["title"]:
            card["title"] = title
        if poster and not card["poster"]:
            card["poster"] = poster
    return list(cards.values())


def mk_parse_series(page_html, slug, nid):
    info = {}
    m = re.search(r"<h1[^>]*>(.*?)</h1>", page_html, re.S)
    info["title"] = _clean(m.group(1)) if m else None
    m = re.search(r'<img[^>]+src="(https://mangakatana\.com/imgs/cover/[^"]+)"', page_html)
    info["cover"] = mk_abs_url(m.group(1)) if m else None
    info["altTitles"] = []
    m = re.search(r"Alt name\(s\):\s*</[^>]+>\s*(.*?)(?:</td>|<br|Author)", page_html, re.S | re.I)
    if m:
        txt = _clean(m.group(1))
        info["altTitles"] = [t.strip() for t in txt.split(";") if t.strip()]
    info["authors"] = []
    m = re.search(r"Author\(s\)\s*/\s*Artist\(s\):(.*?)(?:</td>|Genres)", page_html, re.S | re.I)
    seg = m.group(1) if m else ""
    for am in re.finditer(r'href="https://mangakatana\.com/author/([a-z0-9-]+)\.(\d+)"[^>]*>(.*?)</a>', seg, re.S):
        info["authors"].append(_clean(am.group(3)))
    info["genres"] = []
    m = re.search(r"Genres?:(.*?)(?:</td>|Status)", page_html, re.S | re.I)
    seg = m.group(1) if m else ""
    for gm in re.finditer(r'href="https://mangakatana\.com/genre/([a-z0-9-]+)"[^>]*>(.*?)</a>', seg, re.S):
        info["genres"].append(_clean(gm.group(2)))
    info["statusRaw"] = None
    m = re.search(r'class="[^"]*\bstatus\s+(ongoing|completed)\b', page_html, re.I)
    if m:
        info["statusRaw"] = m.group(1).capitalize()
    if not info["statusRaw"]:
        m = re.search(r"Status:\s*(?:</[^>]+>\s*<[^>]+>\s*){0,3}([A-Za-z ]{3,30})", page_html, re.S | re.I)
        if m:
            info["statusRaw"] = _clean(m.group(1))
    info["synopsis"] = None
    m = re.search(r"Description\s*</[^>]+>\s*(?:<p[^>]*>)?(.*?)(?:</p>|Chapter\(s\))", page_html, re.S | re.I)
    if m:
        info["synopsis"] = _clean(m.group(1)) or None
    info["type"] = None
    low = [g.lower() for g in info["genres"]]
    for t in ("manhwa", "manhua", "manga"):
        if t in low:
            info["type"] = t.capitalize()
            break
    chapters = []
    seen = set()
    for cm in re.finditer(r'href="(https://mangakatana\.com/manga/' + re.escape(slug) + r"\." + re.escape(nid) + r'/c([0-9.]+))"[^>]*>(.*?)</a>\s*(?:</td>\s*<td[^>]*>)?\s*([^<]{0,20})', page_html, re.S):
        crow = cm.group(2)
        if crow in seen:
            continue
        seen.add(crow)
        label = _clean(cm.group(3)) or ("Chapter " + crow)
        date = _clean(cm.group(4)) or None
        chapters.append({"chapterId": crow, "numberRaw": crow, "label": label,
                         "url": mk_abs_url(cm.group(1)), "updatedText": date})
    info["chapters"] = chapters
    return info


def mk_parse_chapter_token_urls(page_html):
    """thzq array se token image URLs (order = page order)."""
    urls = []
    m = re.search(r"var\s+thzq\s*=\s*\[(.*?)\]\s*;", page_html, re.S)
    seg = m.group(1) if m else ""
    if seg:
        urls = re.findall(r"""['"](https?://[^'"]+)['"]""", seg)
        urls = [u for u in urls if "mangakatana.com/token/" in u or "/imgs/" in u]
    if not urls:
        m2 = re.search(r"var\s+ytaw\s*=\s*\[(.*?)\]\s*;", page_html, re.S)
        if m2:
            urls = [u for u in re.findall(r"""['"](https?://[^'"]+)['"]""", m2.group(1)) if "token" in u]
    if not urls:
        urls = [mk_abs_url(u) for u in re.findall(r'<img[^>]+src="([^"]*(?:mangakatana\.com/token/|/imgs/)[^"]*)"', page_html)]
    return urls


def mk_chapter_images(urls):
    """URLs -> [{index,url}] — trailing number se index (0-based URL -> 1-based)."""
    out = []
    seen_idx = set()
    for pos, u in enumerate(urls):
        m = re.search(r"/(\d+)\.(?:jpg|jpeg|png|webp|avif)(?:\?|$)", u)
        idx = int(m.group(1)) + 1 if m else pos + 1
        if idx in seen_idx:
            idx = pos + 1
        seen_idx.add(idx)
        out.append({"index": idx, "url": u})
    out.sort(key=lambda x: x["index"])
    return out


def mk_image_reachable(url):
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": UA, "Accept": "image/*",
            "Referer": MK_BASE + "/", "Range": "bytes=0-1023"})
        with urllib.request.urlopen(req, timeout=10) as r:
            r.read(1024)
            return r.status in (200, 206)
    except Exception:
        return False


def mk_any_image_unreachable(urls):
    if not urls:
        return False
    with ThreadPoolExecutor(max_workers=8) as ex:
        return any(not ok for ok in ex.map(mk_image_reachable, urls))


def mk_listing_url(o, page):
    base = f"{MK_BASE}/genre/{o.genre}" if o.genre else f"{MK_BASE}/manga"
    return f"{base}/page/{page}" if page > 1 else base


def mk_crawl_cards(o):
    cards, seen = [], set()
    page = 1
    while True:
        url = mk_listing_url(o, page)
        try:
            html_text = mk_fetch_text(url)
        except Exception as e:
            print(f"[mangakatana] listing page {page} fail: {e}", file=sys.stderr, flush=True)
            break
        page_cards = mk_parse_cards(html_text)
        added = 0
        for c in page_cards:
            k = (c["slug"], c["numericId"])
            if k not in seen:
                seen.add(k)
                cards.append(c)
                added += 1
        print(f"[mangakatana] page {page}: {len(page_cards)} links, {added} new, total {len(cards)}", flush=True)
        if not page_cards or added == 0:
            break
        if o.limit_titles > 0 and len(cards) >= o.limit_titles:
            break
        if o.pages > 0 and page >= o.pages:
            break
        page += 1
    return cards


def mk_build_title(o, card):
    slug, nid = card["slug"], card["numericId"]
    url = f"{MK_BASE}/manga/{slug}.{nid}"
    flags = []
    rec = {
        "seriesId": nid, "titleId": nid, "numericId": nid,
        "slug": slug, "url": url,
        "title": card.get("title"), "type": None, "publicationStatus": None,
        "contentRating": None, "year": None, "score": None, "rank": None, "follows": None,
        "author": None, "authors": [], "artists": [],
        "genres": [], "tags": [], "altTitles": [], "synopsis": None,
        "posterUrl": card.get("poster"), "posterMedium": card.get("poster"), "posterSmall": card.get("poster"),
        "bannerUrl": card.get("poster"), "bannerIsSeparate": False,
        "bannerNote": "NO_BANNER_ON_SITE",
        "chapters": [], "chapterCount": 0, "status": flags,
    }
    try:
        html_text = mk_fetch_text(url)
        info = mk_parse_series(html_text, slug, nid)
    except Exception:
        flags.append("SERIES_PAGE_FAILED")
        if not rec["posterUrl"]:
            flags.append("MISSING_POSTER")
        return rec
    if not pilot_match(o,[info.get("title"),*info.get("altTitles",[])],info.get("genres")): raise ValueError("source identity or rating mismatch")
    if info.get("title"):
        rec["title"] = info["title"]
    rec["type"] = info.get("type")
    st = (info.get("statusRaw") or "").lower()
    rec["publicationStatus"] = "completed" if "complet" in st else ("ongoing" if st else None)
    rec["genres"] = info.get("genres") or []
    rec["altTitles"] = info.get("altTitles") or []
    rec["synopsis"] = info.get("synopsis")
    rec["authors"] = info.get("authors") or []
    rec["author"] = ", ".join(rec["authors"]) or None
    poster = info.get("cover") or card.get("poster")
    rec["posterUrl"] = poster
    rec["posterMedium"] = poster
    rec["posterSmall"] = poster
    rec["bannerUrl"] = poster
    if not poster:
        flags.append("MISSING_POSTER")
    elif o.validate_posters and not mk_image_reachable(poster):
        flags.append("POSTER_UNREACHABLE")
    ch_rows = info.get("chapters") or []
    if not ch_rows:
        flags.append("NO_CHAPTERS_ON_SITE")
    seen_nums = set()
    for c in ch_rows:
        if c["numberRaw"] in seen_nums and "DUPLICATE_CHAPTER_ID" not in flags:
            flags.append("DUPLICATE_CHAPTER_ID")
            break
        seen_nums.add(c["numberRaw"])
    total = len(ch_rows)
    wanted = ch_rows
    if o.chapter_mode == "latest" and ch_rows:
        wanted = [ch_rows[0]]  # site table newest-first
    elif o.chapter_mode == "none":
        wanted = []
    for ch in wanted:
        try:
            num = float(ch["numberRaw"])
        except ValueError:
            num = None
        out = {
            "chapterId": ch["chapterId"], "numericId": None, "number": num,
            "volume": None, "label": ch["label"], "language": "en",
            "updatedAt": ch.get("updatedText"), "url": ch["url"],
            "listedPages": None, "imageCount": 0, "images": [],
        }
        if o.chapter_mode != "none":
            try:
                chtml = mk_fetch_text(ch["url"])
                urls = mk_parse_chapter_token_urls(chtml)
                imgs = mk_chapter_images(urls)
                out["images"] = imgs
                out["imageCount"] = len(imgs)
                out["listedPages"] = len(imgs) or None
                idxs = [i["index"] for i in imgs]
                if imgs and idxs != list(range(1, len(idxs) + 1)) and "IMAGE_SEQUENCE_GAP" not in flags:
                    flags.append("IMAGE_SEQUENCE_GAP")
                if not imgs and "CHAPTER_IMAGES_MISSING" not in flags:
                    flags.append("CHAPTER_IMAGES_MISSING")
            except Exception:
                if "CHAPTER_PAGE_FAILED" not in flags:
                    flags.append("CHAPTER_PAGE_FAILED")
        rec["chapters"].append(out)
    rec["chapterCount"] = total if o.chapter_mode == "none" else len(rec["chapters"])
    rec["chapterListTotal"] = total
    if o.validate_images:
        all_urls = [im["url"] for c in rec["chapters"] for im in c["images"]]
        if mk_any_image_unreachable(all_urls):
            flags.append("IMAGE_UNREACHABLE")
    return rec


def mk_fallback_record(card):
    return {"seriesId": card["numericId"], "titleId": card["numericId"],
            "numericId": card["numericId"], "slug": card["slug"],
            "url": card.get("url") or f"{MK_BASE}/manga/{card['slug']}.{card['numericId']}",
            "title": card.get("title"), "type": None, "publicationStatus": None,
            "contentRating": None, "year": None, "score": None, "rank": None, "follows": None,
            "author": None, "authors": [], "artists": [], "genres": [], "tags": [],
            "altTitles": [], "synopsis": None,
            "posterUrl": card.get("poster"), "posterMedium": card.get("poster"),
            "posterSmall": card.get("poster"), "bannerUrl": card.get("poster"),
            "bannerIsSeparate": False, "bannerNote": "NO_BANNER_ON_SITE",
            "status": ["SERIES_PAGE_FAILED"], "chapters": [], "chapterCount": 0,
            "chapterListTotal": 0}


# --------------------------------------------------------------------------- #
# ATSU (atsu.moe) — live-verified engine (curl/HTTP2 transport)
# --------------------------------------------------------------------------- #
AT_BASE = "https://atsu.moe"
AT_CDN = "https://cdn.atsu.moe"
AT_CURL = shutil.which("curl")


def _curl(args, timeout=40):
    p = subprocess.run([AT_CURL] + args, capture_output=True, timeout=timeout)
    return p.returncode, p.stdout


_AT_LIM = None  # Atsu rate limiter (run start par set)


def at_get(url, referer=None, retries=3):
    """curl (HTTP/2) se GET — text return. Fail par exception."""
    if not AT_CURL:
        raise RuntimeError(
            "curl binary nahi mila — atsu.moe HTTP/2 require karta hai, "
            "python urllib yahan 403 khata hai. curl install karo (Windows: "
            "System32 me inbuilt hai) ya browser console script use karo.")
    args = ["-s", "-A", UA, "--compressed", "--max-time", "30",
            "-w", "\n%{http_code}"]
    if referer:
        args += ["-H", f"Referer: {referer}"]
    args.append(url)
    last_err = None
    for attempt in range(retries):
        if _AT_LIM:
            _AT_LIM.wait()
        try:
            code_, out = _curl(args)
        except Exception as e:
            code_, out = -1, b""
            last_err = e
        if code_ == 0 and out:
            body, _, status = out.rpartition(b"\n")
            try:
                status = int(status.strip())
            except Exception:
                status = 0
            if status == 200:
                return body.decode("utf-8", errors="ignore")
            last_err = RuntimeError(f"HTTP {status} for {url}")
            if status in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise last_err
        last_err = RuntimeError(f"curl fail (rc={code_}) for {url}")
        if attempt < retries - 1:
            time.sleep(1.0 * (attempt + 1))
            continue
        raise last_err
    raise last_err


def at_get_json(url, referer=None):
    return json.loads(at_get(url, referer=referer))


def at_image_ok(url):
    """CDN image reachable? (Range GET via curl, HTTP/2)."""
    if not AT_CURL:
        return False
    try:
        code_, out = _curl([
            "-s", "-o", "/dev/null", "-w", "%{http_code}",
            "-A", UA, "-H", "Range: bytes=0-2047", "--max-time", "20", url,
        ], timeout=25)
        return out.decode().strip() in ("200", "206")
    except Exception:
        return False


def at_abs(path):
    """API relative path -> CDN absolute URL."""
    if not path:
        return None
    if path.startswith("http://") or path.startswith("https://"):
        return path
    if path.startswith("//"):
        return "https:" + path
    if path.startswith("/"):
        return AT_CDN + path
    return AT_CDN + "/" + path


def at_cdn_static(rel):
    """'posters/xxx.jpg' jaisa relative -> full CDN URL."""
    if not rel:
        return None
    if rel.startswith("http"):
        return rel
    return AT_CDN + "/static/" + rel.lstrip("/")


def at_iso(epoch_ms):
    if not epoch_ms:
        return None
    try:
        return datetime.fromtimestamp(epoch_ms / 1000.0, tz=timezone.utc).isoformat()
    except Exception:
        return None


def at_year(epoch_ms):
    if not epoch_ms:
        return None
    try:
        return datetime.fromtimestamp(epoch_ms / 1000.0, tz=timezone.utc).year
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# Explore / filters
# --------------------------------------------------------------------------- #
_AT_FILTERS = None


def at_filters():
    """availableFilters cache (genre name -> id mapping ke liye)."""
    global _AT_FILTERS
    if _AT_FILTERS is None:
        _AT_FILTERS = at_get_json(f"{AT_BASE}/api/explore/availableFilters")
    return _AT_FILTERS


def at_genre_ids(names):
    """'Adventure,Action' ya ids -> comma-joined ID string."""
    if not names:
        return ""
    parts = [p.strip() for p in str(names).split(",") if p.strip()]
    if not parts:
        return ""
    if all(p.isdigit() for p in parts):
        return ",".join(parts)
    by_name = {}
    for g in (at_filters().get("genres") or []):
        by_name[g.get("name", "").lower()] = str(g.get("id"))
    out = []
    for p in parts:
        if p.isdigit():
            out.append(p)
        elif p.lower() in by_name:
            out.append(by_name[p.lower()])
        else:
            print(f"  [atsu] genre '{p}' filters me nahi mila — skip", flush=True)
    return ",".join(out)


AT_STATUS_MAP = {"completed": "Completed", "ongoing": "Ongoing",
                 "hiatus": "Hiatus", "canceled": "Canceled"}
AT_PUB_MAP = {"Completed": "completed", "Ongoing": "ongoing",
              "Hiatus": "hiatus", "Canceled": "canceled"}


def at_crawl_cards(o):
    """rs/search/series saare pages crawl karke deduped cards do."""
    cards = {}
    order = []
    sort = getattr(o, "atsu_sort", None) or getattr(o, "sort", None) or "popular"
    st_raw = (getattr(o, "status", "all") or "all").lower()
    status_param = AT_STATUS_MAP.get(st_raw)  # all/updated -> omit
    types_param = str(getattr(o, "type", "") or "").replace(".", ",")
    if types_param.startswith(","):
        types_param = types_param.lstrip(",")
    genres_param = at_genre_ids(getattr(o, "genre", ""))

    page = 1
    while True:
        if o.pages and page > o.pages:
            break
        params = {"limit": "50", "page": str(page), "sort": sort,
                  "mediums": "Comic"}
        if getattr(o, "search", ""):
            params["q"] = o.search
        if genres_param:
            params["genres"] = genres_param
        if types_param:
            params["types"] = types_param
        if status_param:
            params["status"] = status_param
        if getattr(o, "max_chapters", 0):
            params["maxChapters"] = str(o.max_chapters)
        qs = "&".join(f"{k}={v}" for k, v in params.items())
        url = f"{AT_BASE}/api/rs/search/series?{qs}"
        try:
            d = at_get_json(url)
        except Exception as e:
            print(f"  [atsu crawl] page {page} fail: {e}", flush=True)
            break
        items = d.get("items") or []
        new = 0
        for it in items:
            code = it.get("id")
            if code and code not in cards:
                cards[code] = {
                    "code": code,
                    "title": it.get("title"),
                    "type": it.get("type"),
                    "statusRaw": it.get("status"),
                    "score": it.get("mbRating"),
                    "year": it.get("year"),
                    "poster": at_cdn_static(it.get("poster")),
                    "posterMedium": at_cdn_static(it.get("posterMedium")),
                    "posterSmall": at_cdn_static(it.get("posterSmall")),
                    "medium": it.get("medium"),
                }
                order.append(code)
                new += 1
        print(f"  [atsu crawl] page {page}: {len(items)} items, {new} naye (total {len(order)})",
              flush=True)
        if not items or new == 0:
            break
        page += 1
    return [cards[c] for c in order]


def at_dedupe_chapters(raw, scan_scores):
    """Ek number ke multiple scans -> ek best entry.

    Preference: official > scanlator score > zyada pageCount.
    scan_scores: scanlationMangaId -> (score, name)
    """
    by_num = {}
    for ch in raw or []:
        by_num.setdefault(ch.get("number"), []).append(ch)

    def pref(ch):
        score = scan_scores.get(ch.get("scanlationMangaId"), (0, ""))[0] or 0
        return (1 if ch.get("official") else 0, score, ch.get("pageCount") or 0)

    picked = []
    for num, group in by_num.items():
        picked.append(max(group, key=pref))
    picked.sort(key=lambda c: (c.get("number") if c.get("number") is not None else 0,
                               c.get("index") or 0))
    return picked


def at_chapter_images(code, chapter_id):
    """read/chapter API -> (images, cflags). listedPages API me nahi hota,
    isliye caller pageCount se compare karke IMAGE_COUNT_MISMATCH flag lagata hai."""
    d = at_get_json(f"{AT_BASE}/api/read/chapter?mangaId={code}&chapterId={chapter_id}",
                    referer=f"{AT_BASE}/read/{code}/{chapter_id}")
    pages = ((d or {}).get("readChapter") or {}).get("pages") or []
    pages = sorted(pages, key=lambda p: p.get("number", 0))
    images = []
    seq_ok = True
    for idx, p in enumerate(pages):
        if p.get("number") != idx:
            seq_ok = False
        images.append({
            "index": idx + 1,  # 1-based (duo schema convention)
            "url": at_abs(p.get("image")),
            "width": p.get("width"),
            "height": p.get("height"),
        })
    flags = []
    if not seq_ok:
        flags.append("IMAGE_SEQUENCE_GAP")
    if not images:
        flags.append("CHAPTER_IMAGES_MISSING")
    return images, flags


def at_build_title(o, card):
    code = card["code"]
    url = f"{AT_BASE}/manga/{code}"
    flags = []
    rec = {
        "seriesId": code, "titleId": code, "slug": code, "url": url,
        "title": card.get("title"), "type": card.get("type"),
        "publicationStatus": AT_PUB_MAP.get(card.get("statusRaw") or "",
                                            (card.get("statusRaw") or "").lower() or None),
        "contentRating": None, "year": card.get("year"), "score": card.get("score"),
        "rank": None, "follows": None, "views": None,
        "author": None, "authors": [], "artists": [],
        "genres": [], "genreIds": [], "tags": [], "tagIds": [],
        "altTitles": [], "synopsis": None,
        "posterUrl": card.get("poster"), "posterMedium": card.get("posterMedium"),
        "posterSmall": card.get("posterSmall"),
        "bannerUrl": None, "bannerIsSeparate": False,
        "bannerNote": "NO_BANNER_ON_SITE",
        "chapters": [], "chapterCount": 0, "status": flags,
        "chapterListTotal": 0,
    }
    try:
        page_d = at_get_json(f"{AT_BASE}/api/manga/page?id={code}")
        mp = page_d.get("mangaPage") or {}
        if not mp:
            raise RuntimeError("empty mangaPage")
    except Exception as e:
        flags.append("SERIES_PAGE_FAILED")
        if not rec["posterUrl"]:
            flags.append("MISSING_POSTER")
        print(f"  [atsu FAIL] series page {code}: {e}", flush=True)
        return rec

    if getattr(o,"catalog_pilot",False) and (mp.get("isAdult") or not pilot_match(o,[mp.get("title")],[g.get("name") for g in mp.get("genres",[])])): raise ValueError("source identity or rating mismatch")
    if mp.get("title"):
        rec["title"] = mp["title"]
    rec["type"] = mp.get("type") or rec["type"]
    rec["publicationStatus"] = AT_PUB_MAP.get(mp.get("status") or "",
                                              (mp.get("status") or "").lower() or None)
    rec["year"] = at_year(mp.get("released")) or rec["year"]
    if mp.get("avgRating") is not None:
        rec["score"] = round(float(mp["avgRating"]), 2)
    rec["views"] = mp.get("views")
    rec["contentRating"] = "adult" if mp.get("isAdult") else None
    authors = [a.get("name") for a in (mp.get("authors") or [])
               if a.get("type") == "Author" and a.get("name")]
    artists = [a.get("name") for a in (mp.get("authors") or [])
               if a.get("type") == "Artist" and a.get("name")]
    rec["authors"], rec["artists"] = authors, artists
    rec["author"] = ", ".join(authors) or ", ".join(artists) or None
    rec["genres"] = [g.get("name") for g in (mp.get("genres") or []) if g.get("name")]
    rec["genreIds"] = [str(g.get("id")) for g in (mp.get("genres") or []) if g.get("id")]
    rec["tags"] = [t.get("name") for t in (mp.get("tags") or []) if t.get("name")]
    rec["tagIds"] = [str(t.get("id")) for t in (mp.get("tags") or []) if t.get("id")]
    rec["synopsis"] = mp.get("synopsis") or None
    others = [n for n in (mp.get("otherNames") or []) if n and n != rec["title"]]
    rec["altTitles"] = others

    poster_d = mp.get("poster") or {}
    poster = at_cdn_static(poster_d.get("image")) or rec["posterUrl"]
    rec["posterUrl"] = poster
    rec["posterMedium"] = at_cdn_static(poster_d.get("mediumImage")) or rec["posterMedium"] or poster
    rec["posterSmall"] = at_cdn_static(poster_d.get("smallImage")) or rec["posterSmall"] or poster
    banner_d = mp.get("banner") or {}
    banner = at_cdn_static(banner_d.get("url")) if banner_d.get("url") else None
    if banner:
        rec["bannerUrl"] = banner
        rec["bannerIsSeparate"] = True
        rec["bannerNote"] = None
    else:
        rec["bannerUrl"] = poster
    if not poster:
        flags.append("MISSING_POSTER")
    elif getattr(o, "validate_posters", False) and not at_image_ok(poster):
        flags.append("POSTER_UNREACHABLE")

    if (mp.get("medium") or "").lower() == "novel":
        flags.append("NOVEL_UNSUPPORTED")
        rec["chapterCount"] = mp.get("totalChapterCount") or mp.get("distinctChapterCount") or 0
        rec["headerChapterCount"] = mp.get("totalChapterCount")
        return rec

    scan_scores = {s.get("id"): (s.get("score") or 0, s.get("name") or "")
                   for s in (mp.get("scanlators") or [])}
    try:
        all_d = at_get_json(f"{AT_BASE}/api/manga/allChapters?mangaId={code}")
        raw = all_d.get("chapters") or []
    except Exception:
        raw = mp.get("chapters") or []
        if raw:
            flags.append("CHAPTER_LIST_PARTIAL")
    rec["chapterListTotal"] = len(raw)
    rec["headerChapterCount"] = mp.get("totalChapterCount")
    chapters = at_dedupe_chapters(raw, scan_scores)
    if not chapters:
        flags.append("NO_CHAPTERS_ON_SITE")
    total = len(chapters)

    wanted = chapters
    if o.chapter_mode == "latest" and chapters:
        wanted = [chapters[-1]]
    elif o.chapter_mode == "none":
        wanted = []

    for ch in wanted:
        num = ch.get("number")
        try:
            num_f = float(num)
        except (TypeError, ValueError):
            num_f = None
        scan_name = scan_scores.get(ch.get("scanlationMangaId"), (0, ""))[1] or None
        out_ch = {
            "chapterId": ch.get("id"),
            "numericId": None,
            "number": num_f,
            "volume": None,
            "label": ch.get("title") or f"Chapter {num}",
            "language": "en",
            "updatedAt": at_iso(ch.get("createdAt")),
            "url": f"{AT_BASE}/read/{code}/{ch.get('id')}",
            "listedPages": ch.get("pageCount"),
            "imageCount": 0,
            "images": [],
            "scanId": ch.get("scanlationMangaId"),
            "scan": scan_name,
        }
        if o.chapter_mode != "none":
            try:
                images, cflags = at_chapter_images(code, ch["id"])
                out_ch["images"] = images
                out_ch["imageCount"] = len(images)
                if ch.get("pageCount") is not None and len(images) != ch["pageCount"]:
                    if "IMAGE_COUNT_MISMATCH" not in flags:
                        flags.append("IMAGE_COUNT_MISMATCH")
                for f in cflags:
                    if f not in flags:
                        flags.append(f)
            except Exception as e:
                if "CHAPTER_PAGE_FAILED" not in flags:
                    flags.append("CHAPTER_PAGE_FAILED")
                print(f"  [atsu FAIL] chapter {code}/{ch.get('id')}: {e}", flush=True)
        rec["chapters"].append(out_ch)

    rec["chapterCount"] = total if o.chapter_mode == "none" else len(rec["chapters"])
    if getattr(o, "validate_images", False):
        all_urls = [im["url"] for c in rec["chapters"] for im in c["images"] if im.get("url")]
        bad = False
        with ThreadPoolExecutor(max_workers=6) as ex:
            for ok in ex.map(at_image_ok, all_urls):
                if not ok:
                    bad = True
                    break
        if bad:
            flags.append("IMAGE_UNREACHABLE")
    return rec


def at_fallback_record(card):
    return {"seriesId": card["code"], "titleId": card["code"], "slug": card["code"],
            "url": f"{AT_BASE}/manga/{card['code']}",
            "title": card.get("title"), "type": card.get("type"),
            "publicationStatus": AT_PUB_MAP.get(card.get("statusRaw") or "", None),
            "contentRating": None, "year": card.get("year"), "score": card.get("score"),
            "rank": None, "follows": None, "views": None,
            "author": None, "authors": [], "artists": [],
            "genres": [], "genreIds": [], "tags": [], "tagIds": [],
            "altTitles": [], "synopsis": None,
            "posterUrl": card.get("poster"), "posterMedium": card.get("posterMedium"),
            "posterSmall": card.get("posterSmall"), "bannerUrl": None,
            "bannerIsSeparate": False, "bannerNote": "NO_BANNER_ON_SITE",
            "status": ["SERIES_PAGE_FAILED"], "chapters": [], "chapterCount": 0,
            "chapterListTotal": 0}


def at_card_from_url(u):
    import re as _re
    m = _re.search(r"atsu\.moe/manga/([A-Za-z0-9_-]+)", u or "")
    if not m:
        return None
    code = m.group(1)
    return {"code": code, "title": None, "type": None, "statusRaw": None,
            "score": None, "year": None, "poster": None, "posterMedium": None,
            "posterSmall": None, "medium": None}


def run_atsu(o, out_dir):
    global _AT_LIM
    _AT_LIM = RateLimiter(eff_delay_ms(o, "atsu"))
    t0 = time.time()
    single = at_card_from_url(getattr(o, "url", ""))
    if single:
        cards = [single]
        print(f"[atsu] single title from URL: {single['code']}", flush=True)
    else:
        print("[atsu] Explore crawl shuru (rs/search/series)...", flush=True)
        cards = at_crawl_cards(o)
    if o.limit_titles:
        cards = cards[:o.limit_titles]
    print(f"[atsu] {len(cards)} unique titles process honge", flush=True)
    records = [None] * len(cards)
    with ThreadPoolExecutor(max_workers=max(1, o.workers)) as ex:
        futs = {ex.submit(at_build_title, o, card): i for i, card in enumerate(cards)}
        done = 0
        for fut in as_completed(futs):
            i = futs[fut]
            try:
                records[i] = fut.result()
            except Exception as e:
                print(f"[atsu FAIL] title build {cards[i]['code']}: {e}", flush=True)
                records[i] = at_fallback_record(cards[i])
            done += 1
            if done % 10 == 0 or done == len(cards):
                print(f"[atsu titles] {done}/{len(cards)} done ({time.time()-t0:.0f}s)", flush=True)
    write_outputs(records, out_dir)
    return summarize(records, time.time() - t0)


# --------------------------------------------------------------------------- #
# Shared outputs (dono sites ka ek hi schema/CSV layout)
# --------------------------------------------------------------------------- #
def write_outputs(records, out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "titles.json").write_text(json.dumps(records, indent=1, ensure_ascii=False), encoding="utf-8")
    with open(out / "titles.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["seriesId", "slug", "title", "type", "status", "score", "author",
                    "genres", "posterUrl", "bannerUrl", "chapterCount", "flags"])
        for r in records:
            w.writerow([r["seriesId"], r["slug"], r["title"], r["type"],
                        r["publicationStatus"], r["score"], r["author"],
                        "|".join(r["genres"]), r["posterUrl"], r["bannerUrl"],
                        r["chapterCount"], "|".join(r["status"])])
    with open(out / "chapters.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["seriesId", "slug", "chapterId", "numericId", "number", "volume",
                    "label", "language", "listedPages", "imageCount", "url"])
        for r in records:
            for ch in r["chapters"]:
                w.writerow([r["seriesId"], r["slug"], ch["chapterId"], ch["numericId"],
                            ch["number"], ch["volume"], ch["label"], ch["language"],
                            ch["listedPages"], ch["imageCount"], ch["url"]])
    with open(out / "chapter_images.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["seriesId", "slug", "chapterId", "pageIndex", "url"])
        for r in records:
            for ch in r["chapters"]:
                for im in ch["images"]:
                    w.writerow([r["seriesId"], r["slug"], ch["chapterId"], im["index"], im["url"]])
    print(f"[done] {len(records)} titles -> {out}", flush=True)


# --------------------------------------------------------------------------- #
# Site runners
# --------------------------------------------------------------------------- #
def eff_delay_ms(o, site):
    if o.delay_ms is not None:
        return o.delay_ms
    return {"mangakatana": 150, "atsu": 100}.get(site, 0)


def run_fanfox(o, out_dir):
    global _FF_LIM
    _FF_LIM = RateLimiter(eff_delay_ms(o, "fanfox"))
    t0 = time.time()
    cards = ff_crawl_cards(o)
    print(f"[fanfox] total unique titles: {len(cards)}", flush=True)
    if o.limit_titles:
        cards = cards[:o.limit_titles]
        print(f"[fanfox] limit-titles={o.limit_titles} -> {len(cards)} titles process honge", flush=True)
    records = [None] * len(cards)
    with ThreadPoolExecutor(max_workers=max(1, o.workers)) as ex:
        futs = {ex.submit(ff_build_title, card, o): i for i, card in enumerate(cards)}
        done = 0
        for fut in as_completed(futs):
            i = futs[fut]
            try:
                records[i] = fut.result()
            except Exception as e:
                print(f"[fanfox FAIL] title build {cards[i]['slug']}: {e}", flush=True)
                records[i] = ff_fallback_record(cards[i])
            done += 1
            if done % 10 == 0 or done == len(cards):
                print(f"[fanfox titles] {done}/{len(cards)} done ({time.time()-t0:.0f}s)", flush=True)
    write_outputs(records, out_dir)
    return summarize(records, time.time() - t0)


def run_mangakatana(o, out_dir):
    global _MK_LIM
    _MK_LIM = RateLimiter(eff_delay_ms(o, "mangakatana"))
    t0 = time.time()
    print("[mangakatana] Listing crawl shuru...", flush=True)
    cards = mk_crawl_cards(o)
    if o.limit_titles > 0:
        cards = cards[:o.limit_titles]
    print(f"[mangakatana] {len(cards)} unique titles mile", flush=True)
    records = [None] * len(cards)
    with ThreadPoolExecutor(max_workers=max(1, o.workers)) as ex:
        futs = {ex.submit(mk_build_title, o, card): i for i, card in enumerate(cards)}
        done = 0
        for fut in as_completed(futs):
            i = futs[fut]
            try:
                records[i] = fut.result()
            except Exception as e:
                print(f"[mangakatana FAIL] title build {cards[i]['slug']}: {e}", flush=True)
                records[i] = mk_fallback_record(cards[i])
            done += 1
            if done % 10 == 0 or done == len(cards):
                print(f"[mangakatana titles] {done}/{len(cards)} done ({time.time()-t0:.0f}s)", flush=True)
    write_outputs(records, out_dir)
    return summarize(records, time.time() - t0)


def summarize(records, elapsed):
    flag_counts = {}
    n_ch = n_img = clean = 0
    for r in records:
        n_ch += len(r["chapters"])
        n_img += sum(len(c["images"]) for c in r["chapters"])
        if not r["status"]:
            clean += 1
        for f in r["status"]:
            flag_counts[f] = flag_counts.get(f, 0) + 1
    return {"titles": len(records), "chapters": n_ch, "images": n_img,
            "clean": clean, "flags": flag_counts, "elapsed": elapsed}


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def pilot_match(options, names, genres):
    if not getattr(options, "catalog_pilot", False):
        return True
    if any(re.search(r"\b(adult|mature|smut|hentai|erotica|ecchi)\b", g or "", re.I)
           for g in genres or []):
        return False
    def key(s):
        return "".join(c for c in (s or "").casefold() if c.isalnum())
    return any(key(n) in options.checked_names for n in names)


def catalog_pilot(o):
    """Small, fixed, non-publishing source check for titles already in verified Main."""
    import sqlite3
    root = Path(__file__).resolve().parent / "catalog-pipeline"
    sys.path.insert(0,str(root/"scripts/tools"))
    from reading_priority import read_priority, excluded
    from complete_volumes import audit_volumes
    from main_quality import audit_snapshot
    global _FF_LIM, _MK_LIM, _AT_LIM
    _FF_LIM = _MK_LIM = _AT_LIM = RateLimiter(550)
    o.chapter_mode = "latest"
    dest = root/"output"/"source_pilot"/datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    dest.mkdir(parents=True,exist_ok=False)
    def readonly(path):
        conn=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=10)
        conn.row_factory=sqlite3.Row
        return conn
    main_db=readonly(root/"output/main_verified.db")
    main_db.execute("BEGIN")
    audit_snapshot(main_db)
    audit_volumes(main_db)
    safe = {}
    blocked = set(read_priority()["blocked"])
    for r in main_db.execute("""SELECT t.manga_id,t.title,t.title_en,t.title_romaji,t.title_native,
        m.mal_id,m.anilist_id FROM titles t JOIN mappings m USING(manga_id)
        JOIN verified v USING(manga_id) WHERE v.checked_at>?""", (time.time()-86400,)):
        if r["manga_id"] not in blocked and not excluded(dict(r),r[1:5]):
            safe[r["mal_id"]]=dict(r)
    main_db.close()
    atsu = readonly(root/"data/atsu.db")
    queue = readonly(root/"output/provider_queue.db")
    planned=[]
    if 51 in safe:
        planned.append(("fanfox",51,{"slug":"slam_dunk"}))
    if 1224 in safe:
        card=queue.execute("""SELECT sid FROM queue WHERE mid='mal_1224' AND site='MangaKatana'
                            AND state='verified' AND sid='3-gatsu-no-lion.588'""").fetchone()
        if card:
            slug,nid=card[0].rsplit(".",1)
            planned.append(("mangakatana",1224,{"slug":slug,"numericId":nid}))
    for mal in (104,51,1224):
        if mal not in safe:
            continue
        rows=atsu.execute("""SELECT id FROM manga WHERE is_adult=0 AND mal_id=? AND anilist_id=?
                           AND lower(title)=lower(?)""",(mal,safe[mal]["anilist_id"],safe[mal]["title"])).fetchall()
        if len(rows)==1 and re.fullmatch('[A-Za-z0-9_-]+',rows[0][0]):
            planned.append(("atsu",mal,at_card_from_url(AT_BASE+"/manga/"+rows[0][0])))
            break
    atsu.close()
    queue.close()
    report={}
    for site,mal,card in planned:
        title=safe[mal]
        o.checked_names={"".join(c for c in (title[k] or "").casefold() if c.isalnum())
                         for k in ("title","title_en","title_romaji","title_native")} - {""}
        if mal==1224:
            o.checked_names.update({"3gatsunolion","sangatsunolion"})
        try:
            if site=="fanfox":
                record=ff_build_title(card,o)
            elif site=="mangakatana":
                record=mk_build_title(o,card)
            else:
                record=at_build_title(o,card)
            record["candidateMalId"]=mal
            write_outputs([record],dest/site)
            report[site]={"candidate":mal,"listed":record.get("chapterListTotal"),
                          "chapters":len(record["chapters"]),
                          "page_urls":sum(len(c["images"]) for c in record["chapters"]),
                          "flags":record["status"]}
        except Exception as exc:
            report[site]={"candidate":mal,"error":type(exc).__name__}
        print(site,report[site],flush=True)
    (dest/"report.json").write_text(json.dumps(report,indent=2),encoding="utf8")
    print("Pilot",dest.name)
    return 0 if any(r.get("page_urls") for r in report.values()) else 1


def main():
    ap = argparse.ArgumentParser(description="FanFox + MangaKatana + Atsu — ek script, teen verified sites (stdlib; Atsu ke liye curl)")
    ap.add_argument("--sites", default="fanfox,mangakatana,atsu",
                    help="comma list: fanfox, mangakatana, atsu (default: teeno)")
    ap.add_argument("--chapter-mode", choices=["all", "latest", "none"], default="all")
    ap.add_argument("--limit-titles", type=int, default=0, help="per-site title cap (0 = unlimited)")
    ap.add_argument("--pages", type=int, default=0, help="listing pages cap (0 = unlimited)")
    ap.add_argument("--genre", default="", help="sirf ye genre (dono sites par)")
    ap.add_argument("--status", default="all", choices=["all", "completed", "ongoing", "updated"],
                    help="FanFox only")
    ap.add_argument("--sort", default="popularity", choices=["popularity", "az", "rating", "latest", "news"],
                    help="FanFox only")
    ap.add_argument("--url", default="", help="FanFox custom directory URL ya Atsu series URL (atsu.moe/manga/<code>)")
    ap.add_argument("--type", default="", help="Atsu types filter: Manga,Manhwa,Manhua (dot-separated bhi chalega)")
    ap.add_argument("--atsu-sort", default="popular",
                    choices=["popular", "trending", "topRated", "recentlyAdded", "released"],
                    help="Atsu explore sort (default popular)")
    ap.add_argument("--start-page", type=int, default=1, help="FanFox custom URL start page")
    ap.add_argument("--workers", type=int, default=4, help="parallel title workers")
    ap.add_argument("--delay-ms", type=int, default=None,
                    help="requests ke beech min gap ms (default: FanFox 0, MangaKatana 150, Atsu 100)")
    ap.add_argument("--validate-images", action="store_true", help="har image HTTP-check (slow)")
    ap.add_argument("--validate-posters", action="store_true", help="poster HTTP-check (MangaKatana)")
    ap.add_argument("--out-root", default=str(Path.cwd() / "duo_output"), help="output root dir")
    ap.add_argument("--force", action="store_true", help="existing output overwrite karo (warna skip)")
    ap.add_argument("--catalog-pilot",action="store_true",help="Check only selected Main titles in isolated staging")
    ap.add_argument("--metadata-only", action="store_true", help="In-memory staging inventory, no chapter or image downloads")
    ap.add_argument("--offline", action="store_true", help="Use saved Atsu records only, without network access")
    ap.add_argument("--stream-jsonl", action="store_true", help="Emit staging records to stdout instead of summary only")
    o = ap.parse_args()
    if o.metadata_only or o.offline or o.stream_jsonl:
        if o.catalog_pilot or o.url or o.validate_images or o.validate_posters or o.force:
            ap.error("metadata inventory cannot run with pilot, custom URLs, image checks or force")
        if min(o.limit_titles, o.pages) < 0 or o.start_page < 1:
            ap.error("invalid metadata limits")
        sys.path.insert(0, str(Path(__file__).resolve().parent / "catalog-pipeline/scripts/tools"))
        import trio_metadata
        return trio_metadata.run(sys.modules[__name__], o)
    if o.catalog_pilot: return catalog_pilot(o)

    sites = [s.strip().lower() for s in o.sites.split(",") if s.strip()]
    if "atsu" in sites and not AT_CURL:
        print("⚠️ 'atsu' site ke liye curl binary chahiye (HTTP/2) — bina curl ke atsu fail hoga; "
              "FanFox/MangaKatana normal chalenge.", flush=True)
    valid = {"fanfox": run_fanfox, "mangakatana": run_mangakatana, "atsu": run_atsu}
    bad = [s for s in sites if s not in valid]
    if bad:
        print(f"unknown site(s): {', '.join(bad)} — valid: fanfox, mangakatana, atsu", flush=True)
        return 2

    print("=== FANFOX + MANGAKATANA + ATSU (verified trio) ===")
    print(f"sites={sites} chapter-mode={o.chapter_mode} limit-titles={o.limit_titles or 'unlimited'} "
          f"pages={o.pages or 'unlimited'} genre={o.genre or 'all'} workers={o.workers} "
          f"delay-ms={o.delay_ms if o.delay_ms is not None else 'site-default'}", flush=True)
    if o.chapter_mode == "all" and o.limit_titles == 0 and o.pages == 0 and not o.url:
        print("⚠️  FULL LIBRARY mode: dono sites ke saare titles + saare chapters crawl honge.")
        print("    FanFox saari genres crawl karta hai — ye ghanto lag sakta hai.", flush=True)

    results = {}
    all_ok = True
    for site in sites:
        out_dir = Path(o.out_root) / site
        existing = out_dir / "titles.json"
        if existing.is_file() and not o.force:
            print(f"\n>>> [{site}] SKIP — pehle se output hai: {existing} (--force se overwrite karo)", flush=True)
            results[site] = {"skipped": True}
            continue
        print(f"\n>>> [{site}] start ({time.strftime('%H:%M:%S')}) -> {out_dir}", flush=True)
        try:
            stats = valid[site](o, out_dir)
            results[site] = stats
            print(f"<<< [{site}] OK — {stats['titles']} titles, {stats['chapters']} chapters, "
                  f"{stats['images']} images, clean={stats['clean']}, flags={stats['flags'] or 'NONE'}, "
                  f"{stats['elapsed']:.0f}s", flush=True)
        except Exception as e:
            import traceback
            traceback.print_exc()
            print(f"<<< [{site}] FAIL: {e}", flush=True)
            results[site] = {"error": str(e)}
            all_ok = False

    print("\n=== SUMMARY ===")
    for site in sites:
        r = results.get(site, {})
        if r.get("skipped"):
            print(f"  {site:<14} SKIPPED (purana output maujood)")
        elif r.get("error"):
            print(f"  {site:<14} FAIL — {r['error'][:120]}")
        else:
            print(f"  {site:<14} OK ✓  {r['titles']} titles · {r['chapters']} chapters · "
                  f"{r['images']} images · clean {r['clean']}/{r['titles']} · {r['elapsed']:.0f}s")
            print(f"  {'':<14} -> {Path(o.out_root) / site}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())

