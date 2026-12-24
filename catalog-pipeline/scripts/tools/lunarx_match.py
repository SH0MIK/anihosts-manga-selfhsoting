"""Stage only safe LunarX search metadata. Use --apply separately after review."""
import json
import sqlite3
import subprocess
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

out = Path(__file__).resolve().parents[2] / "output"
cache = out / "lunarx_safe.json"
master = out / "catalog_master.db"
if "--stage" in sys.argv:
    master = Path(sys.argv[sys.argv.index("--stage") + 1]).resolve()


def norm(value):
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


if "--fetch" in sys.argv:
    rows = []
    for page in range(1, 101):
        url = f"https://api.lunarx.cz/api/manga/search?sort=trending&page={page}&limit=100"
        data = json.loads(subprocess.check_output(
            ["curl.exe", "-fsS", "--max-time", "25", "--retry", "2", url]))
        if int(data["page"]) != page or not data["manga"]:
            raise ValueError("Unexpected search page")
        for x in data["manga"]:
            if x.get("content_level") == "safe":
                rows.append({k: x.get(k) for k in
                             ("manga_id", "slug", "title", "author", "publication_year",
                              "alternative_titles", "genres", "publication_status", "cover_url", "banner_url")})
        print(page, len(rows), flush=True)
        if page >= int(data["total_pages"]):
            break
        time.sleep(0.65)
    else:
        raise ValueError("Page cap exceeded")
    temp = cache.with_suffix(".tmp")
    temp.write_text(json.dumps(rows), encoding="utf8")
    temp.replace(cache)
    if "--fetch-only" in sys.argv:
        sys.exit()

rows = json.loads(cache.read_text(encoding="utf8"))
counts = {k: Counter(x[k] for x in rows) for k in ("slug", "manga_id")}
import re
from uuid import UUID


def key(s):
    return "".join(c for c in norm(s) if c.isalnum())


def parts(s):
    if isinstance(s, str):
        try:
            s = json.loads(s)
        except ValueError:
            return []
    return [v.strip() for v in s if isinstance(v, str) and v.strip()] if isinstance(s, list) else []


def names(x):
    return {key(n) for n in [x["title"], *parts(x.get("alternative_titles"))] if len(key(n)) >= 4}


def valid_author(s):
    return len(key(s)) >= 3 and key(s) not in {"unknown","hidden","none","null","various","anonymous"}


db = sqlite3.connect(master.as_uri() + "?mode=rw", uri=True, timeout=30)
db.row_factory = sqlite3.Row
db.execute("BEGIN IMMEDIATE" if "--apply" in sys.argv else "BEGIN")
known = {r["lunarx_id"]: r["manga_id"] for r in db.execute("SELECT * FROM lunarx_links")} if db.execute(
    "SELECT 1 FROM sqlite_master WHERE name='lunarx_links'").fetchone() else {}
idx = defaultdict(set)
wanted = set().union(*(names(x) for x in rows))
seen = Counter(n for x in rows for n in names(x))
by_author = defaultdict(list)
wanted_authors = {key(x["author"]) for x in rows if valid_author(x["author"])}
for mid, creator, *ts, aliases in db.execute("SELECT manga_id,author,title,title_en,title_native,title_romaji,synonyms FROM titles"):
    if not mid.startswith("lunarx_") and key(creator) in wanted_authors:
        by_author[key(creator)].append((mid,[key(t) for t in ts if t]))
    for t in (*ts, *(aliases or "").split(",")):
        n = key(t)
        if n in wanted:
            idx[n].add(mid)

plan = []
held = []
suspects = {}
for x in rows:
    uid, slug, title = x["manga_id"], x["slug"], x["title"]
    author = str(x["author"] or "").strip()
    year = str(x["publication_year"] or "")
    if not valid_author(author):
        author = ""
    if not re.fullmatch(r"(19[0-9]{2}|20[0-9]{2})", year) or int(year)>time.localtime().tm_year:
        year = ""
    if not title or len(key(title)) < 4 or not slug or not re.fullmatch("[a-zA-Z0-9_-]+", slug) or not uid or counts["slug"][slug]!=1 or counts["manga_id"][uid]!=1:
        held.append(uid)
        continue
    candidates = set().union(*(idx.get(n, set()) for n in names(x)))
    mid = known.get(uid)
    if mid:
        if mid not in idx.get(key(title), set()):
            held.append(uid)
            continue
    elif len(candidates)==1 and candidates == idx.get(key(title)):
        mid = next(iter(candidates))
        a,y = db.execute("SELECT author,year FROM titles WHERE manga_id=?", (mid,)).fetchone()
        same_author = author and key(author)==key(a)
        same_year = year and year==str(y)
        corroborated = sum(idx.get(n)=={mid} for n in names(x)) >= 2
        strong = (same_author and same_year) or (corroborated and ((same_author and not norm(y)) or (same_year and not norm(a) and author)))
        if not strong or mid in known.values():
            held.append(uid)
            continue
    elif not candidates and author and year and all(seen[n]==1 for n in names(x)):
        mid = "lunarx_" + str(UUID(uid))
    else:
        held.append(uid)
        continue
    if mid.startswith("lunarx_"):
        overlaps = [other for other, variants in by_author[key(author)]
                    if any(len(n)>=4 and (n in key(title) or key(title) in n) for n in variants)]
        if overlaps:
            suspects[mid] = overlaps
            if uid not in known:
                held.append(uid)
                continue
    plan.append((mid,uid,slug,title,author,year,x))

freq = Counter(m[0] for m in plan)
matches = []
added = filled = 0
db.execute("SAVEPOINT changes")
db.execute("""CREATE TABLE IF NOT EXISTS lunarx_links(
    manga_id TEXT PRIMARY KEY REFERENCES titles(manga_id), lunarx_id TEXT UNIQUE,
    slug TEXT UNIQUE, title TEXT, author TEXT, publication_year TEXT)""")
db.execute("CREATE TEMP TABLE changed(mid TEXT PRIMARY KEY)")
for mid, uid, slug, title, author, year, x in plan:
    if freq[mid] != 1 or db.execute("SELECT 1 FROM lunarx_links WHERE slug=? AND lunarx_id<>?", (slug,uid)).fetchone():
        held.append(uid)
        continue
    old = db.execute("SELECT * FROM titles WHERE manga_id=?", (mid,)).fetchone()
    if old and uid in known and all(norm(old[k]) for k in ("author","year","status","genres","primary_poster")):
        matches.append((mid,uid,slug,title,author,year))
        continue
    if old is None:
        db.execute("""INSERT INTO titles(manga_id,title,sources,source_count,quality_score,saved_chapters,
             chapters_with_images,saved_image_urls,has_real_wide_banner,fallback_poster_count,fallback_banner_count)
             VALUES(?,?,'lunarx',1,0,0,0,0,0,0,0)""",(mid,title))
        db.execute("INSERT INTO mappings(manga_id,sources,source_count) VALUES(?,'lunarx',1)",(mid,))
        db.execute("INSERT INTO media_assets(manga_id,fallback_posters_json,fallback_banners_json,has_real_wide_banner) VALUES(?,'[]','[]',0)",(mid,))
        db.execute("INSERT INTO chapter_completeness(manga_id,catalog_tier,tier_reason) VALUES(?,'METADATA_ONLY','LunarX metadata only')",(mid,))
        added += 1
    elif "lunarx" not in (old["sources"] or "").split("+"):
        sources = [s for s in (old["sources"] or "").split("+") if s]+["lunarx"]
        for table in ("titles","mappings"):
            db.execute(f"UPDATE {table} SET sources=?,source_count=? WHERE manga_id=?",("+".join(sources),len(sources),mid))
    db.execute("INSERT OR IGNORE INTO lunarx_links VALUES(?,?,?,?,?,?)",(mid,uid,slug,title,author,year))
    if mid in suspects:
        db.execute("UPDATE chapter_completeness SET tier_reason=? WHERE manga_id=? AND catalog_tier='METADATA_ONLY'",
                   ("Possible duplicate: " + ", ".join(suspects[mid]), mid))
    matches.append((mid,uid,slug,title,author,year))
    cover = x.get("cover_url") or ""
    if not re.fullmatch(r"https://vault[.]lunarx[.]cz/cdn/[ic]/[A-Za-z0-9_-]+[.](?:jpg|jpeg|png|webp)",cover):
        cover = ""
    status = {"ongoing":"RELEASING","completed":"FINISHED","finished":"FINISHED","hiatus":"HIATUS","cancelled":"CANCELLED"}.get(norm(x.get("publication_status")))
    fields = dict(author=author, year=year, status=status, genres=", ".join(parts(x.get("genres"))),primary_poster=cover)
    dirty = not old
    for col,v in fields.items():
        if v and (not old or not norm(old[col])):
            db.execute(f"UPDATE titles SET {col}=? WHERE manga_id=?", (v,mid))
            if old:
                filled += 1
            dirty = True
            if col=="primary_poster":
                db.execute("UPDATE media_assets SET primary_poster=? WHERE manga_id=? AND trim(coalesce(primary_poster,''))=''",(v,mid))
                db.execute("UPDATE chapter_completeness SET has_poster=1 WHERE manga_id=?",(mid,))
    if dirty:
        db.execute("INSERT INTO changed VALUES(?)",(mid,))
db.execute("DELETE FROM manga_fts WHERE manga_id IN (SELECT mid FROM changed)")
db.execute("""INSERT INTO manga_fts SELECT manga_id,title,title_en,title_romaji,title_native,synonyms,author,genres
              FROM titles WHERE manga_id IN (SELECT mid FROM changed)""")
for metric, query in {
    "total_unique_manga":"titles", "posters_covered":"titles WHERE trim(coalesce(primary_poster,''))<>''",
    "tier_metadata_only":"chapter_completeness WHERE catalog_tier='METADATA_ONLY'",
    "lunarx_total":"lunarx_links", "lunarx_new":"titles WHERE manga_id LIKE 'lunarx_%' AND sources='lunarx'"
}.items():
    db.execute(f"INSERT OR REPLACE INTO audit(key,value) SELECT ?,count(*) FROM {query}",(metric,))
db.execute("INSERT OR REPLACE INTO audit(key,value) VALUES('lunarx_held',?)",(str(len(held)),))
if "--apply" in sys.argv:
    db.commit()
    for name, data in [("lunarx_matches",matches),("lunarx_review",held),("lunarx_possible_duplicates",suspects)]:
        (master.parent / (name+".json")).write_text(json.dumps(data,indent=2),encoding="utf8")
else:
    db.rollback()
print("possible duplicates",len(suspects),"linked",len(matches),"new",added,"filled",filled,"held",len(held))
db.close()



