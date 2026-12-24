"""Three-source tracker. Completion requires fresh, source-specific evidence."""
from collections import Counter
from decimal import Decimal, InvalidOperation
import json
import time
import zlib
from urllib.parse import urlsplit

from tracker_export import genres as categories, release
from main_quality import poster_ok, artwork_ok, page_proof_ok

LIVE = ("atsu","fanfox","mangakatana")
ORDER = {"Verified":1,"Collecting":0,"Complete":1,"Review":2,"Incomplete":3,"Queued":4,"Saved":5}
CHECKS = ("Identity & mappings","Portrait poster","Wide banner","Volume order",
          "Chapter pages","Storage readback")


def assess(row, chapters, evidence=None):
    """Evidence comes only from the verifier. Source CSV values cannot grant approval."""
    site,sid,title,mal,al,poster,banner,raw = row
    meta=json.loads(raw)
    ids=meta.get("ids") or {}
    ev=evidence or {}
    if (ev.get("source"),ev.get("series_id"),ev.get("mal_id"))!=(site,sid,mal) or not (
            0 <= time.time()-ev.get("checked_at",0) < 86400):
        ev={}
    proof=ev.get("artwork",{})
    ch=list(chapters.values())
    indexed=sum(c[8]=="indexed only" and c[7]>0 and str(c[7])==str(c[6]) for c in ch)
    covered=sum(c[7]>0 for c in ch)
    temp=sum(c[8]=="temporary source URLs" for c in ch)
    assigned=sum(str(c[2] or "").isdigit() and int(c[2])>0 for c in ch)
    # A volume label alone does not establish the boundaries of the edition.
    order_ok=bool(ch and assigned==len(ch) and ev.get("volumes"))
    pages_ok=bool(ch and indexed==len(ch) and ev)
    stored=pages_ok
    if ev:
        groups={}
        seen=set()
        for c in ch:
            cid,n,v,lang=c[:4]
            try:
                num=Decimal(str(n))
                if not num.is_finite() or num<0 or (str(v),num) in seen:
                    order_ok=False
                seen.add((str(v),num))
                groups.setdefault(str(v),[]).append((num,str(n),cid))
            except InvalidOperation:
                order_ok=False
            receipt=ev.get("releases",{}).get(cid,{})
            urls=json.loads(zlib.decompress(c[-1])) if c[-1] else []
            pages_ok = pages_ok and receipt.get("language")==lang and bool(lang) and (
                receipt.get("urls")==urls and page_proof_ok(receipt,c[7]))
            stored = stored and receipt.get("readback")==receipt.get("pages") and bool(receipt.get("readback"))
        actual={v:[[n,cid] for _,n,cid in sorted(items)] for v,items in groups.items()}
        order_ok=order_ok and actual==ev.get("volumes")
    flags=[
        bool(mal and al and ev.get("ids")==ids and str(ids.get("mal_id"))==str(mal)
             and str(ids.get("anilist_id"))==str(al) and ev.get("identity_verified") is True),
        bool(poster and poster_ok(proof) and proof["poster"]["url"]==poster),
        bool(banner and banner!=poster and artwork_ok(proof) and proof["banner"]["url"]==banner),
        bool(order_ok), bool(pages_ok), bool(stored and pages_ok)]
    reasons=[
        "MAL ID missing" if not mal else ("AniList ID missing" if not al else "Confirm exact edition and IDs"),
        "Check size and clarity" if poster else "Find a portrait poster",
        "Check ratio and clarity" if banner and banner!=poster else "Optional · add later",
        f"{assigned:,} of {len(ch):,} assigned · verify index" if ch else "Chapter list required",
        (f"{temp:,} temporary releases" if temp else f"{covered:,} of {len(ch):,} with URLs · verify images") if ch else "Waiting for chapter list",
        "Storage pending" if not stored else "Verify stored pages"]
    return dict(indexed=indexed,covered=covered,temporary=temp,assigned=assigned,
                checks=[(label,ok,"Verified" if ok else note) for label,ok,note in zip(CHECKS,flags,reasons)],
                passed=sum(flags),complete=all(flags[:2]+flags[3:]) and (not banner or flags[2]))


def make_card(row,chapters,tick,evidence=None):
    site,sid,title,mal,al,poster,banner,raw=row
    meta=json.loads(raw)
    checks=assess(row,chapters,evidence)
    return dict(source=site,id=sid,title=title,mal=mal,anilist=al,poster=poster,banner=bool(banner),
                genres=categories(meta.get("genres")),kind=meta.get("type"),chapters=len(chapters),
                pages=getattr(chapters,"pages",0),updated=tick,origin=meta.get("origin"),**checks)


def stage(key,card,current,finished,queued):
    if key[0]=="main":
        return "Verified"
    if key[1]==current.get(key[0],{}).get("id"):
        return "Collecting"
    if key in finished:
        if card["complete"]:
            return "Complete"
        if card["chapters"] and card["covered"]==card["chapters"]:
            return "Review"
        return "Incomplete"
    return "Queued" if key in queued else "Saved"


def saved_cards(engine, source):
    # Cache only the selected snapshot. Filtering does not inflate chapter data.
    with engine.lock:
        revision = engine.revisions.get(source, 0)
        cache = engine.snapshot_cards
        if cache and cache[:2] == (source, revision):
            return cache[2]
        rows = engine.snapshot(source)
    cards = []
    for row, bundle in rows:
        site, sid, title, mal, al, poster, banner, raw = row
        meta = json.loads(raw)
        cards.append(((site, sid), dict(source=site, id=sid, title=title, mal=mal, anilist=al,
            poster=poster, banner=bool(banner), genres=categories(meta.get("genres")),
            kind=meta.get("type"), chapters=len(bundle), pages=getattr(bundle, "pages", 0),
            covered=getattr(bundle, "covered", 0), updated=revision, passed=0, complete=False)))
    with engine.lock:
        engine.snapshot_cards = (source, revision, cards)
    return cards


def enriched(engine, key, card, match=None):
    if key[0]=="main" or not hasattr(engine, "pool"):
        return card
    import source_pool
    with engine.lock:
        row = engine.rows[key][0]
    match = match or engine.pool.resolve(row)
    _,_,_,mal,ani,poster,banner,_ = source_pool.effective(row,match)
    extra = match["filled"]
    if card.get("checkedPoster") in match["posterUrls"]:
        poster = card["checkedPoster"]
    return dict(card, mal=mal, anilist=ani, poster=poster, banner=bool(banner),
                posterFallbacks=[p for p in match["posterUrls"] if p!=poster], matches=len(match["sources"]),
                kind=card.get("kind") or extra.get("type"),
                genres=card.get("genres") or categories(extra.get("genres")),
                linkedPages=sum(d["pages"] for d in match["sources"]))


def source_checks(engine, key, card):
    """Render only evidence from this title. Main checks apply to admitted volumes only."""
    if key[0]!="atsu":
        return card
    with engine.lock:
        receipt=engine.main.atsu_checks.get(key,{})
        if receipt and (not 0<=time.time()-receipt["at"]<86400 or
                receipt["row"]!=engine.rows[key][0]):
            receipt={}
        main_key=("main","mal_"+str(card["mal"]))
        verified=engine.main.cards.get(main_key)
        checks=list(card["checks"])
        info={"ranks":engine.atsu_ranks.get(key[1],{})}
        if verified and verified.get("provider")=="atsu":
            published=engine.main.rows[main_key][0]
            source=engine.rows[key][0]
            if (json.loads(published[7])["ids"]["atsu_id"]==key[1] and
                    source[3:7]==published[3:7] and 0<=time.time()-verified["checked"]<86400):
                checks=list(verified["checks"])
                info["scope"]=f'Main · {verified["volumes"]} verified vol. · {verified["chapters"]} chapters'
        if receipt and "scope" not in info:
            if receipt.get("identity"):
                checks[0]=(CHECKS[0],True,"Verified")
            if receipt.get("artwork"):
                checks[1]=(CHECKS[1],True,"Verified")
                info.update(checkedPoster=receipt.get("poster"),checkedBanner=receipt.get("banner"))
                if receipt.get("banner") or ("banner" not in receipt and card["banner"]):
                    checks[2]=(CHECKS[2],True,"Verified")
            if receipt.get("volume"):
                checks[3]=(CHECKS[3],True,"Vol. "+receipt["volume"]+" indexed")
                checks[4]=(CHECKS[4],False,f'{receipt["checked"]} / {receipt["total"]} checked')
            info["scope"]=receipt.get("hold") or "Verification in progress"
        return dict(card,checks=checks,passed=sum(ok for _,ok,_ in checks),**info)


def gallery(engine,query):
    term=query.get("q","").strip().casefold()[:100]
    genre=query.get("genre","")
    state=query.get("state","")
    source=query.get("source","all")
    with engine.lock:
        current=dict(engine.current)
        cards=[item for item in engine.cards.items() if item[0][0] in LIVE]
        queued=set(engine.queued)
        finished=set(engine.finished)
        status=engine.status()
        if source=="main":
            cards.extend(engine.main.cards.items())
    if source not in ("all", *LIVE) and source in engine.stats:
        cards.extend(saved_cards(engine, source))
    counts=Counter()
    grouped={s:Counter() for s in LIVE}
    genres=set()
    result=[]
    for key,card in cards:
        site,sid=key
        st=stage(key,card,current,finished,queued)
        if site in grouped:
            grouped[site][st]+=1
        if source not in ("all",site):
            continue
        counts[st]+=1
        genres.update(card["genres"])
        if state and state!=st or genre and genre not in card["genres"]:
            continue
        if term and term not in card["title"].casefold() and term not in (str(card["mal"]),sid.casefold()):
            continue
        result.append((st,card))
    sort=query.get("sort","activity")
    if source=="main" and sort=="activity":
        result.sort(key=lambda x:(engine.priority["rank"].get(x[1]["id"],10**9),x[1]["chapters"],x[1]["title"]))
    elif sort=="title":
        result.sort(key=lambda x:x[1]["title"].casefold())
    elif sort=="chapters":
        result.sort(key=lambda x:(not x[1]["chapters"],x[1]["chapters"]))
    elif sort=="pages":
        result.sort(key=lambda x:-x[1]["pages"])
    else:
        result.sort(key=lambda x:(ORDER[x[0]],LIVE.index(x[1]["source"]) if x[0]=="Collecting"
                                   else -x[1]["updated"] if ORDER[x[0]]<4 else x[1]["updated"]))
    size=36
    page=min(max(1,int(query.get("page","1"))),max(1,(len(result)+size-1)//size))
    active={site:engine.cards.get((site,c["id"])) for site,c in current.items()}
    return dict(**status,active=active,counts=counts,grouped=grouped,current=current,genres=sorted(genres),
                total=sum(counts.values()),count=len(result),page=page,size=size,
                records=[dict(enriched(engine,(c["source"],c["id"]),source_checks(engine,(c["source"],c["id"]),c)),state=s) for s,c in result[(page-1)*size:page*size]])


def detail(engine,site,sid,sort_key):
    key=(site,sid)
    with engine.lock:
        entry=engine.lookup(site,sid)
        if entry is None:
            return None
        card=(engine.main.cards if site=="main" else engine.cards).get(key)
        revision=engine.revisions.get(site,0)
        row,bundle=entry
        current=engine.current.get(site,{})
    if card is None:
        card=make_card(row,bundle,revision)
    with engine.lock:
        state=stage(key,card,engine.current,engine.finished,engine.queued)
    meta=json.loads(row[7])
    # Page URLs are available in the CSVs. Avoid transferring them on each UI refresh.
    chapters=[release(c) for c in sorted(bundle.values(),key=sort_key)]
    match = engine.pool.resolve(row,review=True) if site!="main" and hasattr(engine, "pool") else None
    card = enriched(engine,key,source_checks(engine,key,card),match)
    banner = row[6]
    if match:
        meta.update(match["filled"])
        banner = card.get("checkedBanner") if card.get("checkedBanner") in match["bannerUrls"] else next(iter(match["bannerUrls"]),None)
    return dict(card,state=state,chapterList=chapters,bannerUrl=banner,metadata=meta,linked=match,
                activeChapter=current.get("chapter") if state=="Collecting" else None)

