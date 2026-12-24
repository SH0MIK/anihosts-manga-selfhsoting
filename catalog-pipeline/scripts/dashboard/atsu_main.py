"""Atsu verification for the in-memory catalogue. Never substitute MangaDex page or release IDs."""
import json
import re
import subprocess
import time
import zlib
from collections import Counter
from contextlib import closing
from decimal import Decimal
from urllib.parse import urlsplit

import main_quality
import atsu_priority
import source_pool
import partial_sources
import reading_priority
import trio_metadata as trio
from complete_volumes import check_boundaries, number
from fill_main import validate
from session_main import eligible, fresh, session_artwork


def progress(main,row,**events):
    """Report verified steps for this exact source record, separately from volume admission."""
    with main.engine.lock:
        key=row[:2]
        current=main.engine.rows.get(key)
        if current is None or current[0]!=row:
            return
        prior=main.atsu_checks.get(key,{})
        if prior.get("row")!=row or not fresh(prior.get("at")):
            prior=dict(row=row,at=time.time())
        prior.update(events)
        main.engine.tick+=1
        main.atsu_checks[key]=prior
        main.engine.cards[key]["updated"]=main.engine.tick


class Hold(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Hold(reason)


def mapped_title(db, row, priority):
    site, sid, name, mal, ani, poster, banner, raw = row
    require(site == "atsu" and mal and ani and poster and poster != banner,
            "Artwork or IDs missing")
    mid = "mal_" + str(mal)
    record = db.execute("""SELECT t.*,m.mal_id,m.anilist_id,m.kitsu_id,m.mangadex_id
        FROM titles t JOIN mappings m USING(manga_id) WHERE t.manga_id=? AND m.mal_id=? AND m.anilist_id=?
        AND NOT EXISTS (SELECT 1 FROM franchise_members f WHERE f.manga_id=t.manga_id AND f.is_official=0)""",
                        (mid, mal, ani)).fetchone()
    require(record, "Mapping missing")
    t = dict(record)
    md = t["mangadex_id"]
    require(re.fullmatch("[a-f0-9-]{36}", md or ""), "Index link missing")
    meta = json.loads(raw)
    names = {trio.key(n) for n in [name,meta.get("english_title"),*meta.get("aliases", [])] if n}
    local = {trio.key(t[k]) for k in ("title","title_en","title_romaji","title_native") if t[k]}
    names.discard("")
    require(names & local and eligible(t,t,priority) and not reading_priority.excluded(t,names),
            "Title or edition mismatch")
    return t, names


def independent_index(t, names, row):
    md = t["mangadex_id"]
    records = partial_sources.get("manga", [md])
    require(len(records)==1 and records[0]["id"]==md, "Safe declaration missing")
    attrs = records[0]["attributes"]
    links = attrs.get("links") or {}
    titles = [v for obj in [attrs["title"], *attrs.get("altTitles",[])] for v in obj.values() if v]
    require(attrs.get("contentRating")=="safe" and names.intersection(trio.key(n) for n in titles)
            and not reading_priority.excluded(t,titles), "Title or safety conflict")
    ids = dict(mal_id=row[3],anilist_id=row[4],atsu_id=row[1],mangadex_id=md)
    require(str(links.get("mal"))==str(row[3]) and str(links.get("al"))==str(row[4]), "ID conflict")
    kitsu = json.loads(row[7])["ids"].get("kitsu_id")
    kt = str(links.get("kt") or "")
    kt_ids = {str(v) for v in (kitsu, t["kitsu_id"], kt) if v and str(v).isdigit()}
    require(len(kt_ids)<=1, "Kitsu conflict")
    if kitsu and (str(kitsu)==str(t["kitsu_id"]) or str(kitsu)==kt):
        ids["kitsu_id"]=kitsu
    elif kt and kt.isdigit() and str(t["kitsu_id"])==kt:
        ids["kitsu_id"]=trio.number(kt)
    # Read only the chapter-number boundaries. IDs below belong exclusively to Atsu.
    data = json.loads(subprocess.check_output(["curl.exe","-fsS","--max-time","18",
        "https://api.mangadex.org/manga/"+md+"/aggregate"], timeout=22))
    volumes = data["volumes"]
    index = {}
    for vol in (volumes.values() if isinstance(volumes, dict) else volumes):
        label = str(vol["volume"])
        chapters = vol["chapters"]
        keys = [str(c["chapter"]) for c in (chapters.values() if isinstance(chapters,dict) else chapters)]
        require(label not in index and len(keys)==len(set(keys)), "Volume index conflict")
        index[label] = keys
    return ids, index, dict(vol=attrs.get("lastVolume"),last=attrs.get("lastChapter"))


def candidates(index, declared, bundle):
    by_number = {}
    for c in bundle.values():
        n = number(c[1])
        require(n is not None and n not in by_number, "Ambiguous chapter number")
        by_number[n] = c
    for vol in sorted((v for v in index if re.fullmatch("[1-9][0-9]*",v)), key=int):
        if check_boundaries(index, vol, declared) != "complete":
            continue
        expected = sorted(map(Decimal,index[vol]))
        # Never ignore fractional chapters or insert a chapter not in the release list.
        if sorted(n for n in by_number if expected[0]<=n<=expected[-1]) != expected:
            continue
        ordered = [by_number[n] for n in expected]
        if all(c[2] in ("",None,vol) and c[3]=="en" and c[8]=="indexed only" and
               c[7] and str(c[7])==str(c[6]) for c in ordered):
            yield vol, ordered


def release_group(sid, vol, entries, listing):
    groups = set()
    for c in entries:
        r = listing.get(c[0])
        require(r and r["id"]==c[0] and number(r["number"])==number(c[1]) and
                r.get("volume") in (None,"",vol,int(vol)) and r.get("pageCount")==c[7]
                and c[5]==f"https://atsu.moe/read/{sid}/{c[0]}" and r.get("scanlationMangaId")
                and not any(r.get(k) for k in ("locked","isLocked","isPaid")),
                "Release mismatch")
        groups.add(r["scanlationMangaId"])
    require(len(groups)==1, "Multiple editions")
    return next(iter(groups))


def verify_release(api, sid, c, group):
    raw = json.loads(api.at_get(f"{api.AT_BASE}/api/read/chapter?mangaId={sid}&chapterId={c[0]}",
                                retries=1))["readChapter"]
    require(raw.get("id")==c[0] and number(raw.get("number"))==number(c[1])
            and raw.get("scanlationMangaId")==group, "Release mismatch")
    urls = [[p["number"]+1,api.at_abs(p["image"])] for p in raw["pages"]]
    require(urls==json.loads(zlib.decompress(c[-1])) and len(urls)==c[7]
            and [i for i,_ in urls]==list(range(1,c[7]+1)) and all(
                trio.valid_url(url) and urlsplit(url).netloc=="cdn.atsu.moe" for _,url in urls),
            "Changed pages")
    return [url for _,url in urls]


def verify_volume(main, api, row, t, ids, vol, entries, listing, checked_at):
    sid = row[1]
    group = release_group(sid, vol, entries, listing)
    chapters, hashes, urls = {}, set(), set()
    require(any(c[7]>1 and not re.search(r"\b(preview|teaser|sample|bonus|extra|special)\b",c[4] or "",re.I)
                for c in entries), "Preview only")
    progress(main,row,volume=vol,checked=0,total=len(entries))
    match = main.engine.pool.resolve(row)
    resolved = source_pool.effective(row, match)
    require(resolved[3:5]==(ids["mal_id"],ids["anilist_id"]) and not match["blocked"], "Mapping conflict")
    posters, banners = match["posterUrls"], match["bannerUrls"]
    for idx,c in enumerate(entries,1):
        main.check(.35)
        with main.engine.lock:
            main.atsu.update(active=f"{row[2]} · Vol. {vol} · Ch. {c[1]} ({idx}/{len(entries)})")
        pages = verify_release(api, sid, c, group)
        payload = dict(atsuPreview=True, sessionBannerOptional=True, posters=posters, banners=banners, pages=pages)
        proof = validate((dict(manga_id=t["manga_id"],chapter_id=c[0]),"atsu",payload))
        if not row[6] and banners and str(proof.get("error","")).startswith("banner:"):
            # Optional suggestions must not block a title with no declared banner.
            banners = payload["banners"] = []
            proof = validate((dict(manga_id=t["manga_id"],chapter_id=c[0]),"atsu",payload))
        require("error" not in proof and session_artwork(proof,banners)
                and proof["poster"]["url"] in posters
                and main_quality.page_proof_ok(proof,len(pages)), "Image check failed")
        require(not hashes.intersection(proof["pages"]) and not urls.intersection(pages), "Repeated page")
        posters = [proof["poster"]["url"]]
        banners = [proof["banner"]["url"]] if proof.get("banner") else []
        hashes.update(proof["pages"])
        urls.update(pages)
        chapters[c[0]]=(*c[:2],vol,*c[3:])
        progress(main,row,artwork=True,checked=idx,poster=posters[0],banner=next(iter(banners),None))
        with main.engine.lock:
            main.atsu["verifiedPages"]+=len(pages)
    evidence = dict(index="MangaDex aggregate", edition=group, atsu_id=sid,
                    releases=[[c[1],c[0]] for c in entries], checked_at=checked_at)
    main.check()
    current = main.engine.lookup("atsu",sid)
    require(current and current[0][:7]==row[:7], "Title changed")
    fresh_match = main.engine.pool.resolve(current[0])
    require(not fresh_match["blocked"] and source_pool.effective(current[0],fresh_match)[3:5]==resolved[3:5]
            and set(posters)<=set(fresh_match["posterUrls"]) and set(banners)<=set(fresh_match["bannerUrls"]),
            "Source match changed")
    latest = current[1].unpack()
    require(all(latest.get(c[0])==c for c in entries), "Release changed")
    require(main.publish("atsu",t,ids,proof,vol,chapters,hashes,urls,[checked_at],evidence),
            "Publication conflict")

def review(main, db, api, row, bundle):
    sid = row[1]
    match = main.engine.pool.resolve(row)
    require(not match["blocked"], "Mapping conflict")
    resolved = source_pool.effective(row,match)
    t, names = mapped_title(db,resolved,main.engine.priority)
    mid = t["manga_id"]
    with main.engine.lock:
        old=main.cards.get(("main",mid))
        require(not old or old.get("provider")=="atsu","Already in Main")
        published=set(main.volume_ids)
    checked_at=time.time()
    current=[]
    trio.atsu_detail(api,sid,main.engine.priority,lambda r,d: current.append((r,d)))
    require(current and current[0][0][:7]==row[:7], "Metadata changed")
    exact, detail = current[0]
    exact = source_pool.effective(exact,main.engine.pool.resolve(exact))
    require(exact[3:5]==resolved[3:5], "Mapping changed")
    t, names = mapped_title(db,exact,main.engine.priority)
    ids,index,declared=independent_index(t,names,exact)
    progress(main,row,identity=True)
    options=[(vol,entries) for vol,entries in candidates(index,declared,bundle) if (mid,vol) not in published]
    require(options,"No additional complete volume")
    options.sort(key=lambda pair: (mid,pair[0]) not in main.previous_volumes)
    main.check(.4)
    raw=json.loads(api.at_get(api.AT_BASE+"/api/manga/allChapters?mangaId="+sid,retries=1))["chapters"]
    locked={ch["id"] for ch in detail.get("lockedChapters") or [] if isinstance(ch,dict) and ch.get("id")}
    listing={ch["id"]:ch for ch in raw if ch.get("id") not in locked}
    require(len(listing)==sum(ch.get("id") not in locked for ch in raw), "Ambiguous release ID")
    failures=[]
    for vol,entries in options:
        try:
            verify_volume(main,api,row,t,ids,vol,entries,listing,checked_at)
            return
        except Hold as exc:
            failures.append(str(exc))
            if str(exc)=="Image check failed":
                break
    raise Hold(failures[0])


def run(main):
    import mega_collector as collector
    engine=main.engine
    attempts={}
    holds={}
    try:
        while not main.baseline.wait(2):
            main.check()
        with closing(collector.readonly(collector.OUT/"catalog_master.db")) as db:
            while not engine.closed:
                main.check()
                with engine.lock:
                    live=[(key,card) for key,card in engine.cards.items()
                          if key[0]=="atsu" and card["origin"]=="live"]
                candidates_now=[]
                for key,c in live:
                    if not c["indexed"]:
                        continue
                    if not (c["mal"] and c["anilist"] and c["poster"]):
                        c=collector.tracker_state.enriched(engine,key,c)
                    if c["mal"] and c["anilist"] and c["poster"]:
                        candidates_now.append((key,c))
                ready=[]
                for key,c in candidates_now:
                    count,after=attempts.get(key,(-1,0))
                    if after<=time.time() or (count!=c["indexed"] and time.time()>=after-120):
                        ready.append((key,c))
                with engine.lock:
                    main.atsu.update(scanned=len(live),candidates=len(candidates_now),queued=len(ready),
                                     held=dict(Counter(holds.values())),active=None,phase="Watching Atsu")
                if not ready:
                    main.check(10)
                    continue
                def priority(pair):
                    key,c=pair
                    mid="mal_"+str(c["mal"])
                    restoring=any(m==mid and (m,v) not in main.volume_ids for m,v in main.previous_volumes)
                    rank=atsu_priority.order(engine,key[1],c["mal"])
                    return (not restoring, key in attempts, *rank[:-1], c["indexed"]!=c["chapters"],key)
                key,card=min(ready,key=priority)
                with engine.lock:
                    row,bundle=engine.rows[key]
                    main.atsu.update(phase="Checking Atsu",active=row[2],attempts=main.atsu["attempts"]+1)
                delay=180
                try:
                    review(main,db,collector.mega,row,bundle)
                    holds.pop(key,None)
                    delay=0 if any(m=="mal_"+str(card["mal"]) and (m,v) not in main.volume_ids
                                   for m,v in main.previous_volumes) else 30
                except InterruptedError:
                    raise
                except Hold as exc:
                    holds[key]=str(exc)
                    if str(exc) in ("Already in Main","Index link missing","Mapping missing","Safe declaration missing"):
                        delay=3600
                except Exception as exc:
                    holds[key]=type(exc).__name__
                    delay=300
                progress(main,row,hold=holds.get(key))
                attempts[key]=(card["indexed"],time.time()+delay)
                main.check(2)
    except (InterruptedError,collector.Stopped):
        return
    except Exception as exc:
        with engine.lock:
            main.atsu.update(phase="Stopped · "+type(exc).__name__,active=None)

