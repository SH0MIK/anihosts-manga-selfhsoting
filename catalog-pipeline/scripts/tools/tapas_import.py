"""Cross-check Tapas files and attach only mapped series. Episode references are not chapters."""
import csv,json,sys,sqlite3,re,unicodedata
from collections import Counter,defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from config import INPUT_DIR

out=Path(__file__).resolve().parents[2]/"output"
dest=Path(sys.argv[1]) if len(sys.argv)>1 else out
cache=out/"tapas_snapshot.json"

def key(v):
    return "".join(c for c in unicodedata.normalize("NFKC",v or "").casefold() if c.isalnum())

def snapshot():
    downloads=INPUT_DIR
    def read(file):
        with (downloads/file).open(encoding="utf-8-sig",newline="") as f:
            return list(csv.DictReader(f))
    raw=json.loads((downloads/"tapas_series(4).json").read_text(encoding="utf-8-sig"))
    titles=(downloads/"tapas_titles.txt").read_text(encoding="utf-8-sig").splitlines()
    series=read("tapas_series.csv")
    episodes=read("tapas_episodes.csv")
    records={r["id"]:r for r in series}
    if len(records)!=len(raw) or len(set(t["id"] for t in raw))!=len(raw):
        raise ValueError("Duplicate series IDs")
    by_id=defaultdict(list)
    for e in episodes:
        by_id[e["series_id"]].append(e)
    owners=Counter(e["ep_id"] for e in episodes)
    print("Title list overlap",sum((Counter(titles)&Counter(t["title"] for t in raw)).values()),"of",len(titles))
    result=[]
    for t in raw:
        tid=t["id"]
        r=records[tid]
        if not t["title"].startswith("Read ") or re.search(r"18[+]|mature|adult",t["title"],re.I):
            continue
        if not tid.isdigit() or r["title"]!=t["title"] or r["url"]!=t["url"] or t["url"]!="https://tapas.io/series/"+tid:
            raise ValueError("Series mismatch "+tid)
        if t["title"] not in titles: continue
        ids={k:r[k] for k in ("mal_id","anilist_id","kitsu_id") if r[k] and r[k]==str(t["map"].get(k))}
        eps=[]
        for e in by_id[tid]:
            eid=e["ep_id"]
            if not eid.isdigit() or owners[eid]!=1 or e["series_title"]!=t["title"] or e["locked"]!="0": continue
            if any(str(j["id"])==eid and j["url"]==e["ep_url"]=="https://tapas.io/episode/"+eid and j["locked"] is False for j in t["ep_list"]):
                eps.append(eid)
        sections=" ".join(t["sections"]).lower()
        kind="novel" if "novel" in sections or "novel" in t["title"].lower() else "comic" if "comic" in sections else "unknown"
        og=t["meta_tags"].get("og:title","")
        if og.endswith("| Tapas Web Novels"):
            kind="novel"
        elif kind=="unknown" and og.endswith("| Tapas Web Comics"):
            kind="comic"
        result.append(dict(tid=tid,title=t["title"][5:].strip(),kind=kind,ids=ids,episodes=eps))
    cache.write_text(json.dumps(result),encoding="utf8")
    return result

rows=snapshot() if "--refresh" in sys.argv else json.loads(cache.read_text(encoding="utf8"))
db=sqlite3.connect((dest/"catalog_master.db").resolve().as_uri()+"?mode=rw",uri=True)
db.row_factory=sqlite3.Row
db.execute("PRAGMA foreign_keys=ON")
db.execute("BEGIN IMMEDIATE")
db.execute("""CREATE TABLE IF NOT EXISTS tapas_links(
 manga_id TEXT PRIMARY KEY REFERENCES titles(manga_id),tapas_id TEXT UNIQUE NOT NULL,
 title TEXT NOT NULL,method TEXT NOT NULL,episode_refs TEXT NOT NULL)""")
wanted=Counter(key(x["title"]) for x in rows if x["kind"]!="novel")
art=json.loads((out/"tapas_art.json").read_text()) if (out/"tapas_art.json").exists() else {}
used=Counter(v["url"] for v in art.values())
def banner(t):
    a=art.get(t["tid"])
    if a and used[a["url"]]==1 and a["width"]>=640 and 1.8<=a["width"]/a["height"]<=3.5:
        return a["url"]
    return None
names=defaultdict(set)
novels=set()
external=defaultdict(set)
keys=("mal_id","anilist_id","kitsu_id")
ids={(k,v) for x in rows for k,v in x["ids"].items()}
for r in db.execute("SELECT manga_id,mal_id,anilist_id,kitsu_id FROM mappings"):
    for k in keys:
        v=str(r[k])
        if (k,v) in ids: external[k,v].add(r[0])
for mid,typ,*ts,aliases in db.execute("SELECT manga_id,type,title,title_en,title_romaji,title_native,synonyms FROM titles"):
    if typ=="Light Novel":
        novels.update(key(v) for v in ts)
        continue
    for v in ts+(aliases or "").split(","):
        n=key(v)
        if n in wanted: names[n].add(mid)
review=[]
plan=[]
for t in rows:
    n=key(t["title"])
    hits=[external[k,v] for k,v in t["ids"].items() if external[k,v]]
    found=set.union(*hits) if hits else set()
    if t["kind"]=="novel": reason="novel or mixed sections"
    elif wanted[n]!=1: reason="duplicate Tapas name"
    elif found and (len(found)!=1 or not found<=names[n]): reason="ID conflict"
    elif not found and not names[n] and n not in novels and t["kind"]=="comic" and not t["ids"] and len(n)>=10 and t["episodes"] and banner(t) and not re.search(r"cancelled|canceled|archive|\[esp\]",t["title"],re.I):
        plan.append(("tapas_"+t["tid"],t,"Tapas native ID"))
        continue
    elif names[n]=={"tapas_"+t["tid"]}:
        plan.append(("tapas_"+t["tid"],t,"Tapas native ID"))
        continue
    elif not found and len(names[n])!=1: reason="missing or ambiguous match"
    elif not found and (t["kind"]!="comic" or len(n)<12): reason="insufficient evidence"
    else:
        mid=next(iter(found or names[n]))
        m=db.execute("SELECT * FROM mappings WHERE manga_id=?",(mid,)).fetchone()
        if m and not any(m[k] and str(m[k])!=v for k,v in t["ids"].items()):
            plan.append((mid,t,"external ID + title" if found else "unique long title + comic section"))
            continue
        reason="conflicting catalog mapping"
    review.append([t["tid"],reason])
freq=Counter(mid for mid,t,method in plan)
for mid,t,method in plan:
    if freq[mid]!=1:
        review.append([t["tid"],"multiple series per manga"])
        continue
    if method=="Tapas native ID" and not db.execute("SELECT 1 FROM titles WHERE manga_id=?",(mid,)).fetchone():
        db.execute("""INSERT INTO titles(manga_id,title,type,sources,source_count,quality_score,saved_chapters,
          chapters_with_images,saved_image_urls,has_real_wide_banner,fallback_poster_count,fallback_banner_count)
          VALUES(?,?,'Webtoon','tapas',1,0,0,0,0,0,0,0)""",(mid,t["title"]))
        db.execute("INSERT INTO mappings(manga_id,sources,source_count) VALUES(?,'tapas',1)",(mid,))
        db.execute("INSERT INTO media_assets(manga_id,fallback_posters_json,fallback_banners_json) VALUES(?,'[]','[]')",(mid,))
        db.execute("INSERT INTO chapter_completeness(manga_id,catalog_tier,tier_reason) VALUES(?,'METADATA_ONLY','Tapas series only')",(mid,))
        db.execute("INSERT INTO manga_fts(manga_id,title) VALUES(?,?)",(mid,t["title"]))
    db.execute("INSERT OR IGNORE INTO tapas_links VALUES(?,?,?,?,?)",(mid,t["tid"],t["title"],method,json.dumps(t["episodes"])))
    if not db.execute("SELECT 1 FROM tapas_links WHERE manga_id=? AND tapas_id=?",(mid,t["tid"])).fetchone():
        raise ValueError("Tapas mapping changed")
    url=banner(t)
    if url:
        current,extras=db.execute("SELECT primary_banner,fallback_banners_json FROM media_assets WHERE manga_id=?",(mid,)).fetchone()
        if not current:
            for table in ("titles","media_assets"):
                db.execute(f"UPDATE {table} SET primary_banner=?,primary_banner_source='Tapas',has_real_wide_banner=1 WHERE manga_id=?",(url,mid))
            db.execute("UPDATE chapter_completeness SET has_real_wide_banner=1 WHERE manga_id=?",(mid,))
        elif current!=url:
            other=json.loads(extras or "[]")
            if url not in other:
                other.append(url)
                db.execute("UPDATE media_assets SET fallback_banners_json=? WHERE manga_id=?",(json.dumps(other),mid))
                db.execute("UPDATE titles SET fallback_banner_count=? WHERE manga_id=?",(len(other),mid))
    src=db.execute("SELECT sources FROM titles WHERE manga_id=?",(mid,)).fetchone()[0].split("+")
    if "tapas" not in src:
        src.append("tapas")
        for table in ("titles","mappings"):
            db.execute(f"UPDATE {table} SET sources=?,source_count=? WHERE manga_id=?",("+".join(src),len(src),mid))
links=[dict(r) for r in db.execute("SELECT * FROM tapas_links ORDER BY manga_id")]
for r in links:
    r["episode_refs"]=json.loads(r["episode_refs"])
    r["series_url"]="https://tapas.io/series/"+r["tapas_id"]
db.execute("INSERT OR REPLACE INTO audit VALUES('tapas_total',?)",(str(len(links)),))
print(len(rows),len(links),Counter(r["method"] for r in links),sum(len(r["episode_refs"]) for r in links),Counter(r[1] for r in review))
for metric,query in {"total_unique_manga":"titles","real_wide_banners":"titles WHERE has_real_wide_banner=1",
                     "manga_with_fallback_banners":"titles WHERE fallback_banner_count>0",
                     "tier_metadata_only":"chapter_completeness WHERE catalog_tier='METADATA_ONLY'"}.items():
    db.execute(f"INSERT OR REPLACE INTO audit SELECT ?,count(*) FROM {query}",(metric,))
db.commit()
for name,data in [("tapas_mappings",links),("tapas_review",review)]:
    (dest/(name+".json")).write_text(json.dumps(data,indent=2),encoding="utf8")

