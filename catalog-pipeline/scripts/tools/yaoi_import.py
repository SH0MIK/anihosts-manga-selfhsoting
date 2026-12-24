"""Import Yaoi.me local snapshot ZIP into provider_fallbacks.
Keep each edition isolated, no mixing across titles.
"""
import csv, io, json, re, sqlite3, sys, unicodedata, zipfile
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

out = Path(__file__).resolve().parents[2] / "output"
dest = Path(sys.argv[1]) if len(sys.argv) > 1 else out
db_path = (dest / "catalog_master.db").resolve()
db = sqlite3.connect(str(db_path))
db.row_factory = sqlite3.Row
db.execute("PRAGMA foreign_keys=ON")

def key(v):
    return ''.join(c for c in unicodedata.normalize("NFKC", v or "").casefold() if c.isalnum())

def rows(z, name):
    return csv.DictReader(io.TextIOWrapper(z.open(name + ".csv"), encoding="utf-8-sig"))

zip_path = Path.home() / "Downloads" / "yaoi-all-in-one.zip"
if not zip_path.exists():
    for cand in Path.home() / "Downloads":
        if cand.name.lower().startswith("yaoi") and cand.suffix == ".zip":
            zip_path = cand
            break

if not zip_path.exists():
    print("yaoi zip not found in Downloads; skipping import")
    db.close()
    sys.exit(0)

result = []
with zipfile.ZipFile(zip_path) as z:
    namelist = z.namelist()
    ts = []
    if "titles.json" in namelist:
        ts = json.load(z.open("titles.json"))["titles"]
    reported = {}
    if "titles.csv" in namelist:
        reported = {r["seriesId"]: r.get("chapterCount") for r in rows(z, "titles")}
    chapters = defaultdict(list)
    pages = defaultdict(list)
    owners = Counter()
    urls = Counter()
    if "chapters.csv" in namelist:
        for c in rows(z, "chapters"):
            owners[c["chapterId"]] += 1
            if int(c.get("imageCount") or 0) > 0:
                chapters[c["seriesId"]].append(c)
    if "chapter_images.csv" in namelist:
        for p in rows(z, "chapter_images"):
            pages[(p["seriesId"], p["chapterId"])].append(p)
            urls[p["imageUrl"].split("?")[0]] += 1

    for t in ts:
        sid = t["seriesId"]
        title = key(t["title"])
        aliases = {key(a) for a in t.get("altTitles", []) if isinstance(a, str)}
        item = dict(src="yaoi", tid=str(sid), title=t["title"], aliases=sorted(aliases),
                    ids=[str(t.get(k) or "") for k in ("malId", "anilistId", "mangabakaId")],
                    year=str(t.get("year") or ""), bundles=[])
        count = reported.get(sid)
        if count and str(count).isdigit() and int(count) > 0:
            item["reported_count"] = int(count)
        result.append(item)
        for c in chapters[sid]:
            cid = c["chapterId"]
            num = c.get("number", c.get("chapterNumber"))
            if not re.fullmatch(r"[0-9]+(?:[.][0-9]+)?", num or ""): continue
            if owners[cid] != 1 or c.get("language", c.get("lang")) != "en": continue
            nested = [r for r in t.get("chapters", []) if str(r.get("chapterId")) == cid and str(r.get("number")) == num]
            if len(nested) != 1: continue
            ch = nested[0]
            ps = sorted(pages[(sid, cid)], key=lambda p: int(p["pageIndex"]))
            if len(ps) != int(c.get("imageCount") or 0) or len(ps) != len(ch.get("images", [])): continue
            links = []
            ok = True
            for i, (p, img) in enumerate(zip(ps, ch["images"]), 1):
                u = p["imageUrl"]
                if int(p["pageIndex"]) != i or p.get("number", p.get("chapterNumber")) != num: ok = False; break
                if urls[u.split("?")[0]] != 1 or not u.startswith("https://"): ok = False; break
                host = urlsplit(u).hostname or ""
                if not re.fullmatch(r"[a-z0-9-]+\.yaoi\.me", host): ok = False; break
                links.append(u)
            if ok and len(links) == len(ps):
                item["bundles"].append(dict(cid=cid, number=num, volume=c.get("volume", ""), pages=links))

print("yaoi eligible:", len(result), "validated:", sum(len(r["bundles"]) for r in result))

cache = out / "yaoi_snapshot.json"
if "--refresh" in sys.argv:
    cache.write_text(json.dumps(result), encoding="utf8")
else:
    result = json.loads(cache.read_text(encoding="utf8"))

index = defaultdict(set)
external = defaultdict(set)
wanted = {key(x["title"]) for x in result}
ids = {v for x in result for v in x["ids"] if v}
names = {}
for mid, *values in db.execute("SELECT manga_id,title,title_en,title_romaji,title_native,synonyms FROM titles"):
    ns = {key(n) for n in values[:4]}
    if ns & wanted:
        names[mid] = ns | {key(n) for n in (values[4] or "").split(",")}
        for n in ns & wanted:
            index[n].add(mid)
for mid, *values in db.execute("SELECT manga_id,mal_id,anilist_id,mangabaka_id FROM mappings"):
    for i, v in enumerate(values):
        if str(v) in ids:
            external[i, str(v)].add(mid)

plan = []
for x in result:
    n = key(x["title"])
    candidates = index[n]
    hits = [external[i, v] for i, v in enumerate(x["ids"]) if v and external[i, v]]
    if hits:
        found = set.union(*hits)
        if len(found) != 1 or not found <= candidates:
            continue
        mid = next(iter(found))
        mapped = db.execute("SELECT mal_id,anilist_id,mangabaka_id FROM mappings WHERE manga_id=?", (mid,)).fetchone()
        if any(a and b and str(a) != b for a, b in zip(mapped, x["ids"])):
            continue
    elif len(candidates) == 1:
        mid = next(iter(candidates))
        if not any(len(a) >= 4 and a != n for a in names[mid] & set(x["aliases"])):
            continue
    else:
        continue
    plan.append((mid, x))

freq = Counter((m, x["src"]) for m, x in plan)
db.execute("BEGIN IMMEDIATE")
db.execute("""CREATE TABLE IF NOT EXISTS provider_fallbacks(
 manga_id TEXT REFERENCES titles(manga_id),provider TEXT,title_id TEXT,bundles TEXT,
 PRIMARY KEY(manga_id,provider),UNIQUE(provider,title_id))""")
db.execute("CREATE TABLE IF NOT EXISTS provider_counts(manga_id TEXT, provider TEXT, ref TEXT, episode_total INTEGER, PRIMARY KEY(provider,ref))")
added = 0
for mid, x in plan:
    src = x["src"]
    if freq[mid, src] != 1:
        continue
    db.execute("INSERT OR IGNORE INTO provider_fallbacks VALUES(?,?,?,?)", (mid, src, x["tid"], json.dumps(x["bundles"])))
    if not db.execute("SELECT 1 FROM provider_fallbacks WHERE manga_id=? AND provider=? AND title_id=?", (mid, src, x["tid"])).fetchone():
        continue
    ch, imgs = db.execute("SELECT saved_chapters, chapters_with_images FROM titles WHERE manga_id=?", (mid,)).fetchone()
    if ch and ch == imgs and "--refresh" in sys.argv:
        continue
    if x.get("reported_count"):
        db.execute("INSERT OR IGNORE INTO provider_counts VALUES(?,?,?,?)", (mid, src, x["tid"], x["reported_count"]))
    if x["bundles"]:
        db.execute("UPDATE provider_fallbacks SET bundles=? WHERE manga_id=? AND provider=? AND bundles='[]'",
                   (json.dumps(x["bundles"]), mid, src))
    ss = db.execute("SELECT sources FROM titles WHERE manga_id=?", (mid,)).fetchone()[0].split("+")
    if src not in ss:
        ss.append(src)
        for table in ("titles", "mappings"):
            db.execute(f"UPDATE {table} SET sources=?,source_count=? WHERE manga_id=?", ("+".join(ss), len(ss), mid))
    added += 1

for src in ("yaoi",):
    count, editions = db.execute("SELECT count(*), sum(json_array_length(bundles)) FROM provider_fallbacks WHERE provider=?", (src,)).fetchone()
    print(src, count, editions)
    db.execute("INSERT OR REPLACE INTO audit VALUES(?,?)", (src + "_total", str(count)))

db.commit()
db.close()
print("yaoi import complete, added:", added)