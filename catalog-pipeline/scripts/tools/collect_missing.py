"""Fill known empty page sets from public MangaDex chapter metadata on already verified titles."""
import json,os,re,subprocess,time
from collections import Counter
from partial_sources import get,metadata,out,missing_query
from partial_verified import candidate,extra_records,supplement_file,refresh
from fill_main import read,main,validate,write

def fetch_pages(row,detail):
    cid=row["chapter_id"]
    attrs=detail["attributes"]
    owners=[x["id"] for x in detail["relationships"] if x["type"]=="manga"]
    if owners!=[row["mangadex_id"]] or attrs.get("externalUrl"):return
    metadata=dict(owner=owners[0],language=attrs["translatedLanguage"],chapter=attrs["chapter"],
                  volume=attrs["volume"],pages=attrs["pages"])
    if any(metadata[k]!=row[col] for k,col in (("language","language"),("chapter","chapter_number"),("volume","volume"),("pages","pages"))):return
    if not re.fullmatch("[0-9a-f-]{36}",cid) or detail["id"]!=cid:return
    data=json.loads(subprocess.check_output(["curl.exe","-fsS","--max-time","18","https://api.mangadex.org/at-home/server/"+cid]))
    base=data.get("baseUrl","")
    ch=data.get("chapter",{})
    names=ch.get("data") or []
    digest=ch.get("hash","")
    if data.get("result")!="ok" or not re.fullmatch(r"https://[a-zA-Z0-9.-]+[.]mangadex[.]network",base):return
    if len(names)!=metadata["pages"] or len(names)!=len(set(names)) or not re.fullmatch("[0-9a-f]{32}",digest):return
    if not all(re.fullmatch(r"[a-zA-Z0-9_-]+[.](?:jpg|jpeg|png|webp)",n,re.I) for n in names):return
    return dict(mid=row["manga_id"],cid=cid,metadata=metadata,hash=digest,urls=[base+"/data/"+digest+"/"+n for n in names])

def publish_if_idle():
    # The page verifier publishes both queues while it holds this lock.
    import msvcrt
    with (out/"main_backfill.lock").open("a+b") as lock:
        lock.seek(0)
        try:msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:return
        refresh()

def run():
    db=read(out/"catalog_master.db")
    meta=metadata()
    verified=read(main)
    ids={r[0] for r in verified.execute("SELECT manga_id FROM titles")}
    occupied={tuple(r) for r in verified.execute("SELECT manga_id,volume,chapter_number FROM chapters")}
    verified.close()
    done=extra_records()
    tasks=[]
    for row in db.execute(missing_query).fetchall():
        mid=row["manga_id"]
        if mid not in ids or row["chapter_id"] in done or (mid,row["volume"],row["chapter_number"]) in occupied:continue
        m=meta["manga"].get(row["mangadex_id"])
        if not m or str(m["links"].get("mal"))!=str(row["mal_id"]):continue
        tasks.append(row)
    # Start with the earliest numbered chapters across these titles.
    tasks.sort(key=lambda r:(float(r["volume"]),float(r["chapter_number"]),r["pages"]))
    reasons=Counter()
    status=dict(pid=os.getpid(),total=len(tasks),attempted=0,passed=0,held=0,phase="checking",reasons=reasons)
    def checkpoint():write(out/"missing_pages_status.json",dict(status,updated=time.time()))
    checkpoint()
    failures=dirty=0
    last=time.time()
    for pos in range(0,len(tasks),40):
        batch=tasks[pos:pos+40]
        try:
            details={x["id"]:x for x in get("chapter",[r["chapter_id"] for r in batch])}
        except (subprocess.CalledProcessError,ValueError,KeyError):
            status["phase"]="provider unavailable"
            checkpoint()
            return
        for row in batch:
            if dirty and (dirty>=20 or time.time()-last>=120):
                publish_if_idle()
                dirty=0
                last=time.time()
            if time.time()-meta["time"]>82800:
                status["phase"]="source refresh needed"
                checkpoint()
                return
            status["attempted"]+=1
            entry=None
            reason="missing metadata"
            slot=(row["manga_id"],row["volume"],row["chapter_number"])
            if slot in occupied:
                reason="alternate edition"
            elif row["chapter_id"] in details:
                time.sleep(1.6)
                reason="source mismatch"
                try:
                    entry=fetch_pages(row,details[row["chapter_id"]])
                    failures=0
                except (subprocess.CalledProcessError,ValueError,KeyError):
                    reason="provider error"
                    failures+=1
                    if failures>=3:
                        status["phase"]="provider unavailable"
                        checkpoint()
                        return
            item=candidate(db,meta,row,entry) if entry else None
            if entry and not item:reason="mapping mismatch"
            if item:
                result=validate((row,item[0],item[1]))
                reason=result.get("error")
                if "error" not in result:
                    with supplement_file.open("a",encoding="utf8") as stream:
                        print(json.dumps({**entry,**result}),file=stream)
                    status["passed"]+=1
                    dirty+=1
                    occupied.add(slot)
                    print(row["manga_id"],row["volume"],row["chapter_number"],row["pages"],flush=True)
            if reason:reasons[reason]+=1
            status["held"]=status["attempted"]-status["passed"]
            checkpoint()
    if dirty:publish_if_idle()
    db.close()
    status["phase"]="finished"
    checkpoint()
if __name__=="__main__":
    import msvcrt
    with (out/"missing_pages.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        run()
