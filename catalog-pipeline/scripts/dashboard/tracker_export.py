"""Read-only exports. Keep each edition and its ordered pages tied to their source."""
import json
import zlib
from collections import defaultdict

FIELDS = ("title_key", "match_basis", "title", "category", "type", "status", "mal_id",
          "anilist_id", "poster_url", "banner_url", "source_count", "source_records_json",
          "chapter_count", "image_count", "chapters_json")


def genres(value):
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.startswith("[") else value
        except ValueError:
            pass
    if isinstance(value, str):
        value = value.split(",")
    return [str(g).strip() for g in value or [] if str(g).strip()]


def release(c):
    return dict(id=c[0], number=c[1], volume=c[2], language=c[3], label=c[4], url=c[5],
                expected=c[6], pages=c[7], state=c[8])


def image_list(bundle, cid):
    chapters = bundle.unpack() if hasattr(bundle, "unpack") else bundle
    if cid not in chapters:
        return None
    return with_images(chapters[cid])


def with_images(c):
    pairs = json.loads(zlib.decompress(c[-1])) if c[-1] else []
    return dict(release(c), images=[dict(index=i, url=u) for i, u in pairs])


def groups(snapshot):
    """Only link an AniList-only record to a MAL group with a unique crosswalk.
    Split conflicting pairs even if a third record lacks the conflicting ID.
    """
    by_mal, by_ani = defaultdict(set), defaultdict(set)
    for (_, _, _, mal, ani, *_), _ in snapshot:
        if mal and ani:
            by_mal[str(mal)].add(str(ani))
            by_ani[str(ani)].add(str(mal))
    grouped = defaultdict(list)
    for row, bundle in snapshot:
        site, sid, _, mal, ani, _, _, raw = row
        mal, ani = str(mal or ""), str(ani or "")
        if not mal and len(by_ani[ani]) == 1:
            mal = next(iter(by_ani[ani]))
        if mal and (len(by_mal[mal]) > 1 or len(by_ani[ani]) > 1):
            key = ("conflict", f"mal:{mal}/anilist:{ani or 'unknown'}")
        elif mal:
            key = ("mal", "mal:" + mal)
        elif ani:
            key = ("conflict" if len(by_ani[ani]) > 1 else "anilist", "anilist:" + ani)
        else:
            mid = (json.loads(raw).get("ids") or {}).get("manga_id")
            key = ("catalogue", "catalogue:" + str(mid)) if mid else ("source", f"{site}:{sid}")
        grouped[key].append((row, bundle))
    for basis, key in sorted(grouped):
        yield basis, key, sorted(grouped[basis, key], key=lambda item: item[0][:2])


def rows(snapshot, sort_key, pool=None):
    for basis, key, records in groups(snapshot):
        providers, chapters, categories = [], [], {}
        page_count = 0
        for row, bundle in records:
            site, sid, title, mal, ani, poster, banner, raw = row
            meta = json.loads(raw)
            ids = dict(meta.get("ids") or {})
            if site == "main" and meta.get("provider"):
                site = meta["provider"]
                sid = ids.get(site+"_id") or sid
            if mal:
                ids.setdefault("mal_id", mal)
            if ani:
                ids.setdefault("anilist_id", ani)
            tags = genres(meta.get("genres"))
            categories.update(dict.fromkeys(tags))
            providers.append(dict(source=site, series_id=sid, title=title, category=tags,
                                  type=meta.get("type"), status=meta.get("status"),
                                  mal_id=mal, anilist_id=ani, mapping_ids=ids,
                                  poster_url=poster, banner_url=banner, origin=meta.get("origin")))
            for c in sorted(bundle.values(), key=sort_key):
                chapters.append(dict(source=site, series_id=sid, **with_images(c)))
                page_count += c[7]

        def first(field):
            return next((p[field] for p in providers if p[field]), None)

        match = None
        if pool and basis != "conflict":
            match = pool.resolve(records[0][0])
            # One copy per group. Keep raw IDs and source chapters separate.
            providers[0]["staging_candidates"] = match
        poster = first("poster_url")
        banner = next((p["banner_url"] for p in providers
                       if p["banner_url"] and p["banner_url"] != poster), None)
        if match:
            poster = poster or next(iter(match["posterUrls"]), None)
            banner = banner or next(iter(match["bannerUrls"]), None)
        yield (key, basis, first("title"), ", ".join(categories), first("type"), first("status"),
               first("mal_id"), first("anilist_id"), poster, banner, len(providers),
               providers, len(chapters), page_count, chapters)

