"""Verify individual volumes and chapters. Publish only the checked subset."""
from partial_sources import source, out, query, metadata
import json, sqlite3, subprocess, time, hashlib, re, sys
from collections import Counter
from pathlib import Path

cache=out/"verified_chapters.jsonl"
renewals=out/"main_rechecked.jsonl"
def key(x):
    return "".join(c for c in (x or "").casefold() if c.isalnum())

def candidate(db,meta,row,supplement=None):
    mid=row["manga_id"]
    cid=row["chapter_id"]
    md=row["mangadex_id"]
    m=meta["manga"].get(md)
    c=supplement["metadata"] if supplement else meta["chapters"].get(cid)
    if not m or not c or c["owner"]!=md or c["language"]!="en":return
    if str(m["links"].get("mal"))!=str(row["mal_id"]):return
    if not re.fullmatch("[1-9][0-9]*",row["volume"] or "") or not re.fullmatch(r"[0-9]+(?:[.][0-9]+)?",row["chapter_number"] or ""):return
    if (c["volume"],c["chapter"],c["pages"])!=(row["volume"],row["chapter_number"],row["pages"]):return
    if m["vol"] and str(m["vol"]).isdigit() and int(c["volume"])>int(m["vol"]):return
    if m["last"] and re.fullmatch("[0-9.]+",m["last"]) and float(c["chapter"])>float(m["last"]):return
    t=dict(db.execute("SELECT * FROM titles WHERE manga_id=?",(mid,)).fetchone())
    if not {key(t[k]) for k in ("title","title_en","title_native","title_romaji") if t[k]}.intersection(key(n) for n in m["names"] if n):return
    ids={"mal_id":row["mal_id"],"mangadex_id":md}
    for name,col in [("al","anilist_id"),("kt","kitsu_id")]:
        v=m["links"].get(name)
        if v and row[col] and str(v)!=str(row[col]):return
        if v and str(v).isdigit() and int(v)>0:ids[col]=int(v)
    ch=dict(db.execute("SELECT * FROM chapters WHERE manga_id=? AND chapter_id=? AND source='mangadex'",(mid,cid)).fetchone())
    if ch["chapter_url"]!="https://mangadex.org/chapter/"+cid:return
    ps=[dict(p) for p in db.execute("SELECT * FROM chapter_images WHERE manga_id=? AND chapter_id=? AND source='mangadex' ORDER BY page_no",(mid,cid))]
    if supplement:
        if ps or ch["image_count"] or supplement["cid"]!=cid or supplement["mid"]!=mid:return
        if ch["pages"]!=len(supplement["urls"]) or ch["pages"]<=0:return
        ch.update(has_images=1,image_count=ch["pages"])
        ps=[dict(manga_id=mid,source="mangadex",chapter_id=cid,volume=c["volume"],
                 chapter_number=c["chapter"],page_no=i,image_url=u,url_hash=supplement["hash"])
            for i,u in enumerate(supplement["urls"],1)]
    if len(ps)!=c["pages"] or any((p["volume"],p["chapter_number"],p["page_no"])!=(c["volume"],c["chapter"],i) for i,p in enumerate(ps,1)):return
    if len({p["image_url"] for p in ps})!=len(ps):return
    a=db.execute("SELECT * FROM media_assets WHERE manga_id=?",(mid,)).fetchone()
    payload=dict(pages=[p["image_url"] for p in ps],posters=[t["primary_poster"],*json.loads(a["fallback_posters_json"] or "[]")],banners=[t["primary_banner"],*json.loads(a["fallback_banners_json"] or "[]")])
    fp=hashlib.sha256(json.dumps([mid,t["title"],ids,ch,ps,payload],sort_keys=True).encode()).hexdigest()
    return fp,payload,t,ids,ch,ps

def add(db,table,values):
    db.execute("INSERT INTO "+table+"("+",".join(values)+") VALUES("+",".join("?" for k in values)+")",tuple(values.values()))

supplement_file=out/"main_extra_pages.jsonl"

def extra_records():
    if not supplement_file.exists():return {}
    results={}
    with supplement_file.open(encoding="utf8") as stream:
        for line in stream:
            try: rec=json.loads(line)
            except ValueError:continue
            if time.time()-rec["at"]<86400 and "error" not in rec:
                results[rec["cid"]]=rec
    return results

def publish(src,db,seen):
    if not cache.exists() or not source.exists():return
    original=metadata(focused=False)
    current=metadata()
    focus=set(current.get("focus",()))
    proof={}
    first_checked={}
    for path in (cache,renewals):
        if not path.exists():continue
        for line in path.read_text().splitlines():
            try:r=json.loads(line)
            except ValueError:continue
            if "error" not in r:first_checked.setdefault(r["cid"],r["at"])
            if proof.get(r["cid"],{}).get("at",0)<r["at"]:proof[r["cid"]]=r
    grouped={}
    occupied=set()
    extra=extra_records()
    selected=list(src.execute(query))
    if extra:
        targets={e["mid"] for e in extra.values()}
        for mid in sorted(targets):
            for row in src.execute("""SELECT t.manga_id,t.title,m.mal_id,m.mangadex_id,m.anilist_id,m.kitsu_id,
                    c.chapter_id,c.volume,c.chapter_number,c.pages,c.language
                    FROM titles t JOIN mappings m USING(manga_id) JOIN chapters c USING(manga_id)
                    WHERE t.manga_id=? AND m.mal_id>0 AND t.manga_id='mal_'||m.mal_id AND c.source='mangadex'
                    AND c.language='en' AND coalesce(c.image_count,0)=0""",(mid,)):
                if row["chapter_id"] in extra:
                    selected.append(row)
                    proof[row["chapter_id"]]=extra[row["chapter_id"]]
                    first_checked.setdefault(row["chapter_id"],extra[row["chapter_id"]]["at"])
    # An earlier chapter number must not evict an already verified release.
    # Assign page hashes and volume slots first, then sort for reading below.
    selected.sort(key=lambda row:first_checked.get(row["chapter_id"],float("inf")))
    conflicts=[]
    for row in selected:
        mid=row["manga_id"]
        r=proof.get(row["chapter_id"])
        if not r or "error" in r or time.time()-r["at"]>86400:continue
        meta=current if mid in focus else original
        if time.time()-meta["time"]>86400:continue
        item=candidate(src,meta,row,r if "metadata" in r else None)
        if not item or item[0]!=r["fp"]:continue
        fp,payload,t,ids,ch,ps=item
        if len(ps)!=len(r["pages"]) or r["poster"]["url"] not in payload["posters"] or r["banner"]["url"] not in payload["banners"]:continue
        if db.execute("SELECT 1 FROM titles WHERE manga_id=?",(mid,)).fetchone():continue
        slot=(mid,ch["volume"],float(ch["chapter_number"]))
        shared=len(seen.intersection(r["pages"]))
        if slot in occupied or shared:
            conflicts.append(dict(manga_id=mid,chapter_id=ch["chapter_id"],volume=ch["volume"],
                chapter=ch["chapter_number"],shared_pages=shared,occupied=slot in occupied))
            continue
        occupied.add(slot)
        seen.update(r["pages"])
        grouped.setdefault(mid,[]).append((ch,ps,t,ids,r))
    for mid,items in grouped.items():
        items.sort(key=lambda i:(int(i[0]["volume"]),float(i[0]["chapter_number"])))
        ch,ps,t,ids,r=items[0]
        n=len(items)
        poster=r["poster"]["url"]
        banner=r["banner"]["url"]
        t.update(sources="mangadex",source_count=1,primary_poster=poster,primary_banner=banner,primary_banner_source="checked artwork",has_real_wide_banner=1,poster_as_banner_fallback="",fallback_poster_count=0,fallback_banner_count=0,saved_chapters=n,chapters_with_images=n,saved_image_urls=sum(len(i[1]) for i in items))
        add(db,"titles",t)
        add(db,"mappings",dict(manga_id=mid,sources="mangadex",source_count=1,mangadex_url="https://mangadex.org/title/"+ids["mangadex_id"],**ids))
        add(db,"media_assets",dict(manga_id=mid,primary_poster=poster,primary_banner=banner,primary_banner_source="checked artwork",has_real_wide_banner=1,fallback_posters_json="[]",fallback_banners_json="[]"))
        vols={}
        for ch,ps,*_ in items:
            add(db,"chapters",ch)
            for p in ps:add(db,"chapter_images",p)
            vols.setdefault(ch["volume"],[]).append(ch)
        for v,cs in vols.items():
            add(db,"volumes",dict(manga_id=mid,volume=v,vol_sort=int(v),chapter_count=len(cs),readable_count=len(cs),first_ch=float(cs[0]["chapter_number"]),last_ch=float(cs[-1]["chapter_number"]),pages_total=sum(c["pages"] for c in cs)))
        add(db,"chapter_completeness",dict(manga_id=mid,catalog_tier="VERIFIED_PARTIAL",tier_reason="Only listed chapters verified. Series coverage incomplete.",publish_ready=1,saved_chapters=n,readable_chapters=n,unique_numbered_chapters=n,volume_count=len(vols),has_ids=1,has_poster=1,has_real_wide_banner=1,pages_coverage_pct=100))
        db.execute("INSERT INTO manga_fts SELECT manga_id,title,title_en,title_romaji,title_native,synonyms,author,genres FROM titles WHERE manga_id=?",(mid,))
        checked=min((current if mid in focus else original)["time"],min(i[4]["at"] for i in items))
        db.execute("INSERT INTO verified VALUES(?,?,?)",(mid,r["fp"],int(checked)))
        db.execute("INSERT INTO verified_ids VALUES(?,?)",(mid,"{}"))
    (out/"main_chapter_conflicts.json").write_text(json.dumps(conflicts,indent=2),encoding="utf8")
    return len(grouped)

def run():
    src=sqlite3.connect((out/"catalog_master.db").as_uri()+"?mode=ro",uri=True,timeout=30)
    src.row_factory=sqlite3.Row
    src.execute("pragma temp_store=memory")
    rows=src.execute(query).fetchall()
    meta=json.loads(source.read_text())
    checked=set()
    existing=set()
    if cache.exists():
        for line in cache.read_text().splitlines():
            r=json.loads(line)
            if time.time()-r["at"]<86400 and r.get("error")!="image check failed":
                checked.add(r["cid"])
                if "error" not in r:existing.add(r["mid"])
    tasks=[r for r in rows if r["chapter_id"] in meta["chapters"] and r["chapter_id"] not in checked]
    tasks.sort(key=lambda r:(r["pages"]<4,r["pages"]))
    ranks=Counter()
    def priority(r):
        rank=ranks[r["manga_id"]]
        ranks[r["manga_id"]]+=1
        return (r["pages"]<4,rank,r["manga_id"] in existing,r["pages"])
    tasks.sort(key=priority)
    attempts=0
    for row in tasks:
        item=candidate(src,meta,row)
        if not item:continue
        fp,payload,*_=item
        attempts+=1
        try:
            r=json.loads(subprocess.check_output(["node",str(out.parent/"scripts/live/check_images.mjs")],input=json.dumps(payload).encode(),timeout=300))
        except subprocess.SubprocessError:r={"error":"image check failed"}
        if "timeout" in r.get("error","").lower():
            time.sleep(2)
            try:
                r=json.loads(subprocess.check_output(["node",str(out.parent/"scripts/live/check_images.mjs")],input=json.dumps(payload).encode(),timeout=300))
            except subprocess.SubprocessError:r={"error":"image check failed"}
        r.update(cid=row["chapter_id"],mid=row["manga_id"],fp=fp,at=time.time())
        with cache.open("a",encoding="utf8") as f:print(json.dumps(r),file=f)
        print(attempts,r["mid"],r.get("error","passed"),flush=True)
        if "--publish" in sys.argv and attempts%12==0:
            refresh()
        if attempts>=int(sys.argv[1]) or time.time()-meta["time"]>82800:break
    if "--publish" in sys.argv:refresh()

def refresh():
    for script in ("tools/verify_main.py","pipeline/export_anihosts_bundle.py"):
        subprocess.run([sys.executable,"-B",str(out.parent/"scripts"/script)],check=True)
if __name__=="__main__":run()



