#!/usr/bin/env python3
"""
UNIFIED MANGA CATALOG — Architecture v2 Enricher
Adds strict Franchise/Subpart separation, Volume grouping, canonical chapter count
normalization (fixes 10x multi-language upload inflation!), and strict readiness tiering:
  - GOLD_READY       (IDs + Poster + Real Wide Banner + Ch 1->End >=90% + Pages >=80%)
  - SILVER_COMPLETE  (IDs + Poster + Ch 1->End >=90%, missing banner or partial images)
  - PARTIAL_GAPS     (Has chapters, but missing Ch 1, <90% coverage, or promo/empty-only)
  - METADATA_ONLY    (Clean metadata/poster/IDs, awaiting full chapters)

Creates/refreshes tables inside catalog_master.db:
  - franchises
  - franchise_members
  - volumes
  - chapter_completeness
"""

import collections
import json
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import config  # noqa: E402

CATALOG_DB = config.CATALOG_DB
KUROIRU_DB = config.KUROIRU_DB

V2_SCHEMA = """
DROP TABLE IF EXISTS franchises;
DROP TABLE IF EXISTS franchise_members;
DROP TABLE IF EXISTS volumes;
DROP TABLE IF EXISTS chapter_completeness;

CREATE TABLE franchises (
    franchise_id TEXT PRIMARY KEY,
    root_manga_id TEXT NOT NULL,
    title TEXT NOT NULL,
    member_count INTEGER DEFAULT 0,
    official_count INTEGER DEFAULT 0,
    spinoff_count INTEGER DEFAULT 0,
    doujinshi_count INTEGER DEFAULT 0,
    total_readable_chapters INTEGER DEFAULT 0
);

CREATE TABLE franchise_members (
    franchise_id TEXT NOT NULL,
    manga_id TEXT NOT NULL,
    role TEXT NOT NULL,          -- main|prequel|sequel|spin_off|colored|one_shot|light_novel|anthology|doujinshi
    is_official INTEGER DEFAULT 1,
    reading_order INTEGER DEFAULT 50,
    PRIMARY KEY (franchise_id, manga_id)
);

CREATE INDEX idx_fm_manga ON franchise_members(manga_id);
CREATE INDEX idx_fm_fran ON franchise_members(franchise_id, is_official DESC, reading_order ASC);

CREATE TABLE volumes (
    manga_id TEXT NOT NULL,
    volume TEXT NOT NULL,
    vol_sort REAL DEFAULT 999999,
    chapter_count INTEGER DEFAULT 0,
    readable_count INTEGER DEFAULT 0,
    first_ch REAL,
    last_ch REAL,
    pages_total INTEGER DEFAULT 0,
    PRIMARY KEY (manga_id, volume)
);

CREATE INDEX idx_vol_manga ON volumes(manga_id, vol_sort ASC);

CREATE TABLE chapter_completeness (
    manga_id TEXT PRIMARY KEY,
    canonical_expected INTEGER DEFAULT 0,
    inflated_reported INTEGER DEFAULT 0,
    saved_chapters INTEGER DEFAULT 0,
    unique_numbered_chapters INTEGER DEFAULT 0,
    readable_chapters INTEGER DEFAULT 0,
    promo_or_empty_chapters INTEGER DEFAULT 0,
    min_ch REAL,
    max_ch REAL,
    starts_at_one INTEGER DEFAULT 0,
    gap_count INTEGER DEFAULT 0,
    coverage_pct REAL DEFAULT 0,
    pages_coverage_pct REAL DEFAULT 0,
    volume_count INTEGER DEFAULT 0,
    has_poster INTEGER DEFAULT 0,
    has_ids INTEGER DEFAULT 0,
    has_real_wide_banner INTEGER DEFAULT 0,
    catalog_tier TEXT NOT NULL,
    publish_ready INTEGER DEFAULT 0,
    tier_reason TEXT DEFAULT ''
);

CREATE INDEX idx_cc_tier ON chapter_completeness(catalog_tier);
CREATE INDEX idx_cc_pub ON chapter_completeness(publish_ready);
"""

# Words that are too generic to act as a standalone franchise root
STOP_ROOTS = {
    "the", "my", "love", "life", "world", "story", "legend", "hero", "black", "white",
    "red", "blue", "dark", "star", "dragon", "devil", "angel", "demon", "king", "queen",
    "prince", "princess", "school", "high", "magic", "sword", "blade", "shadow", "soul",
    "death", "dream", "time", "zero", "one", "two", "new", "lost", "secret", "sweet",
    "happy", "first", "last", "summer", "winter", "spring", "autumn", "night", "day",
    "girl", "boy", "man", "woman", "cat", "dog", "ghost", "blood", "fire", "ice",
    "monster", "hunter", "knight", "master", "doctor", "saint", "witch", "god", "flower",
    "rose", "moon", "sun", "sky", "sea", "city", "house", "room", "gate", "tower",
    "crown", "heart", "eyes", "kiss", "smile", "secret", "broken", "fallen", "rising",
    "reborn", "return", "revenge", "battle", "war", "saga", "chronicles", "tales",
    "record", "records", "diary", "memories", "project", "code", "game", "quest",
    "online", "academy", "club", "team", "corps", "force", "guard", "order",
    "kuro", "shiro", "aka", "ao", "shin", "neo", "super", "ultra", "hyper", "mini",
    "alice", "maria", "sakura", "yuki", "akira", "ren", "kai", "rei", "yuri", "hana",
}

DOUJIN_RE = re.compile(r"\(\s*(?:doujinshi|dj|fan\s*comic)\s*\)|\bdoujinshi\b|\bdj\s*[-–:]", re.I)
COLORED_RE = re.compile(r"\(\s*(?:official\s+)?(?:digital\s+)?color(?:ed)?\s*\)|\bfull\s+color\b", re.I)
ANTHOLOGY_RE = re.compile(r"\banthology\b|\bofficial\s+comic\s+anthology\b", re.I)
BONUS_RE = re.compile(r"\b(?:bonus\s+manga|omake|one[- ]?shot|prototype|pilot|extra\s+chapter|special\s+chapter|crossover|x\s+[a-z])\b", re.I)
SEQUEL_RE = re.compile(r"\b(?:modulo|ragnarok|shippuden|next\s+generations?|sequel|part\s*[2-9]|season\s*[2-9]|act\s*[2-9]|vol\.?\s*2|after\s+story|re:)\b", re.I)
PREQUEL_RE = re.compile(r"(?:\b0\b|\bzero\b|\bprequel\b|\bbefore\b|\bprologue\b|\bgai?den\b|\borigins?\b|\bbeginning\b)", re.I)


def parse_ch_num(s):
    if s is None:
        return None
    m = re.match(r"^\s*(\d+(?:\.\d+)?)", str(s))
    return float(m.group(1)) if m else None


def parse_vol_sort(s):
    if not s or s == "No Vol":
        return 999999.0
    m = re.match(r"^\s*(\d+(?:\.\d+)?)", str(s))
    return float(m.group(1)) if m else 999998.0


def slugify_root(s: str) -> str:
    s = re.sub(r"\([^)]*\)", " ", (s or "").lower())
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return s


def classify_role(title: str, mtype: str, root_title: str, is_root: bool) -> tuple[str, int, int]:
    """Return (role, is_official, reading_order)."""
    if is_root:
        return ("main", 1, 10)
    t_low = (title or "").lower()
    mt = (mtype or "").lower()
    if DOUJIN_RE.search(t_low):
        return ("doujinshi", 0, 95)
    if "novel" in mt or "(novel)" in t_low or "(light novel)" in t_low:
        return ("light_novel", 1, 70)
    if COLORED_RE.search(t_low):
        return ("colored", 1, 35)
    if ANTHOLOGY_RE.search(t_low):
        return ("anthology", 1, 80)
    if "one-shot" in mt or "oneshot" in mt or BONUS_RE.search(t_low):
        return ("one_shot", 1, 55)
    # Remove root prefix to inspect ONLY the suffix modifier
    suffix = t_low
    rt_low = (root_title or "").lower()
    if suffix.startswith(rt_low):
        suffix = suffix[len(rt_low):]
    if PREQUEL_RE.search(suffix):
        return ("prequel", 1, 5)
    if SEQUEL_RE.search(suffix):
        return ("sequel", 1, 20)
    return ("spin_off", 1, 40)


def load_canonical_anilist_totals(kuroiru_db: Path):
    """Fetch clean AniList/Kuroiru canonical chapter counts (non-inflated) when available."""
    clean = {}
    if not kuroiru_db or not kuroiru_db.exists():
        return clean
    try:
        kc = sqlite3.connect(f"file:{kuroiru_db.as_posix()}?mode=ro", uri=True, timeout=5)
        for mid, tc, tv, src_status in kc.execute(
            "SELECT id, total_chapters, total_volumes, status FROM manga WHERE id IN (SELECT manga_id FROM site_mappings WHERE source='kuroiru')"
        ):
            # Ignore clearly inflated (>2500 for single manga unless One Piece/Hajime/etc.)
            if tc and 0 < tc <= 2500:
                clean[mid] = (int(tc), int(tv or 0))
        kc.close()
    except Exception as exc:
        print(f"Warn: could not read clean canonical counts: {exc}")
    return clean


def enrich_catalog(catalog_db: Path = CATALOG_DB, kuroiru_db: Path = KUROIRU_DB):
    t0 = time.monotonic()
    print(f"[v2] Opening {catalog_db} ...")
    con = sqlite3.connect(str(catalog_db), timeout=60)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=MEMORY")
    con.execute("PRAGMA synchronous=NORMAL")

    print("[v2 1/4] Creating v2 schema tables (franchises, franchise_members, volumes, chapter_completeness) ...")
    con.executescript(V2_SCHEMA)

    clean_al = load_canonical_anilist_totals(kuroiru_db)
    print(f"         Loaded {len(clean_al):,} clean canonical AniList/Kuroiru chapter targets")

    # Load titles + mapping IDs
    titles = {}
    for r in con.execute("""
        SELECT t.manga_id, t.title, t.title_romaji, t.type, t.status, t.year,
               t.source_count, t.score, t.total_volumes, t.total_chapters,
               t.saved_chapters, t.chapters_with_images, t.saved_image_urls,
               t.has_real_wide_banner, t.primary_poster,
               m.mal_id, m.anilist_id, m.mangadex_id, m.kitsu_id, m.comick_id,
               m.mangabaka_id, m.mangadot_id, m.aniworks_id
        FROM titles t
        LEFT JOIN mappings m ON m.manga_id = t.manga_id
    """):
        titles[r["manga_id"]] = dict(r)
    print(f"         Loaded {len(titles):,} titles")

    # Step 2: Volume grouping + Chapter Completeness Gate
    print("[v2 2/4] Computing Volume structures & strict Chapter Completeness tiers ...")
    vol_agg = collections.defaultdict(lambda: {"cnt": 0, "read": 0, "first": None, "last": None, "pages": 0})
    ch_agg = collections.defaultdict(lambda: {
        "saved": 0, "nums": set(), "readable_nums": set(),
        "promo_or_empty": 0, "pages_ch": 0, "min_ch": None, "max_ch": None,
    })

    for mid, vol, chn, pages, has_img, img_cnt in con.execute(
        "SELECT manga_id, volume, chapter_number, pages, has_images, image_count FROM chapters"
    ):
        vkey = vol if (vol and str(vol).strip()) else "No Vol"
        cnum = parse_ch_num(chn)
        ic = int(img_cnt or 0)
        pg = max(int(pages or 0), ic)
        is_readable = 1 if (has_img and ic >= 3) or (not has_img and int(pages or 0) >= 3) else 0
        # Flag 0-page external links or 1-2 page promo/credits cards separately
        is_promo_or_empty = 1 if (ic <= 2 and int(pages or 0) <= 2) else 0

        ca = ch_agg[mid]
        ca["saved"] += 1
        if is_promo_or_empty:
            ca["promo_or_empty"] += 1
        if ic >= 3:
            ca["pages_ch"] += 1
        if cnum is not None:
            ca["nums"].add(cnum)
            if is_readable:
                ca["readable_nums"].add(cnum)
            if ca["min_ch"] is None or cnum < ca["min_ch"]:
                ca["min_ch"] = cnum
            if ca["max_ch"] is None or cnum > ca["max_ch"]:
                ca["max_ch"] = cnum

        va = vol_agg[(mid, vkey)]
        va["cnt"] += 1
        if is_readable:
            va["read"] += 1
        va["pages"] += pg
        if cnum is not None:
            if va["first"] is None or cnum < va["first"]:
                va["first"] = cnum
            if va["last"] is None or cnum > va["last"]:
                va["last"] = cnum

    vol_rows = [
        (mid, vkey, parse_vol_sort(vkey), v["cnt"], v["read"], v["first"], v["last"], v["pages"])
        for (mid, vkey), v in vol_agg.items()
    ]
    con.executemany("INSERT INTO volumes VALUES (?,?,?,?,?,?,?,?)", vol_rows)
    vol_cnt_by_manga = collections.Counter()
    for (vm, vk) in vol_agg:
        if vk != "No Vol":
            vol_cnt_by_manga[vm] += 1

    tier_counts = collections.Counter()
    cc_rows = []
    readable_by_manga = {}
    for mid, t in titles.items():
        has_poster = 1 if (t["primary_poster"] or "").startswith("https://") else 0
        has_ids = 1 if (t["mal_id"] or t["anilist_id"] or t["mangadex_id"] or t["kitsu_id"] or t["comick_id"] or t["mangabaka_id"] or str(mid).startswith(("wt_", "mdot_", "aw_"))) else 0
        has_wb = int(t["has_real_wide_banner"] or 0)
        inflated = int(t["total_chapters"] or 0)
        rep_vol = int(t["total_volumes"] or 0)
        status_low = (t["status"] or "").lower()

        ca = ch_agg.get(mid)
        if not ca:
            tier_counts["METADATA_ONLY"] += 1
            cc_rows.append((
                mid, clean_al.get(mid, (0, 0))[0], inflated, 0, 0, 0, 0,
                None, None, 0, 0, 0.0, 0.0, 0, has_poster, has_ids, has_wb,
                "METADATA_ONLY", 0, "no_saved_chapters",
            ))
            readable_by_manga[mid] = 0
            continue

        saved = ca["saved"]
        uniq_nums = sorted(ca["nums"])
        int_nums = sorted({int(x) for x in uniq_nums if x >= 0})
        read_cnt = len(ca["readable_nums"])
        readable_by_manga[mid] = read_cnt
        min_ch = ca["min_ch"]
        max_ch = ca["max_ch"]
        starts_at_one = 1 if (min_ch is not None and min_ch <= 1.0) else 0

        # Canonical expected chapter count (fixes 10x multi-language upload inflation!)
        if mid in clean_al and clean_al[mid][0] > 0:
            expected = max(clean_al[mid][0], int(max_ch) if max_ch is not None else 0)
        elif max_ch is not None and max_ch > 0:
            # Ongoing or no clean AniList count: trust max_ch if inflated is suspiciously > 2.2x
            if inflated > max(20, max_ch * 2.2) or status_low in ("releasing", "ongoing", "unknown", ""):
                expected = int(max_ch)
            else:
                expected = max(int(max_ch), inflated)
        else:
            expected = max(len(uniq_nums), 0)

        # Coverage computed over unique integer chapters >= 1 (0/prologue counts toward starts_at_one)
        pos_ints = [n for n in int_nums if n >= 1]
        if expected > 0 and pos_ints:
            cov_pct = min(100.0, (len(pos_ints) / expected) * 100.0)
            gap_count = max(0, int(max_ch or 0) - len(pos_ints))
        elif min_ch is not None and min_ch <= 1.0 and len(uniq_nums) >= 1:
            cov_pct = 100.0
            gap_count = 0
        else:
            cov_pct = 0.0
            gap_count = 0

        pages_cov_pct = min(100.0, (ca["pages_ch"] / max(1, saved)) * 100.0)
        vol_cnt = vol_cnt_by_manga.get(mid, 0)
        # If there are chapters with NO readable pages (>2p) AND external-only links
        has_real_readable = read_cnt >= 1

        # STRICT TIERING (Option A: publish_ready = GOLD_READY or SILVER_COMPLETE)
        reasons = []
        if not has_ids:
            reasons.append("missing_ids")
        if not has_poster:
            reasons.append("missing_poster")
        if not starts_at_one:
            reasons.append(f"starts_at_ch_{min_ch}")
        if cov_pct < 90.0:
            reasons.append(f"coverage_{cov_pct:.1f}pct")
        if not has_real_readable:
            reasons.append("no_full_page_chapters")

        if has_ids and has_poster and starts_at_one and cov_pct >= 90.0 and has_wb and pages_cov_pct >= 80.0 and has_real_readable:
            tier = "GOLD_READY"
            pub = 1
            reason = "complete_verified_with_banner_and_images"
        elif has_ids and has_poster and starts_at_one and cov_pct >= 90.0 and (len(uniq_nums) >= 1):
            tier = "SILVER_COMPLETE"
            pub = 1
            reason = "complete_ch1_to_end" + ("" if has_wb else "_no_wide_banner") + ("" if pages_cov_pct >= 80 else "_partial_saved_imgs")
        else:
            tier = "PARTIAL_GAPS"
            pub = 0
            reason = ",".join(reasons) or "incomplete_sequence"

        tier_counts[tier] += 1
        cc_rows.append((
            mid, expected, inflated, saved, len(uniq_nums), read_cnt, ca["promo_or_empty"],
            min_ch, max_ch, starts_at_one, gap_count, round(cov_pct, 2), round(pages_cov_pct, 2),
            vol_cnt, has_poster, has_ids, has_wb, tier, pub, reason,
        ))

    con.executemany("INSERT INTO chapter_completeness VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", cc_rows)
    print(f"         Volumes={len(vol_rows):,} | Tiers={dict(tier_counts)}")

    # Step 3: Strict Franchise & Subpart Linker (zero chapter mixing, zero false merges!)
    print("[v2 3/4] Grouping Franchise families & subparts (Main / Prequel / Sequel / Spin-off / Colored / LN / Doujinshi) ...")
    # Build candidate root map: only official Manga/Manhwa/Manhua titles with clean slug
    slug_to_root = {}
    root_candidates = []
    for mid, t in titles.items():
        if (t["type"] or "") in ("Light Novel", "One-Shot"):
            continue
        if DOUJIN_RE.search(t["title"] or ""):
            continue
        if COLORED_RE.search(t["title"] or "") or ANTHOLOGY_RE.search(t["title"] or ""):
            continue
        sl = slugify_root(t["title"])
        words = sl.split()
        if not sl or len(sl) < 4:
            continue
        if len(words) == 1 and (sl in STOP_ROOTS or len(sl) < 5):
            continue
        if len(words) == 2 and all(w in STOP_ROOTS for w in words):
            continue
        # Rank potential main-series root by source_count, has_mal, saved_chapters, score, shortest title
        rank = (
            int(t["source_count"] or 0),
            1 if t["mal_id"] else 0,
            1 if t["anilist_id"] else 0,
            int(t["has_real_wide_banner"] or 0),
            int(t["score"] or 0),
            -len(t["title"] or ""),
        )
        root_candidates.append((rank, sl, mid, t["title"]))

    # Keep best root per exact slug
    root_candidates.sort(key=lambda x: x[0], reverse=True)
    for rank, sl, mid, ttl in root_candidates:
        if sl not in slug_to_root:
            slug_to_root[sl] = (mid, ttl, rank)

    # Index roots by first word (and first 2 words) for super-fast boundary-safe matching!
    by_first_word = collections.defaultdict(list)
    for sl, info in slug_to_root.items():
        fw = sl.split()[0]
        by_first_word[fw].append((sl, info[0], info[1]))
    # Sort longest root first inside each bucket so "solo leveling ragnarok" matches before shorter roots if exact
    for fw in by_first_word:
        by_first_word[fw].sort(key=lambda x: len(x[0]), reverse=True)

    # Assign each manga to its best exact-boundary parent root
    # Rule: parent root must match AT THE START of normalized title followed by a delimiter
    # (colon, dash, paren, space+digit, "part", "modulo", "ragnarok", "party", etc.)
    DELIM_TITLE_RE = re.compile(r"[:\-–—(]|(?:\s+(?:0|ii|iii|iv|party|modulo|ragnarok|bonus|omake|shippuden|gaiden|anthology|zero|arise|karma|x))\b", re.I)
    family_members = collections.defaultdict(list)

    for mid, t in titles.items():
        raw_title = t["title"] or ""
        sl = slugify_root(raw_title)
        if not sl:
            continue
        words = sl.split()
        fw = words[0]
        cands = by_first_word.get(fw)
        if not cands:
            continue

        matched_root = None
        # 1) First look for a SHORTER parent franchise root (so "Jujutsu Kaisen 0" and "Jujutsu Kaisen Modulo"
        #    attach under "Jujutsu Kaisen" instead of standing alone as separate roots!)
        for r_sl, rmid, rttl in sorted(cands, key=lambda x: len(x[0])):
            if len(r_sl) >= len(sl):
                continue
            if not sl.startswith(r_sl + " "):
                continue
            r_words = r_sl.split()
            rest = sl[len(r_sl) + 1:]
            first_rest = rest.split()[0]
            if len(r_words) == 1:
                # Single-word root (e.g. "berserk", "naruto", "bleach"): REQUIRE explicit delimiter (:, -, (, 0)
                if not re.match(rf"^{re.escape(r_sl)}\s*(?:[:\-–—(]|0\b)", raw_title.lower().strip()):
                    continue
            else:
                if first_rest in ("of", "no", "wa", "ni", "wo") and ":" not in raw_title and "-" not in raw_title and "(" not in raw_title:
                    continue
            matched_root = (rmid, rttl, mid == rmid)
            break

        # 2) Otherwise attach exact-slug editions (e.g. same-name Light Novel / Colored) to the main root
        if not matched_root and sl in slug_to_root:
            rmid, rttl, _ = slug_to_root[sl]
            matched_root = (rmid, rttl, mid == rmid)

        if matched_root:
            rmid, rttl, is_root = matched_root
            role, is_off, order = classify_role(raw_title, t["type"], rttl, is_root)
            family_members[rmid].append((mid, role, is_off, order))

    # Persist ONLY true families (2+ members) so DB stays lean and meaningful!
    fran_rows = []
    fm_rows = []
    for rmid, mems in family_members.items():
        if len(mems) < 2:
            continue
        # Ensure the root itself is included
        if not any(m[0] == rmid for m in mems):
            mems.append((rmid, "main", 1, 10))
        fid = f"fran_{rmid}"
        off_cnt = sum(1 for _, _, io, _ in mems if io == 1)
        dj_cnt = sum(1 for _, r, _, _ in mems if r == "doujinshi")
        spin_cnt = sum(1 for _, r, io, _ in mems if io == 1 and r != "main")
        tot_read = sum(readable_by_manga.get(m, 0) for m, _, _, _ in mems)
        fran_rows.append((fid, rmid, titles[rmid]["title"], len(mems), off_cnt, spin_cnt, dj_cnt, tot_read))
        for mid, role, is_off, order in mems:
            fm_rows.append((fid, mid, role, is_off, order))

    con.executemany("INSERT INTO franchises VALUES (?,?,?,?,?,?,?,?)", fran_rows)
    con.executemany("INSERT INTO franchise_members VALUES (?,?,?,?,?)", fm_rows)
    print(f"         Franchises={len(fran_rows):,} | Linked member rows={len(fm_rows):,}")

    # Step 4: Save v2 audit metrics
    print("[v2 4/4] Writing v2 audit keys & committing atomically ...")
    pub_ready = tier_counts["GOLD_READY"] + tier_counts["SILVER_COMPLETE"]
    v2_audit = {
        "v2_enriched_at": datetime.now().isoformat(),
        "tier_gold_ready": str(tier_counts["GOLD_READY"]),
        "tier_silver_complete": str(tier_counts["SILVER_COMPLETE"]),
        "tier_partial_gaps": str(tier_counts["PARTIAL_GAPS"]),
        "tier_metadata_only": str(tier_counts["METADATA_ONLY"]),
        "publish_ready_total": str(pub_ready),
        "franchises_count": str(len(fran_rows)),
        "franchise_members_count": str(len(fm_rows)),
        "volumes_count": str(len(vol_rows)),
    }
    con.executemany("INSERT OR REPLACE INTO audit VALUES (?,?)", list(v2_audit.items()))
    con.commit()

    # Quick sanity printout for JJK, Solo Leveling, One Piece, Berserk
    print("\n=== SANITY CHECK: JJK FAMILY ===")
    jjk_f = con.execute("SELECT franchise_id FROM franchise_members WHERE manga_id = 'mal_113138'").fetchone()
    if jjk_f:
        for r in con.execute("""
            SELECT fm.role, fm.is_official, t.manga_id, t.title, cc.catalog_tier, cc.saved_chapters, cc.canonical_expected, cc.coverage_pct
            FROM franchise_members fm
            JOIN titles t ON t.manga_id = fm.manga_id
            JOIN chapter_completeness cc ON cc.manga_id = fm.manga_id
            WHERE fm.franchise_id = ?
            ORDER BY fm.is_official DESC, fm.reading_order ASC, t.source_count DESC
            LIMIT 15
        """, (jjk_f[0],)):
            print(f"  {r['role']:11s} | off={r['is_official']} | {r['manga_id']:12s} | {r['title'][:40]:40s} | {r['catalog_tier']:15s} | {r['saved_chapters']:3d}/{r['canonical_expected']:3d} ({r['coverage_pct']:.0f}%)")
    con.close()
    print(f"\n[v2 DONE] Elapsed: {time.monotonic()-t0:.1f}s | GOLD={tier_counts['GOLD_READY']:,} | SILVER={tier_counts['SILVER_COMPLETE']:,} | PUBLISH_READY={pub_ready:,} | PARTIAL={tier_counts['PARTIAL_GAPS']:,} | META={tier_counts['METADATA_ONLY']:,}")


if __name__ == "__main__":
    enrich_catalog()
