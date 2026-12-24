"""Import local provider snapshots only. Keep each edition and its pages isolated."""
import csv, io, json, re, sqlite3, sys, unicodedata, zipfile
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from config import INPUT_DIR
from urllib.parse import urlsplit

out = Path(__file__).resolve().parents[2]/"output"
dest = Path(sys.argv[1]) if len(sys.argv)>1 else out
db_path = (dest / "catalog_master.db").resolve()
db = sqlite3.connect(str(db_path))
db.row_factory = sqlite3.Row
db.execute("PRAGMA foreign_keys=ON")
def key(v):
    return ''.join(c for c in unicodedata.normalize("NFKC",v or "").casefold() if c.isalnum())

def rows(z,name):
    return csv.DictReader(io.TextIOWrapper(z.open(name+".csv"),encoding="utf-8-sig"))

def snapshot():
    safe = defaultdict(set)
    for t in json.loads((out/"lunarx_safe.json").read_text(encoding="utf8")):
        safe[key(t["title"])].update(key(a) for a in json.loads(t.get("alternative_titles") or "[]"))
    result=[]
    for src,file in [("mangafire","mangafire-20261223-1917.zip"),("baetoon","baetoon-all-in-one.zip")]:
        with zipfile.ZipFile(INPUT_DIR/file) as z:
            ts=json.load(z.open("titles.json"))["titles"]
            reported={r["titleId"]:r.get("chapterCount") or r.get("chapterCountOnTitlePage") for r in rows(z,"titles")}
            chapters=defaultdict(list)
            pages=defaultdict(list)
            owners=Counter()
            urls=Counter()
            for c in rows(z,"chapters"):
                owners[c["chapterId"]]+=1
                if int(c["imageCount"] or 0)>0:
                    chapters[c["titleId"]].append(c)
            for p in rows(z,"chapter_images"):
                pages[p["titleId"],p["chapterId"]].append(p)
                urls[p["imageUrl"].split("?")[0]]+=1
            for t in ts:
                tid=t["titleId"]
                mf=src=="mangafire"
                title=key(t["title"])
                aliases={key(a) for a in t.get("altTitles" if mf else "alternateTitles",[]) if isinstance(a,str)}
                if mf:
                    if t["contentRating"]!="safe": continue
                    safe[title].update(aliases)
                elif not any(len(n)>=4 and n!=title for n in aliases & safe.get(title,set())):
                    continue
                if not re.fullmatch("[a-zA-Z0-9_-]+",tid): continue
                item=dict(src=src,tid=tid,title=t["title"],aliases=sorted(aliases),ids=[str(t.get(k) or "") for k in ("malId","anilistId","mangabakaId")],year=str(t.get("year") or ""),bundles=[])
                count=reported.get(tid)
                if count and count.isdigit() and int(count)>0:
                    item["reported_count"]=int(count)
                result.append(item)
                for c in chapters[tid]:
                    cid=c["chapterId"]
                    num=c.get("number",c.get("chapterNumber"))
                    if not re.fullmatch(r"[0-9]+(?:[.][0-9]+)?",num or "") or not re.fullmatch("[a-zA-Z0-9_-]+",cid): continue
                    if owners[cid]!=1 or c.get("language",c.get("lang"))!="en": continue
                    nested=[r for r in t["chapters"] if str(r["chapterId"])==cid and str(r["number"])==num]
                    if len(nested)!=1: continue
                    ch=nested[0]
                    if not mf and (ch.get("seriesIdFromChapter")!=tid or ch.get("pagesCountMatches") is False): continue
                    ps=sorted(pages[tid,cid],key=lambda p:int(p["pageIndex"]))
                    if len(ps)!=int(c["imageCount"]) or len(ps)!=len(ch["images"]): continue
                    links=[]
                    for i,(p,img) in enumerate(zip(ps,ch["images"]),1):
                        u=p["imageUrl"]
                        if int(p["pageIndex"])!=i or p.get("number",p.get("chapterNumber"))!=num or p.get("language","en")!="en": break
                        if urls[u.split("?")[0]]!=1 or not u.startswith("https://"): break
                        if mf:
                            if img["index"]!=i or img["url"]!=u or not re.fullmatch(r"[a-z0-9-]+[.]mfcdn[0-9]*[.](xyz|nl)",urlsplit(u).hostname or ""): break
                        elif img!=u or tid not in urlsplit(u).path.split("/") or not re.fullmatch(re.escape(cid)+f"-{i:03d}[.](webp|png|jpg|jpeg)",urlsplit(u).path.split("/")[-1]) or not (urlsplit(u).hostname or "").endswith(".poke-black-and-white.net"): break
                        links.append(u)
                    if len(links)==len(ps):
                        item["bundles"].append(dict(cid=cid,number=num,volume=c.get("volume",""),pages=links))
            print(src,"eligible",sum(r["src"]==src for r in result),"validated",sum(len(r["bundles"]) for r in result if r["src"]==src))
    return result

cache=out/"provider_snapshot.json"
if "--refresh" in sys.argv:
    data=snapshot()
    cache.write_text(json.dumps(data),encoding="utf8")
else:
    data=json.loads(cache.read_text(encoding="utf8"))
index=defaultdict(set)
external=defaultdict(set)
wanted={key(x["title"]) for x in data}
ids={v for x in data for v in x["ids"] if v}
names={}
for mid,*values in db.execute("SELECT manga_id,title,title_en,title_romaji,title_native,synonyms FROM titles"):
    ns={key(n) for n in values[:4]}
    if ns & wanted:
        names[mid]=ns | {key(n) for n in (values[4] or "").split(",")}
        for n in ns & wanted: index[n].add(mid)
for mid,*values in db.execute("SELECT manga_id,mal_id,anilist_id,mangabaka_id FROM mappings"):
    for i,v in enumerate(values):
        if str(v) in ids: external[i,str(v)].add(mid)
plan=[]
for x in data:
    n=key(x["title"])
    candidates=index[n]
    hits=[external[i,v] for i,v in enumerate(x["ids"]) if v and external[i,v]]
    if hits:
        found=set.union(*hits)
        if len(found)!=1 or not found<=candidates: continue
        mid=next(iter(found))
        mapped=db.execute("SELECT mal_id,anilist_id,mangabaka_id FROM mappings WHERE manga_id=?",(mid,)).fetchone()
        if any(a and b and str(a)!=b for a,b in zip(mapped,x["ids"])): continue
    elif len(candidates)==1:
        mid=next(iter(candidates))
        if not any(len(a)>=4 and a!=n for a in names[mid]&set(x["aliases"])): continue
    else: continue
    plan.append((mid,x))
freq=Counter((m,x["src"]) for m,x in plan)
db.execute("BEGIN IMMEDIATE")
db.execute("""CREATE TABLE IF NOT EXISTS provider_fallbacks(
 manga_id TEXT REFERENCES titles(manga_id),provider TEXT,title_id TEXT,bundles TEXT,
 PRIMARY KEY(manga_id,provider),UNIQUE(provider,title_id))""")
db.execute("CREATE TABLE IF NOT EXISTS provider_counts(manga_id TEXT, provider TEXT, ref TEXT, episode_total INTEGER, PRIMARY KEY(provider,ref))")
for mid,x in plan:
    src=x["src"]
    if freq[mid,src]!=1: continue
    db.execute("INSERT OR IGNORE INTO provider_fallbacks VALUES(?,?,?,?)",(mid,src,x["tid"],json.dumps(x["bundles"])))
    if not db.execute("SELECT 1 FROM provider_fallbacks WHERE manga_id=? AND provider=? AND title_id=?",(mid,src,x["tid"])).fetchone(): continue
    ch,imgs=db.execute("SELECT saved_chapters,chapters_with_images FROM titles WHERE manga_id=?",(mid,)).fetchone()
    if ch and ch==imgs and "--refresh" in sys.argv: continue
    if x.get("reported_count"):
        db.execute("INSERT OR IGNORE INTO provider_counts VALUES(?,?,?,?)",(mid,src,x["tid"],x["reported_count"]))
    if x["bundles"]:
        db.execute("UPDATE provider_fallbacks SET bundles=? WHERE manga_id=? AND provider=? AND bundles='[]'",(json.dumps(x["bundles"]),mid,src))
    ss=db.execute("SELECT sources FROM titles WHERE manga_id=?",(mid,)).fetchone()[0].split("+")
    if src not in ss:
        ss.append(src)
        for table in ("titles","mappings"):
            db.execute(f"UPDATE {table} SET sources=?,source_count=? WHERE manga_id=?",("+".join(ss),len(ss),mid))
# Replay only validated reader checkpoints whose original mapping still matches.
for f in sorted((out/"live_editions").glob("*.json")):
    if f.name.endswith(".list.json"): continue
    try:
        item=json.loads(f.read_text(encoding="utf8"))
    except json.JSONDecodeError:
        continue
    mid,src,tid=item["mid"],item["src"],item["tid"]
    if not item.get("pages") or len(item["pages"])!=len(set(item["pages"])): continue
    if not all(p.startswith("https://") for p in item["pages"]): continue
    bundle={k:item[k] for k in ("cid","number","volume","url","pages")}
    db.execute("""UPDATE provider_fallbacks SET bundles=json_insert(bundles,'$[#]',json(?))
                  WHERE manga_id=? AND provider=? AND title_id=? AND NOT EXISTS
                  (SELECT 1 FROM json_each(bundles) j WHERE json_extract(j.value,'$.cid')=?)""",
               (json.dumps(bundle),mid,src,tid,item["cid"]))
for src in ("mangafire","baetoon"):
    count,editions=db.execute("SELECT count(*),sum(json_array_length(bundles)) FROM provider_fallbacks WHERE provider=?",(src,)).fetchone()
    print(src,count,editions)
    db.execute("INSERT OR REPLACE INTO audit VALUES(?,?)",(src+"_total",str(count)))
db.commit()
db.close()




