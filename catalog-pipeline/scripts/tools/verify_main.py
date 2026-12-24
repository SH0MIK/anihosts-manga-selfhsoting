"""Publish a separate fail-closed snapshot. Never mutate the working catalogue."""
import hashlib,json,os,sqlite3,subprocess,sys,time
from pathlib import Path
from collections import Counter

root=Path(__file__).resolve().parents[2]
out=root/"output"
review=out/"catalog_reviews.json"
target=out/"main_verified.db"

def require(test,reason):
    if not test: raise ValueError(reason)

def ordered(t,chapters,images,volumes):
    require(len(chapters)==t["saved_chapters"]==t["total_chapters"]>0,"unknown or incomplete chapter total")
    require(len(volumes)==t["total_volumes"]>0,"unknown or incomplete volume total")
    require(len({(c["source"],c["language"]) for c in chapters})==1,"mixed editions")
    groups={}
    for p in images:
        groups.setdefault((p["source"],p["chapter_id"]),[]).append(p)
    require(len(groups)==len(chapters) and len({p["image_url"] for p in images})==len(images),"duplicate or orphan pages")
    urls=[]
    prev=0
    for i,c in enumerate(chapters,1):
        vol=int(c["volume"])
        require(vol in (prev,prev+1) and vol>0 and float(c["chapter_number"])==i,"volume or chapter sequence")
        prev=vol
        ps=groups.pop((c["source"],c["chapter_id"]),[])
        require(c["language"] and c["has_images"] and len(ps)==c["pages"]==c["image_count"]>0,"chapter size")
        for j,p in enumerate(ps,1):
            require(p["volume"]==c["volume"] and p["chapter_number"]==c["chapter_number"] and p["page_no"]==j and p["image_url"],"wrong volume or page")
            urls.append(p["image_url"])
    require(len(urls)==t["saved_image_urls"] and prev==len(volumes),"page or volume count")
    for i,v in enumerate(volumes,1):
        cs=[c for c in chapters if int(c["volume"])==i]
        require(int(v["volume"])==i and len(cs)==v["chapter_count"] and sum(c["pages"] for c in cs)==v["pages_total"],"volume mismatch")
    return urls

def main():
    src=sqlite3.connect((out/"catalog_master.db").as_uri()+"?mode=ro",uri=True)
    src.row_factory=sqlite3.Row
    src.execute("PRAGMA temp_store=MEMORY")

    query="""SELECT t.* FROM titles t JOIN mappings m USING(manga_id)
        JOIN chapter_completeness cc USING(manga_id)
        WHERE lower(t.type) IN ('manga','manhwa','manhua','webtoon','one-shot','comic')
        AND m.mal_id>0 AND t.manga_id='mal_'||m.mal_id AND t.saved_chapters>0
        AND t.chapters_with_images=t.saved_chapters AND t.saved_chapters=t.total_chapters
        AND t.total_volumes=cc.volume_count AND cc.volume_count>0 AND cc.gap_count=0
        AND cc.starts_at_one AND cc.canonical_expected=t.saved_chapters
        AND (length(t.primary_banner)>0 OR t.fallback_banner_count>0)
        AND (length(t.primary_poster)>0 OR t.fallback_poster_count>0)
        AND NOT EXISTS(SELECT 1 FROM franchise_members f WHERE f.manga_id=t.manga_id AND f.is_official=0)
        ORDER BY t.saved_chapters,t.manga_id"""
    candidates=src.execute(query).fetchall()
    print("Candidates",len(candidates),flush=True)
    db=sqlite3.connect(":memory:")
    tables=["titles","mappings","media_assets","chapter_completeness","chapters","chapter_images","volumes","franchises","franchise_members","manga_fts","audit","tapas_links","lunarx_links"]
    for name in tables:
        ddl=src.execute("SELECT sql FROM sqlite_master WHERE name=?",(name,)).fetchone()
        if ddl: db.execute(ddl[0])
    db.execute("CREATE UNIQUE INDEX unique_mal ON mappings(mal_id)")
    db.execute("CREATE TABLE verified(manga_id TEXT PRIMARY KEY, fingerprint TEXT, checked_at INTEGER)")
    reviews=json.loads(review.read_text(encoding="utf8")) if review.exists() else {}
    report={}
    previous=out/"main_validation.json"
    old=json.loads(previous.read_text(encoding="utf8"))["candidates"] if previous.exists() else {}
    sourcefile=out/"main_source_checks.json"
    checks_by_id=json.loads(sourcefile.read_text(encoding="utf8")) if sourcefile.exists() else {}
    db.execute("CREATE TABLE verified_ids(manga_id TEXT PRIMARY KEY, ids TEXT)")
    seen=set()
    checks=0
    max_checks=int(sys.argv[1]) if len(sys.argv)>1 else 0
    progress=out/"main_check_progress.jsonl"
    resume={}
    if max_checks and "--resume" in sys.argv and progress.exists():
        resume={r["id"]:r for r in map(json.loads,progress.read_text(encoding="utf8").splitlines())}
    elif max_checks:
        progress.write_text("",encoding="utf8")
    for t in candidates:
        mid=t["manga_id"]
        record=report[mid]={"title":t["title"]}
        def rows(table,order=""):
            return [dict(r) for r in src.execute("SELECT * FROM "+table+" WHERE manga_id=? "+order,(mid,))]
        try:
            src.execute("BEGIN")
            mapping=rows("mappings")[0]
            cs=rows("chapters","ORDER BY CAST(volume AS INTEGER),CAST(chapter_number AS REAL)")
            ps=rows("chapter_images","ORDER BY CAST(volume AS INTEGER),CAST(chapter_number AS REAL),page_no")
            vs=rows("volumes","ORDER BY vol_sort")
            urls=ordered(t,cs,ps,vs)
            media=rows("media_assets")[0]
            links={k:rows(k) for k in ("lunarx_links","tapas_links","provider_fallbacks") if src.execute("SELECT 1 FROM sqlite_master WHERE name=?",(k,)).fetchone()}
            src.rollback()
            evidence=[dict(t),mapping,links,cs,vs,ps,media]
            fp=hashlib.sha256(json.dumps(evidence,sort_keys=True).encode()).hexdigest()
            record["fingerprint"]=fp
            before=old.get(mid,{})
            if before.get("fingerprint")==fp:
                record["previous_check"]=before.get("previous_check",before["status"])
            source=checks_by_id.get(mapping["mangadex_id"])
            record["source"]=source
            if source:
                for col,k in [("mal_id","mal"),("anilist_id","anilist")]:
                    if source[k] and mapping[col]:
                        require(str(mapping[col])==str(source[k]),"conflicting "+k+" ID")
                for col,k in [("total_chapters","chapter"),("total_volumes","volume")]:
                    if source[k]:
                        require(float(source[k])==t[col],"conflicting "+k+" total")
            extras={x["provider"]:x["title_id"] for x in links.get("provider_fallbacks",[])}
            for provider in ("lunarx","tapas"):
                for x in links.get(provider+"_links",[]): extras[provider]=x[provider+"_id"]
            approval=reviews.get(mid,{})
            if approval.get("anicore_id") and approval.get("anicore_source"):
                extras["anicore"]=str(approval["anicore_id"])
            record["additional_ids"]=extras
            approved=approval.get("fingerprint")==fp and all(approval.get(k) is True for k in ("ids_checked","volumes_checked","art_and_pages_checked"))

            require(source and str(source["mal"])==str(mapping["mal_id"]) and source["chapter"] and source["volume"],"missing independent source totals or MAL link")
            require(sourcefile.stat().st_mtime>time.time()-86400,"stale source check")
            if not approved and record.get("previous_check") in ("duplicate page content","page: blank or low detail") and "--retry" not in sys.argv:
                raise ValueError(record["previous_check"])
            require(approved or checks<max_checks,"awaiting independent mapping and volume review")
            prior=resume.get(mid,{})
            if not approved and prior.get("fingerprint")==fp and prior.get("status") in ("page: blank or low detail","duplicate page content"):
                raise ValueError(prior["status"])
            checks+=1
            payload=dict(pages=urls,posters=[t["primary_poster"],*json.loads(media["fallback_posters_json"] or "[]")],banners=[t["primary_banner"],*json.loads(media["fallback_banners_json"] or "[]")])
            result=json.loads(subprocess.check_output(["node",str(root/"scripts/live/check_images.mjs")],input=json.dumps(payload).encode()))
            require("error" not in result,result.get("error"))
            record["image_check"]=result
            require(approved and approval.get("additional_ids",{})==extras and approval.get("image_check")==result,"awaiting independent mapping, volume and image review")
            require(not seen.intersection(result["pages"]),"shared page content")
            seen.update(result["pages"])
            title=dict(t)
            for obj in (title,media):
                if obj["primary_banner"]!=result["banner"]["url"]: obj["primary_banner_source"]="verified fallback"
                obj.update(primary_poster=result["poster"]["url"],primary_banner=result["banner"]["url"],has_real_wide_banner=1,poster_as_banner_fallback="")
            title.update(fallback_poster_count=0,fallback_banner_count=0)
            media.update(fallback_posters_json="[]",fallback_banners_json="[]")
            cc=rows("chapter_completeness")[0]
            cc.update(publish_ready=1,has_poster=1,has_real_wide_banner=1,catalog_tier="VERIFIED",tier_reason="Verified snapshot")
            for name,items in [("titles",[title]),("mappings",[mapping]),("media_assets",[media]),("chapter_completeness",[cc]),("chapters",cs),("chapter_images",ps),("volumes",vs),("lunarx_links",links.get("lunarx_links",[])),("tapas_links",links.get("tapas_links",[]))]:
                for item in items:
                    db.execute(f"INSERT INTO {name} VALUES("+",".join("?" for _ in item)+")",tuple(item.values()))
            db.execute("INSERT INTO manga_fts SELECT manga_id,title,title_en,title_romaji,title_native,synonyms,author,genres FROM titles WHERE manga_id=?",(mid,))
            db.execute("INSERT INTO verified_ids VALUES(?,?)",(mid,json.dumps(extras)))
            db.execute("INSERT INTO verified VALUES(?,?,?)",(mid,fp,int(time.time())))
            record["status"]="verified"
        except subprocess.SubprocessError:
            src.rollback()
            record["status"]="image checker failed or timed out"
        except (ValueError,TypeError,IndexError) as e:
            src.rollback()
            record["status"]=str(e)
        if max_checks:
            with progress.open("a",encoding="utf8") as log:
                print(json.dumps({"id":mid,**record}),file=log)
    counts=Counter(r["status"] for r in report.values())
    from partial_verified import publish
    partial=publish(src,db,seen) or 0
    counts["verified_partial"]=partial
    n=counts["verified"]+partial
    audit=dict(total_unique_manga=n,publish_ready_total=n,posters_covered=n,real_wide_banners=n,verified_snapshot=1,
               total_verified_chapters=db.execute("SELECT count(*) FROM chapters").fetchone()[0],
               total_verified_image_urls=db.execute("SELECT count(*) FROM chapter_images").fetchone()[0])
    db.executemany("INSERT INTO audit VALUES(?,?)",[(k,str(v)) for k,v in audit.items()])
    db.commit()
    src.close()
    tmp=target.with_suffix(f".{os.getpid()}.tmp")
    file=sqlite3.connect(tmp)
    db.backup(file)
    file.close()
    # Windows can hold a read handle during a dashboard request.
    for attempt in range(30):
        try:
            os.replace(tmp,target)
            break
        except PermissionError:
            if attempt==29:raise
            time.sleep(.2)
    (out/"main_validation.json").write_text(json.dumps(dict(counts=counts,candidates=report),indent=2),encoding="utf8")
    print(counts)

if __name__=="__main__": main()






