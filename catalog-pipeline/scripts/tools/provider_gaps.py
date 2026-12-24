"""Target missing public metadata. Keep source episode counts separate from imported chapters."""
import concurrent.futures, csv, html, io, json, re, sqlite3, struct, subprocess, sys, zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from config import INPUT_DIR
out=Path(__file__).resolve().parents[2]/"output"
dest=next((Path(arg) for arg in sys.argv[1:] if not arg.startswith("--")),out)
db=sqlite3.connect((dest/"catalog_master.db").resolve().as_uri()+"?mode=rw",uri=True,timeout=45)
db.row_factory=sqlite3.Row
cache=out/"provider_gaps.json"
saved=json.loads(cache.read_text(encoding="utf8")) if cache.exists() else {}

def get(url,image=False):
    args=["curl.exe","-fs","--max-time","18","--max-filesize","5000000"]
    if image: args+=["--range","0-65535"]
    p=subprocess.run(args+[url],stdout=subprocess.PIPE)
    return p.stdout if not p.returncode else b""

def dimensions(url):
    b=get(url,True)
    if len(b)>=30 and b[:4]==b"RIFF" and b[8:12]==b"WEBP":
        if b[12:16]==b"VP8X":
            return 1+int.from_bytes(b[24:27],"little"),1+int.from_bytes(b[27:30],"little")
        if b[12:16]==b"VP8 " and b[23:26]==bytes.fromhex("9d012a"):
            return tuple(v & 16383 for v in struct.unpack("<HH",b[26:30]))
        if b[12:16]==b"VP8L" and b[20]==47:
            bits=int.from_bytes(b[21:25],"little")
            return (bits & 16383)+1,((bits>>14)&16383)+1
    if b.startswith(b"\x89PNG") and len(b)>=24:
        w,h=struct.unpack(">II",b[16:24])
    elif b.startswith(b"\xff\xd8"):
        i=2
        while i+9<len(b) and b[i]==255:
            if b[i+1] in (192,193,194):
                h,w=struct.unpack(">HH",b[i+5:i+9])
                break
            i+=2+int.from_bytes(b[i+2:i+4],"big")
        else: return None
    else: return None
    return w,h

def load(row):
    src,ref,mid,title,poster,banner,url=row
    item=dict(source=src,ref=ref,mid=mid,title=title)
    if src=="tapas":
        p=subprocess.run(["curl.exe","-fs","--max-time","12","-o","NUL","-w","%{redirect_url}","https://tapas.io/series/"+ref+"/info"],capture_output=True,text=True)
        if not re.fullmatch(r"https://tapas[.]io/series/[a-zA-Z0-9_-]+/info",p.stdout): return
        page=get(p.stdout).decode("utf8","replace")
        og=re.search(r'<meta property="og:title" content="([^"]+)"',page)
        if not og or "Age Verification" in page: return
        expected="Read "+title+" | Tapas Web Comics"
        if html.unescape(og[1]).strip().casefold()!=expected.casefold() and 'data-series-id="'+ref+'"' not in page: return
        match=re.search(r'<div class="thumb">\s*<img src="([^"]+)" alt="([^"]+)"',page)
        if not match or html.unescape(match[2]).strip().casefold()!=title.strip().casefold(): return
        count=re.search(r'class="episode-cnt">([\d,]+) episode',page,re.I)
        if count: item["episode_total"]=int(count[1].replace(",",""))
        url=match[1] if not poster else ""
    if url and re.fullmatch(r"https://(?:us-a[.]tapas[.]io|m[.]media-amazon[.]com|vault[.]lunarx[.]cz|cmoa[.]akamaized[.]net|cdn[.]mangaupdates[.]com|res[.]booklive[.]jp|s[.]mfcdn[.]nl)/[^\s?#]+",url):
        size=dimensions(url)
        if size:
            w,h=size
            item["size"]=size
            if not poster and w>=120 and 0.45<=w/h<=0.89: item["poster"]=url
            elif not banner and w>=640 and 1.8<=w/h<=3.5: item["banner"]=url
    return item if any(k in item for k in ("episode_total","poster","banner")) else None

if "--live" in sys.argv:
    tasks=[]
    previous={x["manga_id"]:x for x in json.loads((out/"lunarx_previous_art.json").read_text(encoding="utf8"))} if "--changed" in sys.argv else {}
    lx={x["manga_id"]:x for x in json.loads((out/"lunarx_safe.json").read_text())}
    archives={}
    for src,file in [("mangafire","mangafire-20261223-1917.zip"),("baetoon","baetoon-all-in-one.zip")]:
        with zipfile.ZipFile(INPUT_DIR/file) as z:
            archives[src]={x["titleId"]:x for x in csv.DictReader(io.TextIOWrapper(z.open("titles.csv"),encoding="utf-8-sig"))}
    for src,table,ref,title in [("tapas","tapas_links","tapas_id","l.title"),("lunarx","lunarx_links","lunarx_id","l.title"),("mangafire","provider_fallbacks","title_id","t.title"),("baetoon","provider_fallbacks","title_id","t.title")]:
        q=f"""SELECT l.{ref},t.manga_id,{title},t.primary_poster,t.primary_banner,t.saved_chapters,t.chapters_with_images
              FROM {table} l JOIN titles t USING(manga_id)"""
        if src in archives: q+=" WHERE l.provider='"+src+"'"
        for rid,mid,name,poster,banner,ch,imgs in db.execute(q):
            if ch and ch==imgs: continue
            if "--covers-only" in sys.argv and (src!="lunarx" or poster): continue
            old=saved.get(src+":"+rid,{})
            if src=="tapas":
                if (poster and ch) or (old.get("episode_total") and (poster or old.get("poster"))): continue
                url=""
            elif src=="lunarx":
                x=lx.get(rid,{})
                if x.get("title")!=name: continue
                if rid in previous and all(previous[rid].get(k)==x.get(k) for k in ("cover_url","banner_url")): continue
                url=(x.get("cover_url") if not poster else x.get("banner_url") if not banner else "")
                if not url or url==poster or url==banner: continue
            else:
                x=archives[src].get(rid,{})
                url=x.get("bannerUrl") if not banner and x.get("bannerIsSeparate")=="true" else ""
                if not url or url==poster or url==banner: continue
            tasks.append((src,rid,mid,name,poster,banner,url))
        print(src,"targets",sum(t[0]==src for t in tasks),flush=True)
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for i,item in enumerate(pool.map(load,tasks),1):
            if item:
                k=item["source"]+":"+item["ref"]
                saved[k]={**saved.get(k,{}),**item}
            if i%20==0 or i==len(tasks):
                temp=cache.with_suffix(".tmp")
                temp.write_text(json.dumps(saved,indent=2),encoding="utf8")
                temp.replace(cache)
                print(i,len(saved),flush=True)

db.execute("BEGIN IMMEDIATE")
db.execute("CREATE TABLE IF NOT EXISTS provider_counts(manga_id TEXT, provider TEXT, ref TEXT, episode_total INTEGER, PRIMARY KEY(provider,ref))")
added=0
for x in saved.values():
    mid,src,rid=x["mid"],x["source"],x["ref"]
    table,col={"tapas":("tapas_links","tapas_id"),"lunarx":("lunarx_links","lunarx_id"),"mangafire":("provider_fallbacks","title_id"),"baetoon":("provider_fallbacks","title_id")}[src]
    if not db.execute(f"SELECT 1 FROM {table} WHERE manga_id=? AND {col}=?"+(" AND provider=?" if table=="provider_fallbacks" else ""),(mid,rid,src) if table=="provider_fallbacks" else (mid,rid)).fetchone(): continue
    if x.get("episode_total"):
        db.execute("INSERT OR IGNORE INTO provider_counts VALUES(?,?,?,?)",(mid,src,rid,x["episode_total"]))
    for kind in ("poster","banner"):
        if not x.get(kind): continue
        extra=",has_real_wide_banner=1,primary_banner_source=?" if kind=="banner" else ""
        args=(x[kind],src,mid) if extra else (x[kind],mid)
        if not db.execute(f"UPDATE titles SET primary_{kind}=?{extra} WHERE manga_id=? AND trim(coalesce(primary_{kind},''))=''",args).rowcount: continue
        db.execute(f"UPDATE media_assets SET primary_{kind}=?{extra} WHERE manga_id=? AND trim(coalesce(primary_{kind},''))=''",args)
        flag="has_poster" if kind=="poster" else "has_real_wide_banner"
        db.execute(f"UPDATE chapter_completeness SET {flag}=1 WHERE manga_id=?",(mid,))
        added+=1
db.execute("UPDATE audit SET value=(SELECT count(*) FROM titles WHERE length(primary_poster)>0) WHERE key='posters_covered'")
db.execute("UPDATE audit SET value=(SELECT count(*) FROM titles WHERE has_real_wide_banner=1) WHERE key='real_wide_banners'")
db.commit()
print("new art",added,"series counts",db.execute("SELECT count(*) FROM provider_counts").fetchone()[0])





