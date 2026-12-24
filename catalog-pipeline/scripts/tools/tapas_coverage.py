"""Report Tapas coverage from the local master without modifying any chapter."""
import csv, sqlite3, json
from pathlib import Path
from collections import Counter

out = Path(__file__).resolve().parents[2] / "output"
db = sqlite3.connect((out / "catalog_master.db").as_uri()+"?mode=ro", uri=True)
db.row_factory = sqlite3.Row
db.execute("BEGIN")
rows = db.execute("""SELECT l.manga_id,l.tapas_id,t.title,l.method,l.episode_refs,
 t.saved_chapters,t.chapters_with_images,t.saved_image_urls,
 CASE WHEN length(t.primary_poster)>0 THEN 1 ELSE 0 END has_poster,
 t.has_real_wide_banner has_banner, t.sources
 FROM tapas_links l JOIN titles t USING(manga_id)
 ORDER BY t.saved_chapters,t.title""").fetchall()
counts = Counter()
with (out/"tapas_coverage.csv").open("w",encoding="utf-8-sig",newline="") as f:
    w = csv.writer(f)
    w.writerow(["coverage","catalog_id","tapas_id","title","match","episode_refs","saved_chapters","chapters_with_images","page_urls","poster","banner","chapter_sources","separate_fallback_chapters"])
    for r in rows:
        mid = r["manga_id"]
        sources = list(db.execute("SELECT source,count(*) FROM chapters WHERE manga_id=? GROUP BY source",(mid,)))
        assert sum(n for s,n in sources)==r["saved_chapters"], mid
        fallback = sum(len(json.loads(b)) for b, in db.execute("SELECT bundles FROM provider_fallbacks WHERE manga_id=?",(mid,)))
        status = "no chapters" if not sources else "no pages" if not r["chapters_with_images"] else "some pages"
        counts[status]+=1
        counts["fallback chapters"]+=fallback
        counts["fallback without main chapters"]+=int(bool(fallback and not sources))
        counts["references"]+=len(json.loads(r["episode_refs"]))
        title=r["title"]
        w.writerow([status,mid,r["tapas_id"],"'"+title if title.startswith(("=","+","-","@")) else title,r["method"],len(json.loads(r["episode_refs"])),r["saved_chapters"],r["chapters_with_images"],r["saved_image_urls"],r["has_poster"],r["has_banner"]," | ".join(f"{s} ({n})" for s,n in sources),fallback])
print(dict(counts))
db.close()
