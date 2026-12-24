"""Local-only collection and streaming CSV export. No disk writes or publication."""
import asyncio
import csv
import io
import json
import marshal
import re
import sqlite3
import sys
import threading
import time
import zlib
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

from aiohttp import web

ROOT = Path(__file__).resolve().parents[3]
PIPE = ROOT / "catalog-pipeline"
OUT = PIPE / "output"
sys.path[:0] = [str(ROOT), str(PIPE / "scripts/tools")]
import fanfox_mangakatana as mega
import trio_metadata as trio
import reading_priority
import tracker_state
import session_main
import atsu_main
import atsu_priority
import tracker_export
import source_pool

SAVED = ("kuroiru", "comick", "kitsu", "mangabaka", "mangadot", "aniworks",
         "animeplanet", "webtoons", "mangadex", "lunarx", "mangafire", "baetoon", "tapas")
LISTINGS = ("Chikari", "LinkManga", "MangaGo")
SITES = trio.SITES + SAVED + LISTINGS
BASE = ("source", "series_id", "mal_id", "title")
CH = ("chapter_id", "chapter_number", "volume", "language")
HEADERS = {
    "titles": BASE + ("type", "status", "year", "author", "genres", "description", "score", "views",
                      "reported_chapters", "indexed_chapters", "origin", "review"),
    "mappings": BASE + ("anilist_id", "kitsu_id", "mangadex_id", "mapping_state", "all_ids_json"),
    "posters": BASE + ("poster_url", "origin", "review"),
    "banners": BASE + ("banner_url", "origin", "review"),
    "chapters": BASE + CH + ("label", "chapter_url", "listed_pages", "url_count", "page_state"),
    "chapter_images": BASE + CH + ("page_index", "image_url", "page_state"),
}
MAX_BYTES = 370_000_000


class Packed:
    """Only compressed, process-local chapter dictionaries. Never load external blobs."""
    def __init__(self, chapters):
        self.count = len(chapters)
        self.covered = sum(c[7] > 0 for c in chapters.values())
        self.pages = sum(c[7] for c in chapters.values())
        self.data = zlib.compress(marshal.dumps(chapters), 1)

    def __len__(self):
        return self.count

    def unpack(self):
        return marshal.loads(zlib.decompress(self.data))

    def values(self):
        return self.unpack().values()



def readonly(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("PRAGMA query_only=ON")
    return db


def cell(v, field=None):
    if v is None:
        return ""
    # Opaque provider IDs can legitimately start with a dash. Do not alter a join key.
    if field in ("series_id","chapter_id") and isinstance(v,str) and re.fullmatch(r"-[a-zA-Z0-9_-]+",v):
        return v
    if isinstance(v, (dict, list)):
        return trio.encode(v)
    if isinstance(v, str) and (v.lstrip().startswith(("=", "+", "-", "@")) or v.startswith(("\t", "\r"))):
        return "'" + v
    return v


def chapter_key(c):
    def n(x):
        try:
            d = Decimal(str(x))
            return d if d.is_finite() else Decimal("Infinity")
        except InvalidOperation:
            return Decimal("Infinity")
    return (n(c[2]), n(c[1]), c[0])


def chapter(cid, number, volume, language, label, link, expected, pairs=(), problem=""):
    """Positions come from the source. Never renumber gaps or generate URLs."""
    pairs = sorted(pairs)
    if pairs and ([i for i, url in pairs] != list(range(1, len(pairs)+1))
                  or len({url for i, url in pairs}) != len(pairs)
                  or not all(trio.valid_url(url) or (
                      problem == "temporary source URLs" and urlsplit(url).hostname == "zjcdn.mangafox.me"
                      and urlsplit(url).scheme == "https" and not urlsplit(url).username
                      and not urlsplit(url).password) for i, url in pairs)):
        pairs, problem = [], "invalid sequence or URL"
    if not problem:
        if not pairs:
            problem = "missing pages"
        elif expected in ("", None):
            problem = "count unconfirmed"
        elif str(expected) != str(len(pairs)):
            problem = "count mismatch"
        else:
            problem = "indexed only"
    payload = zlib.compress(trio.encode(pairs).encode(), 1) if pairs else b""
    return (str(cid), number, volume, language, label, link, expected, len(pairs), problem, payload)


def source_csv(seed, stats=None):
    """Read the original export as one unit. Join on the full provider key."""
    def read(name):
        with (ROOT / (name + ".csv")).open(encoding="utf-8-sig", newline="") as handle:
            yield from csv.DictReader(handle)
    wanted = {}
    for t in read("titles"):
        sid = t["seriesId"]
        if sid in wanted or sid != t["slug"]:
            raise ValueError("duplicate series")
        if sid in seed and any(t.get(k) and seed[sid][i] and str(seed[sid][i])!=t[k]
                               for i,k in ((3,"malId"),(4,"anilistId"))):
            if stats is not None:
                stats["csv_held"]+=1
            continue
        if sid in seed and trio.key(t["title"]) == trio.key(seed[sid][2]):
            wanted[sid] = t
    chapters, pages = {}, defaultdict(list)
    for c in read("chapters"):
        sid, cid = key = c["seriesId"], c["chapterId"]
        if sid not in wanted:
            continue
        if key in chapters or sid != c["slug"] or c["url"] != f"{mega.AT_BASE}/read/{sid}/{cid}":
            raise ValueError("ambiguous release")
        chapters[key] = c
    for p in read("chapter_images"):
        key = p["seriesId"], p["chapterId"]
        if key[0] not in wanted:
            continue
        if key not in chapters or p["slug"] != key[0] or urlsplit(p["url"]).netloc != "cdn.atsu.moe":
            raise ValueError("orphan page")
        pages[key].append((int(p["pageIndex"]), p["url"]))
    for sid,t in wanted.items():
        result = {}
        for (series,cid),c in chapters.items():
            if series != sid:
                continue
            pairs = pages[series,cid]
            issue = "" if len(pairs) == int(c["imageCount"]) else "export count mismatch"
            result[cid] = chapter(cid,c["number"],c["volume"],c["language"],c["label"],c["url"],
                                  c["listedPages"],pairs,issue)
        if not t["chapterCount"].isdigit() or len(result) != int(t["chapterCount"]):
            if stats is None:
                raise ValueError("inconsistent series count")
            stats["csv_held"]+=1
            continue
        yield sid, result


def export_rows(snapshot, kind):
    for row, chapters in snapshot:
        site,sid,title,mal,al,poster,banner,raw = row
        prefix = (site,sid,mal,title)
        if kind in ("chapters","chapter_images"):
            for c in sorted(chapters.values(),key=chapter_key):
                if kind == "chapters":
                    yield prefix + c[:-1]
                elif c[-1]:
                    for i,url in json.loads(zlib.decompress(c[-1])):
                        yield prefix + c[:4] + (i,url,c[-2])
            continue
        m=json.loads(raw)
        origin=m.get("origin","")
        if kind=="titles":
            yield prefix + (m.get("type"),m.get("status"),m.get("year"),m.get("authors"),
                            m.get("genres"),m.get("synopsis"),m.get("rating"),m.get("views"),
                            m.get("total_chapters",m.get("listed_chapters")),len(chapters),origin,"staging")
        elif kind=="mappings":
            ids=m.get("ids",{})
            yield prefix + (al,ids.get("kitsu_id"),ids.get("mangadex_id"),
                            "candidate" if mal else "unmapped",ids)
        else:
            url=poster if kind=="posters" else banner
            yield prefix + (url,origin,"unverified" if url else "missing")


class Stopped(BaseException):
    pass


class Collector:
    def __init__(self):
        self.lock = threading.RLock()
        self.ready = threading.Event()
        self.ready.set()
        self.closed = False
        self.phase = "Idle"
        self.rows = {}
        self.pool = source_pool.Pool(self)
        self.stats = {s:Counter() for s in SITES}
        self.state = {s:"Waiting" for s in SITES}
        self.used = 0
        self.priority = reading_priority.read_priority()
        self.priority["blocked"] = set(self.priority["blocked"])
        self.atsu_ranks = {}
        self.allowed = set()
        self.started = None
        self.seed_ids = []
        self.workers = []
        self.blocked_sites=set()
        self.cards={}
        self.revisions=Counter()
        self.snapshot_cards=None
        self.verifications={}
        self.current={}
        self.queued=set()
        self.finished=set()
        self.resume_rows=[]
        self.tick=0
        self.main=session_main.SessionMain(self)

    def check(self):
        self.ready.wait()
        if self.closed:
            raise Stopped()

    def guard(self,site):
        self.check()
        if site in self.blocked_sites:
            raise Stopped()

    def status(self):
        with self.lock:
            return dict(phase=self.phase,started=self.started,bytes=self.used,main=self.main.status(),
                        sources=[dict(name=s,state=self.state[s],**self.stats[s]) for s in SITES])

    def lookup(self,site,sid):
        with self.lock:
            if site=="main":
                self.main.expire()
                return self.main.rows.get((site,sid))
            return self.rows.get((site,sid))

    def snapshot(self, site):
        with self.lock:
            if site=="main":
                self.main.expire()
                return list(self.main.rows.values())
            return [v for (s,_),v in self.rows.items() if site in (s,"all")]

    def put(self,row,chapters=None):
        if chapters:
            chapters=Packed(chapters)
        site,sid=row[:2]
        with self.lock:
            prev,old=self.rows.get((site,sid),(None,{}))
            if chapters is None:
                chapters=old
            delta=len(row[7]) + (0 if prev else 500) - (len(prev[7]) if prev else 0)
            if old is not chapters:
                delta += (len(chapters.data) if chapters else 0) - (len(old.data) if old else 0)
            if self.used+delta > MAX_BYTES:
                self.blocked_sites.add(site)
                self.state[site]="Memory limit · export this run"
                raise Stopped()
            self.revisions[site]+=1
            self.used+=delta
            self.rows[site,sid]=(row,chapters)
            self.pool.observe(row,prev)
            stat=self.stats[site]
            stat["titles"]+=int(not prev)
            for field,col in (("mal",3),("posters",5),("banners",6)):
                stat[field]+=int(bool(row[col]))-int(bool(prev and prev[col]))
            stat["chapters"]+=len(chapters)-len(old)
            stat["pages"]+=getattr(chapters,"pages",0)-getattr(old,"pages",0)

            if site in trio.SITES:
                self.tick+=1
                self.verifications.pop((site,sid),None)
                self.cards[site,sid]=tracker_state.make_card(row,chapters,self.tick)

    def record_verification(self,site,sid,proof):
        """Internal verifier hook. Never accept proof from a public request or source CSV."""
        key=site,sid
        with self.lock:
            row,chapters=self.rows[key]
            self.tick+=1
            card=tracker_state.make_card(row,chapters,self.tick,proof)
            self.cards[key]=card
            if card["passed"]:
                self.verifications[key]=proof["checked_at"]
            return card["complete"]

    def expire_verifications(self):
        with self.lock:
            for key,ts in list(self.verifications.items()):
                if not 0 <= time.time()-ts < 86400:
                    self.verifications.pop(key,None)
                    self.tick+=1
                    self.cards[key]=tracker_state.make_card(*self.rows[key],self.tick)

    def gallery(self,query):
        self.expire_verifications()
        return tracker_state.gallery(self,query)

    def enqueue(self,site,sid,bundle):
        if self.stats[site].get("page_hold"):
            return
        todo=[c[0] for c in sorted(bundle.values(),key=chapter_key) if not c[7]]
        key=(site,sid)
        with self.lock:
            if key in self.queued or key in self.finished:
                return
            if todo:
                self.queued.add(key)
            else:
                self.finished.add(key)
        if todo:
            q=self.jobs[site]
            if isinstance(q,atsu_priority.ChapterQueue):
                q.schedule(sid,todo)
            else:
                q.put((sid,iter(todo)))

    def prepare(self):
        seeds={}
        for row in trio.saved(self.priority):
            self.check()
            seeds[row[1]]=row
            meta=json.loads(row[7])
            self.allowed.update(trio.key(n) for n in [row[2],meta["english_title"],*meta["aliases"]] if trio.key(n))
            self.put(row)
        if all((ROOT/(n+".csv")).exists() for n in ("titles","chapters","chapter_images")):
            try:
                for sid,items in source_csv(seeds,self.stats["atsu"]):
                    self.seed_ids.append(sid)
                    self.put(seeds[sid],items)
            except (ValueError,KeyError,csv.Error,OSError):
                self.stats["atsu"]["csv_interrupted"]+=1
        self.safe_pairs={(str(r[3]),str(r[4])) for r in seeds.values() if r[3] and r[4]}
        self.restored=set()
        # Finish almost-complete titles first after an in-memory handoff.
        self.resume_rows.sort(key=lambda pair:sum(not c[7] for c in pair[1].values()))
        for row,bundle in self.resume_rows:
            site,sid=row[:2]
            if reading_priority.excluded(dict(mal_id=row[3],anilist_id=row[4]),[row[2]]):
                continue
            if site=="atsu" and sid in self.seed_ids:
                # Keep only exact live release matches from the independent CSV import.
                for cid, saved in self.rows[site,sid][1].unpack().items():
                    live=bundle.get(cid)
                    if (live and not live[7] and saved[8]=="indexed only" and
                            all(str(live[i] or "")==str(saved[i] or "") for i in (0,1,2,3,5,6))):
                        bundle[cid]=saved
            self.put(row,bundle)
            self.restored.add((site,sid))
            self.stats[site]["live"]+=1
            self.stats[site]["resumed"]+=1
            self.enqueue(site,sid,bundle)
        self.resume_rows.clear()
        self.state["atsu"]="Saved data loaded"


    def master(self):
        # Master artwork and external IDs describe the matched catalogue record.
        # Preserve this provenance even on source-filtered downloads.
        safe_md=set()
        for name in ("partial_sources","volume_audit_sources"):
            path=OUT/(name+".json")
            if path.exists():
                for md,d in json.loads(path.read_text(encoding="utf8")).get("manga",{}).items():
                    if d.get("links",{}).get("mal"):
                        safe_md.add((md,str(d["links"]["mal"])))
        for s in SAVED:
            self.state[s]="Reading snapshot"
        with closing(readonly(OUT/"catalog_master.db")) as db:
            extra=defaultdict(dict)
            for table,field in (("lunarx_links","lunarx_id"),("tapas_links","tapas_id")):
                for mid,sid in db.execute(f"SELECT manga_id,{field} FROM {table}"):
                    extra[mid][field]=sid
            episodes={mid:json.loads(refs) for mid,refs in db.execute("SELECT manga_id,episode_refs FROM tapas_links")}
            for mid,site,sid in db.execute("SELECT manga_id,provider,title_id FROM provider_fallbacks"):
                extra[mid][site+"_id"]=sid
            by_master={}
            for r in db.execute("""SELECT t.*,m.*,a.fallback_posters_json,a.fallback_banners_json
                                   FROM titles t JOIN mappings m USING(manga_id)
                                   LEFT JOIN media_assets a USING(manga_id)
                                   WHERE t.type IN ('Manga','Manhwa','Manhua','One-Shot','Webtoon')"""):
                self.check()
                mid=r["manga_id"]
                if mid in self.priority["blocked"]:
                    continue
                pair=(str(r["mal_id"]),str(r["anilist_id"]))
                if pair not in self.safe_pairs and (r["mangadex_id"],pair[0]) not in safe_md:
                    continue
                names=[r["title"],r["title_en"],r["title_romaji"],r["title_native"],r["synonyms"]]
                if reading_priority.excluded(dict(r),names) or trio.RESTRICTED.search(
                        " ".join(str(r[k] or "") for k in ("title","genres","tags"))):
                    continue
                ids={k:r[k] for k in r.keys() if k.endswith("_id") and r[k]}
                ids.update(extra.get(mid,{}))
                self.pool.artwork(mid,r["fallback_posters_json"],r["fallback_banners_json"])
                origin="catalogue · "+mid
                data=trio.encode(dict(ids=ids,origin=origin,aliases=[n for n in names[1:4] if n],type=r["type"],status=r["status"],
                    year=r["year"],authors=r["author"],genres=r["genres"],synopsis=r["description"],
                    rating=r["score"],total_chapters=r["total_chapters"]))
                poster=trio.valid_url(r["primary_poster"])
                banner=trio.valid_url(r["primary_banner"]) if r["has_real_wide_banner"] else None
                if poster==banner:
                    banner=None
                providers=set(r["sources"].split("+"))
                if ids.get("mangadex_id"):
                    providers.add("mangadex")
                for site in providers.intersection(SAVED):
                    sid=str(ids.get(("anime_planet" if site=="animeplanet" else site)+"_id") or "catalog:"+mid)
                    row=(site,sid,r["title"],trio.number(r["mal_id"]),trio.number(r["anilist_id"]),poster,banner,data)
                    if (site,sid) in self.rows:
                        self.stats[site]["conflicts"]+=1
                        continue
                    self.put(row)
                    if site in ("mangadex","webtoons","mangadot","baetoon","mangafire","tapas"):
                        by_master[mid,site]=row
            for (mid,site),row in by_master.items():
                self.check()
                bundle={}
                if site=="tapas":
                    for ref in episodes.get(mid,[]):
                        if str(ref).isdigit():
                            bundle[str(ref)]=chapter(ref,None,None,None,None,None,None,problem="episode reference only")
                elif site in ("baetoon","mangafire"):
                    for (raw,) in db.execute("SELECT bundles FROM provider_fallbacks WHERE manga_id=? AND provider=? AND title_id=?",(mid,site,row[1])):
                        for c in json.loads(raw):
                            urls=c.get("pages") or []
                            bundle[str(c["cid"])]=chapter(c["cid"],c.get("number"),c.get("volume"),"",None,None,None,
                                                            list(enumerate(urls,1)))
                else:
                    images=defaultdict(list)
                    for cid,n,url in db.execute("SELECT chapter_id,page_no,image_url FROM chapter_images WHERE manga_id=? AND source=?",(mid,site)):
                        images[cid].append((n,url))
                    for c in db.execute("SELECT * FROM chapters WHERE manga_id=? AND source=?",(mid,site)):
                        cid=c["chapter_id"]
                        bundle[cid]=chapter(cid,c["chapter_number"],c["volume"],c["language"],c["title"],
                                            c["chapter_url"],c["pages"],images[cid])
                if bundle:
                    self.put(row,bundle)
        for s in SAVED:
            self.state[s]="Snapshot only" if self.stats[s]["titles"] else "No eligible matches"

    def detail(self,row,d):
        site,sid=row[:2]
        if (site,sid) in self.restored:
            return
        stat=self.stats[site]
        prev,old=self.rows.get((site,sid),(None,{}))
        if prev and any(prev[k] and row[k] and str(prev[k])!=str(row[k]) for k in (3,4)):
            stat["conflicts"]+=1
            return
        if site=="atsu":
            raw=json.loads(mega.at_get(mega.AT_BASE+"/api/manga/allChapters?mangaId="+sid,retries=1))["chapters"]
            # Use the same release preference as the supplied CSV exporter.
            # Keep existing CSV releases if the source has since changed its selection.
            locked={str(v["id"]) for v in d.get("lockedChapters") or [] if isinstance(v,dict) and v.get("id")}
            scores={s["id"]:(s.get("score") or 0,s.get("name")) for s in d.get("scanlators",[]) if s.get("id")}
            eligible=[c for c in raw if c.get("number") is not None and str(c.get("id")) not in locked
                      and not any(c.get(k) for k in ("locked","isLocked","isPaid"))]
            raw=mega.at_dedupe_chapters(eligible,scores)
        else:
            raw=d["chapters"]
            locked=set()
        bundle=old.unpack() if old else {}
        for c in raw:
            if site=="atsu":
                cid=str(c.get("id") or "")
                if not re.fullmatch(r"[\w-]+",cid) or cid in locked or any(c.get(k) for k in ("locked","isLocked","isPaid")):
                    stat["held"]+=1
                    continue
                number=c.get("number")
                link=mega.AT_BASE+"/read/"+sid+"/"+cid
                label=c.get("title") or ""
                expected=c.get("pageCount")
            else:
                cid=str(c["chapterId"])
                number=c.get("numberRaw")
                link=c["url"]
                label=c.get("label")
                expected=c.get("listedPages")
            if cid in bundle:
                existing=bundle[cid]
                if str(existing[1])!=str(number) or (expected and str(existing[6])!=str(expected)):
                    stat["conflicts"]+=1
                continue
            bundle[cid]=chapter(cid,number,c.get("volume"),c.get("language") or "en",
                                label,link,expected)
        self.put(row,bundle)
        stat["live"]+=1
        self.enqueue(site,sid,bundle)

    def fetch_pages(self,site,sid,c):
        cid=c[0]
        expected=c[6]
        flags=[]
        if site=="atsu":
            data=json.loads(mega.at_get(f"{mega.AT_BASE}/api/read/chapter?mangaId={sid}&chapterId={cid}",retries=1))
            release=data.get("readChapter") or {}
            if release.get("id") and str(release["id"])!=cid:
                raise ValueError("release mismatch")
            pages=release.get("pages") or []
            pairs=[(p["number"]+1,mega.at_abs(p["image"])) for p in pages]
            if any(urlsplit(u).netloc!="cdn.atsu.moe" for _,u in pairs):
                raise ValueError("unexpected CDN")
        elif site=="mangakatana":
            if not c[5].startswith(mega.MK_BASE+"/manga/"+sid+"/c"):
                raise ValueError("release mismatch")
            html=mega._get_text(c[5],limiter=mega._MK_LIM,retries=1)[0]
            urls=mega.mk_parse_chapter_token_urls(html)
            pairs=list(enumerate(urls,1))
            if pairs:
                flags=["temporary source URLs"]
        else:
            if not c[5].startswith(mega.FF_BASE+"/manga/"+sid+"/"):
                raise ValueError("release mismatch")
            images,flags,_,expected=mega.ff_fetch_chapter_images(c[5],checkpoint=self.check)
            pairs=[(p["index"],p["url"]) for p in images]
            if pairs and not flags:
                flags=["temporary source URLs"]
        return chapter(*c[:6],expected,pairs,", ".join(flags))

    def pages(self,site):
        from queue import Empty
        failures=0
        q=self.jobs[site]
        it=None
        while it is not None or not self.done[site].is_set() or not q.empty():
            self.guard(site)
            if it is None:
                try:
                    if isinstance(q,atsu_priority.ChapterQueue):
                        priority,sid,pending=q.get(timeout=.5)
                        q.task_done()
                        it=iter(pending[:12])
                        tail=pending[12:]
                    else:
                        sid,it=q.get(timeout=.5)
                except Empty:
                    continue
            cid=next(it,None)
            if cid is None:
                if isinstance(q,atsu_priority.ChapterQueue) and tail:
                    with self.lock:
                        self.current.pop(site,None)
                    q.schedule(sid,tail,priority[1]+1)
                    it=None
                    continue
                with self.lock:
                    self.current.pop(site,None)
                    self.queued.discard((site,sid))
                    self.finished.add((site,sid))
                it=None
                failures=0
                continue
            chapter_map={}
            try:
                row,old=self.rows[site,sid]
                chapter_map=old.unpack()
                with self.lock:
                    self.current[site]=dict(id=sid,title=row[2],chapter=chapter_map[cid][1],chapterId=cid)
                new=self.fetch_pages(site,sid,chapter_map[cid])
                chapter_map[cid]=new
                self.put(row,chapter_map)
                self.stats[site]["page_checks"]+=1
                if not new[7]:
                    self.stats[site]["held"]+=1
                failures=0 if new[7] else failures+1
            except Exception as exc:
                self.stats[site]["page_errors"]+=1
                failures+=1
                if blocked(exc):
                    self.blocked_sites.add(site)
                    self.state[site]="Stopped · "+reason(exc)
                    self.stats[site]["page_hold"]=reason(exc)
                    return
                issue=reason(exc)
                if cid in chapter_map:
                    chapter_map[cid]=chapter(*chapter_map[cid][:7],problem="Failed · "+issue)
                    self.put(row,chapter_map)
            if failures>=5:
                # Record a hold for this title and continue with the next.
                self.stats[site]["held_titles"]+=1
                with self.lock:
                    self.finished.add((site,sid))
                    self.queued.discard((site,sid))
                    self.current.pop(site,None)
                failures=0
                it=None
            # Keep the same title until all chapter IDs have been tried.

    def live(self,site):
        self.state[site]="Collecting"
        stat=self.stats[site]
        opt=SimpleNamespace(start_page=1,pages=0,limit_titles=0,atsu_sort="popular",genre="")
        if site=="atsu":
            self.state[site]="Reading rankings"
            ranked=atsu_priority.discover(self,mega)
            self.jobs[site].reindex()
            self.state[site]="Collecting"
        page_worker=threading.Thread(target=self.page_run,args=(site,),daemon=True)
        page_worker.start()
        try:
            if site=="atsu":
                opt.skip_ids={sid for src,sid in self.restored if src=="atsu"}
                for sid in dict.fromkeys([*ranked,*self.seed_ids]):
                    self.guard(site)
                    if sid not in opt.skip_ids:
                        try:
                            trio.atsu_detail(mega,sid,self.priority,self.detail)
                        except Exception as exc:
                            if blocked(exc):
                                raise
                            stat["detail_errors"]+=1
                            continue
                        opt.skip_ids.add(sid)
            def capture(row,detail):
                if site!="atsu" or row[1] not in self.seed_ids:
                    self.detail(row,detail)
            for _ in trio.crawl(mega,opt,site,self.allowed,self.priority,stat,capture,lambda:self.guard(site)):
                pass
            self.state[site]="Checking pages"
        except Exception as exc:
            if blocked(exc):
                self.blocked_sites.add(site)
            raise
        finally:
            self.done[site].set()
            page_worker.join()
        if site not in self.blocked_sites:
            self.state[site]="Pass ended" if stat["listing_end_detected"] else "Partial pass"

    def page_run(self,site):
        try:
            self.pages(site)
        except Stopped:
            return
        except Exception as exc:
            self.stats[site]["page_hold"]=reason(exc)
        finally:
            with self.lock:
                active=self.current.pop(site,None)
                if active:
                    key=(site,active["id"])
                    self.finished.add(key)
                    self.queued.discard(key)

    def discover(self,site):
        # Use only the pure listing parser. The old scan() also starts a publisher.
        import provider_scan
        self.state[site]="Checking listings"
        seen=set()
        limiter=mega.RateLimiter(1500)
        for page in range(1,41):
            self.check()
            raw=mega._get_text(provider_scan.listing_url(site,page),limiter=limiter,retries=1)[0]
            entries=provider_scan.parse_listing(site,raw)
            self.stats[site]["listing_pages"]+=1
            if not set(entries)-seen:
                self.state[site]="No new listing links"
                return
            for sid,name in entries.items():
                if sid in seen or trio.key(name) not in self.allowed:
                    continue
                row=trio.candidate(site,sid,name,{},None,None,None,dict(origin="listing"),self.priority)
                if row:
                    self.put(row)
            seen.update(entries)
        self.state[site]="Listing pass ended"

    def task(self,site,fn):
        try:
            fn()
        except Stopped:
            for key in SAVED if site=="saved" else [site]:
                if key not in self.blocked_sites:
                    self.state[key]="Memory limit · partial snapshot" if not self.closed else "Stopped"
        except Exception as exc:
            for key in SAVED if site=="saved" else [site]:
                self.state[key]="Stopped · "+reason(exc)
            print("Collector",site,reason(exc),flush=True)

    def run(self):
        try:
            from queue import Queue
            self.jobs={s:Queue() for s in trio.SITES}
            self.jobs["atsu"]=atsu_priority.ChapterQueue(self)
            self.done={s:threading.Event() for s in trio.SITES}
            self.prepare()
            mega._AT_LIM=mega.RateLimiter(1200)
            mega._MK_LIM=mega.RateLimiter(1400)
            mega._FF_LIM=mega.RateLimiter(1500)
            jobs=[(site,lambda s=site:self.live(s)) for site in trio.SITES]
            jobs.append(("saved",self.master))
            jobs.extend((site,lambda s=site:self.discover(s)) for site in LISTINGS)
            for site,fn in jobs:
                worker=threading.Thread(target=self.task,args=(site,fn),daemon=True)
                self.workers.append(worker)
                worker.start()
            for w in self.workers:
                w.join()
            self.phase="Pass ended"
        except Stopped:
            self.phase="Stopped"
        except Exception as exc:
            self.phase="Stopped · "+reason(exc)
            print("Collector startup",reason(exc),flush=True)

    def control(self,action):
        if action=="start" and self.phase=="Idle":
            self.phase="Running"
            self.started=time.time()
            threading.Thread(target=self.run,daemon=True).start()
            threading.Thread(target=self.main.run,daemon=True).start()
            threading.Thread(target=atsu_main.run,args=(self.main,),daemon=True).start()
        elif action=="pause" and self.phase=="Running":
            self.ready.clear()
            self.phase="Paused"
        elif action=="resume" and self.phase=="Paused":
            self.ready.set()
            self.phase="Running"
        else:
            raise web.HTTPConflict(text="Invalid collector state")


def blocked(exc):
    return bool(re.search(r"\b(401|403|429)\b",str(exc)))


def reason(exc):
    code=re.search(r"\b(401|403|404|429|5\d\d)\b",str(exc))
    return "HTTP "+code.group() if code else type(exc).__name__


def chunks(snapshot,kind,pool=None):
    buff=io.StringIO(newline="")
    writer=csv.writer(buff)
    if kind=="combined":
        fields=tracker_export.FIELDS
        records=tracker_export.rows(snapshot,chapter_key,pool)
    else:
        fields=HEADERS[kind]
        records=export_rows(snapshot,kind)
    writer.writerow(fields)
    for row in records:
        writer.writerow(cell(v,k) for k,v in zip(fields,row,strict=True))
        if buff.tell()>96000:
            yield buff.getvalue().encode()
            buff.seek(0)
            buff.truncate()
    if buff.tell():
        yield buff.getvalue().encode()


def install(app):
    engine=Collector()

    def local(req):
        if req.remote not in ("127.0.0.1","::1") or req.url.host not in ("127.0.0.1","localhost","::1"):
            raise web.HTTPForbidden()
        if req.headers.get("Sec-Fetch-Site","same-origin") not in ("same-origin","none"):
            raise web.HTTPForbidden()

    async def status(req):
        local(req)
        if req.method=="POST":
            if req.headers.get("X-Collector")!="local" or req.headers.get("Origin","http://"+req.host)!="http://"+req.host:
                raise web.HTTPForbidden()
            engine.control(req.match_info["action"])
        return web.json_response(engine.status(),headers={"Cache-Control":"no-store"})

    async def gallery(req):
        local(req)
        if not re.fullmatch("[0-9]{1,6}",req.query.get("page","1")):
            raise web.HTTPBadRequest()
        data=await asyncio.to_thread(engine.gallery,dict(req.query))
        return web.json_response(data,headers={"Cache-Control":"no-store"})

    async def detail(req):
        local(req)
        engine.expire_verifications()
        data=await asyncio.to_thread(tracker_state.detail,engine,req.query.get("source"),req.query.get("id"),chapter_key)
        if data is None:
            raise web.HTTPNotFound()
        return web.json_response(data,headers={"Cache-Control":"no-store"})

    async def images(req):
        local(req)
        key=(req.query.get("source"),req.query.get("id"))
        with engine.lock:
            entry=engine.lookup(*key)
        if entry is None:
            raise web.HTTPNotFound()
        chapter=await asyncio.to_thread(tracker_export.image_list,entry[1],req.query.get("chapter"))
        if chapter is None:
            raise web.HTTPNotFound()
        return web.json_response(dict(source=key[0],series_id=key[1],chapter=chapter),
                                 headers={"Cache-Control":"no-store"})

    async def download(req):
        local(req)
        site=req.query.get("source","all")
        kind=req.match_info["kind"]
        if kind not in (*HEADERS,"combined") or site not in (*SITES,"all","main"):
            raise web.HTTPNotFound()
        snapshot=engine.snapshot(site)
        response=web.StreamResponse(headers={
            "Content-Type":"text/csv; charset=utf-8", "Cache-Control":"no-store",
            "Content-Disposition":f'attachment; filename="{site}_{kind}.csv"'})
        await response.prepare(req)
        parts=chunks(snapshot,kind,engine.pool if site!="main" else None)
        while True:
            chunk=await asyncio.to_thread(next,parts,None)
            if chunk is None:
                break
            await response.write(chunk)
        await response.write_eof()
        return response

    async def shutdown(app):
        engine.closed=True
        engine.main.stop.set()
        engine.ready.set()
    app.on_cleanup.append(shutdown)
    app.router.add_get("/api/mega",status)
    app.router.add_get("/api/mega/gallery",gallery)
    app.router.add_get("/api/mega/detail",detail)
    app.router.add_get("/api/mega/images",images)
    app.router.add_post("/api/mega/{action}",status)
    app.router.add_get("/api/mega/export/{kind}.csv",download)
    return engine

