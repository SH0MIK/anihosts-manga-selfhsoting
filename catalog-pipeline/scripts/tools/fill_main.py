from pathlib import Path
import concurrent.futures as futures
import json,os,sqlite3,subprocess,time
from collections import defaultdict
from partial_sources import metadata,query,out
from partial_verified import candidate,refresh,cache

status_file=out/"main_backfill_status.json"
report=out/"main_backfill_by_title.json"
main=out/"main_verified.db"
def read(path):
    db=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=30)
    db.row_factory=sqlite3.Row
    db.execute("pragma temp_store=memory")
    return db

def write(path,value):
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value,indent=2),encoding="utf8")
    for i in range(10):
        try:
            os.replace(tmp,path)
            return
        except PermissionError:time.sleep(.3)
    raise PermissionError(path)

def validate(item):
    r,fp,payload=item
    try:
        result=json.loads(subprocess.check_output(["node",str(out.parent/"scripts/live/check_images.mjs")],
            input=json.dumps(payload).encode(),timeout=300))
    except (subprocess.SubprocessError,ValueError) as e:
        result={"error":str(type(e).__name__)}
    result.update(mid=r["manga_id"],cid=r["chapter_id"],fp=fp,at=time.time())
    return result

def main_run():
    start=time.time()
    meta=metadata()
    if start-meta["time"]>82800:raise RuntimeError("Refresh chapter metadata first")
    current=read(main)
    focus={r["manga_id"]:dict(id=r["manga_id"],title=r["title"],published=r["saved_chapters"],verified_now=0,failed=0)
           for r in current.execute("select manga_id,title,saved_chapters from titles")}
    existing={r[0] for r in current.execute("select chapter_id from chapters")}
    current.close()
    if not focus: raise RuntimeError("No main titles available")
    src=read(out/"catalog_master.db")
    by_title=defaultdict(list)
    seen=set(existing)
    for row in src.execute(query).fetchall():
        mid=row["manga_id"]
        if mid not in focus or row["chapter_id"] in seen:continue
        if row["chapter_id"] not in meta["chapters"]:continue
        seen.add(row["chapter_id"])
        by_title[mid].append(row)
    pending=[]
    recent={}
    if cache.exists():
        for line in cache.read_text(encoding="utf8").splitlines():
            try:record=json.loads(line)
            except ValueError:continue
            recent[record["cid"]]=record
    for mid in sorted(focus,key=lambda m:(len(by_title[m]),m)):
        entries=by_title[mid]
        stats=focus[mid]
        stats["available_candidates"]=len(entries)
        stats["staging"]=src.execute("SELECT count(*) FROM chapters WHERE manga_id=?",(mid,)).fetchone()[0]
        pending.extend(sorted(entries,key=lambda r:(int(float(r["volume"])),float(r["chapter_number"]))))
    state=dict(pid=os.getpid(),started=start,phase="checking",titles=len(focus),published_before=len(existing),total=len(pending),attempted=0,passed=0,held=0,failed=0)
    def progress():
        state["updated"]=time.time()
        db=read(main)
        state["published"]=db.execute("select count(*) from chapters").fetchone()[0]
        state["pages"]=db.execute("select count(*) from chapter_images").fetchone()[0]
        db.close()
        write(status_file,state)
        write(report,focus)
    progress()
    print(state,flush=True)
    def tasks():
        for row in pending:
            if time.time()-meta["time"]>=82800:
                state["phase"]="source refresh needed"
                break
            item=candidate(src,meta,row)
            if not item:
                state["held"]+=1
                continue
            previous=recent.get(row["chapter_id"])
            if previous and previous["fp"]==item[0] and start-previous["at"]<43200 and (
                    "error" not in previous or previous["error"] in ("duplicate page content","page: blank or low detail")):
                state["held"]+=1
                continue
            yield row,item[0],item[1]
    todo=iter(tasks())
    last=time.time()
    # Include validated work saved immediately before a restart.
    dirty=1 if cache.exists() and cache.stat().st_mtime>main.stat().st_mtime else 0
    with futures.ThreadPoolExecutor(max_workers=2) as pool:
        jobs=set()
        while True:
            while len(jobs)<2:
                job=next(todo,None)
                if job is None:break
                jobs.add(pool.submit(validate,job))
            if not jobs:break
            done,jobs=futures.wait(jobs,return_when=futures.FIRST_COMPLETED)
            for job in done:
                result=job.result()
                with cache.open("a",encoding="utf8") as log:print(json.dumps(result),file=log)
                state["attempted"]+=1
                failed="error" in result
                state["failed" if failed else "passed"]+=1
                focus[result["mid"]]["failed" if failed else "verified_now"]+=1
                dirty+=int(not failed)
                print(state["attempted"],result["mid"],result.get("error","ok"),flush=True)
            if dirty and (dirty>=20 or time.time()-last>=120 or state["published"]==len(existing) and dirty>=5):
                state["phase"]="publishing"
                progress()
                refresh()
                last=time.time()
                dirty=0
                state["phase"]="checking"
            progress()
    if dirty:refresh()
    if state["phase"]=="checking":state["phase"]="finished"
    progress()
    src.close()

if __name__=="__main__":
    import msvcrt
    with (out/"main_backfill.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        main_run()
