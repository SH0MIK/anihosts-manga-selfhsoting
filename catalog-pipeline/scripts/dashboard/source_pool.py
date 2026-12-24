"""In-memory joins across the collector. Keep source rows and releases immutable."""
import json
from collections import defaultdict
import trio_metadata as trio

ANCHORS = ("mal_id", "anilist_id", "kitsu_id", "mangadex_id")
FIELDS = ("type", "status", "year", "genres", "authors", "synopsis", "total_chapters")


def identity(row, meta):
    ids = {k: v for k, v in (meta.get("ids") or {}).items()
           if k.endswith(("_id", "_hid")) and isinstance(v, (str, int)) and str(v) not in ("", "0")}
    for k, v in zip(ANCHORS, row[3:5]):
        if v:
            ids[k] = v
    return ids


def anchors(ids):
    return {(k, str(ids[k])) for k in ANCHORS if ids.get(k)}


def names(row, meta):
    return {trio.key(n) for n in [row[2], meta.get("english_title"), *(meta.get("aliases") or [])]
            if isinstance(n, str)} - {""}


def urls(values):
    return list(dict.fromkeys(clean for v in values if (clean := trio.valid_url(v))))


class Pool:
    def __init__(self, engine):
        self.engine = engine
        self.index = defaultdict(set)
        self.art = {}

    def observe(self, row, old):
        # Called under the collector lock. A page update needs no reindex.
        if old == row:
            return
        key = row[:2]
        for record, add in ((old, False), (row, True)):
            if not record:
                continue
            meta = json.loads(record[7])
            tokens = anchors(identity(record, meta)) | {("name", n) for n in names(record, meta)}
            for token in tokens:
                if add:
                    self.index[token].add(key)
                else:
                    self.index[token].discard(key)
                    if not self.index[token]:
                        del self.index[token]

    def artwork(self, mid, posters, banners):
        def decode(value):
            try:
                items = json.loads(value or "[]")
                return urls(items) if isinstance(items, list) else []
            except (ValueError, TypeError):
                return []
        values = decode(posters), decode(banners)
        if any(values):
            with self.engine.lock:
                self.art[mid] = values

    def resolve(self, row, review=False):
        meta = json.loads(row[7])
        ids = identity(row, meta)
        original = anchors(ids)
        titles = names(row, meta)
        with self.engine.lock:
            keys = {key for a in original for key in self.index.get(a, ())}
            if review:
                keys.update(key for n in titles for key in self.index.get(("name", n), ()))
            records = [self.engine.rows[k] for k in sorted(keys) if k != row[:2]]

        linked, pending, conflicts = [], [], set()
        observed = [ids]
        for other, bundle in records:
            details = json.loads(other[7])
            foreign = identity(other, details)
            common = original & anchors(foreign)
            if common:
                observed.append(foreign)
            same_title = bool(titles & names(other, details))
            if not common or not same_title:
                if review and same_title:
                    pending.append(dict(source=other[0], series_id=other[1], title=other[2]))
                continue
            linked.append((other, bundle, details, foreign))

        # A partial ID must never act as a bridge between contradictory mappings.
        for k in ANCHORS + ("manga_id",):
            if len({str(d[k]) for d in observed if d.get(k)}) > 1:
                conflicts.add(k)
        blocked = bool(conflicts)
        if blocked:
            linked.clear()
        providers = []
        posters, banners = [], []
        seen = set()
        for other, _, details, foreign in [(row, None, meta, ids), *linked]:
            posters.append(other[5])
            banners.append(other[6])
            mid = foreign.get("manga_id")
            if mid and mid not in seen and details.get("origin") == "catalogue · "+str(mid):
                seen.add(mid)
                p, b = self.art.get(mid, ([], []))
                posters.extend(p)
                banners.extend(b)
        for other, bundle, details, foreign in linked:
            providers.append(dict(source=other[0], series_id=other[1], origin=details.get("origin"),
                                  chapters=len(bundle), pages=getattr(bundle, "pages", 0)))
        filled = {}
        for k in FIELDS:
            if not meta.get(k):
                value = next((d[k] for _, _, d, _ in linked if d.get(k)), None)
                if value:
                    filled[k] = value
        for _, _, _, foreign in linked:
            for k, v in foreign.items():
                if k in ids and str(ids[k]) != str(v):
                    conflicts.add(k)
                elif k not in conflicts:
                    ids[k] = v
        for k in conflicts:
            if k not in identity(row, meta):
                ids.pop(k, None)
        p = urls(posters)
        paths = {u.split("?")[0] for u in p}
        b = [u for u in urls(banners) if u.split("?")[0] not in paths]
        providers.sort(key=lambda d: (-d["pages"], -d["chapters"], d["source"]))
        return dict(sources=providers, review=pending, blocked=blocked, conflicts=sorted(conflicts),
                    mappingIds=ids, posterUrls=p, bannerUrls=b, filled=filled)


def effective(row, match):
    # No source evidence is changed. Verification must still check the external IDs.
    ids = match["mappingIds"]
    return (*row[:3], row[3] or trio.number(ids.get("mal_id")), row[4] or trio.number(ids.get("anilist_id")),
            next(iter(match["posterUrls"]), None), next(iter(match["bannerUrls"]), None), row[7])


