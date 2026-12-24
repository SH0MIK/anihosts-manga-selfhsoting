"""Local structural audit only. No downloads or uploads."""
import csv,json,sqlite3
from collections import Counter
from pathlib import Path
out=Path(__file__).resolve().parents[2]/"output"
db=sqlite3.connect((out/"catalog_master.db").as_uri()+"?mode=ro",uri=True)
db.execute("PRAGMA temp_store=MEMORY")
db.execute("BEGIN")
db.execute("""CREATE TEMP TABLE batches AS
SELECT source,chapter_id,min(manga_id) mid,min(chapter_number) num,count(*) n,
 count(distinct manga_id)=1 AND count(distinct chapter_number)=1 AND
 min(page_no)=1 AND max(page_no)=count(*) AND count(distinct page_no)=count(*) AND
 count(distinct image_url)=count(*) AND min(image_url LIKE 'https://%')=1 AS ok
 FROM chapter_images GROUP BY source,chapter_id""")
db.execute("CREATE UNIQUE INDEX batch_idx ON batches(source,chapter_id)")
db.execute("""CREATE TEMP TABLE owners AS SELECT c.source,c.chapter_id,count(*) owners
FROM chapters c JOIN batches b USING(source,chapter_id) GROUP BY c.source,c.chapter_id""")
counts=Counter()
with (out/"chapter_order_audit.csv").open("w",newline="",encoding="utf8") as fp:
    w=csv.writer(fp)
    w.writerow(["saved_chapters","manga_id","provider","volume","number","language","chapter_id","page_count","structural_check"])
    for row in db.execute("""SELECT t.saved_chapters,b.mid,b.source,c.volume,b.num,c.language,b.chapter_id,b.n,
    CASE WHEN b.ok AND o.owners=1 AND c.manga_id=b.mid AND c.chapter_number=b.num AND c.image_count=b.n
    AND (coalesce(c.pages,0)=0 OR c.pages=b.n) AND c.language<>'' THEN 'consistent' ELSE 'review' END
    FROM batches b LEFT JOIN owners o USING(source,chapter_id)
    LEFT JOIN chapters c ON c.manga_id=b.mid AND c.source=b.source AND c.chapter_id=b.chapter_id
    LEFT JOIN titles t ON t.manga_id=b.mid
    ORDER BY t.saved_chapters,b.mid,cast(c.volume AS REAL),cast(b.num AS REAL),b.source,b.chapter_id"""):
        w.writerow(row)
        counts[row[-1]]+=1
    for mid,src,tid,bundles,n in db.execute("""SELECT p.*,t.saved_chapters FROM provider_fallbacks p
    JOIN titles t USING(manga_id) ORDER BY t.saved_chapters,p.manga_id,p.provider"""):
        for b in json.loads(bundles):
            counts[src]+=1
            counts["fallback_pages"]+=len(b["pages"])
print(dict(counts))
print("chapters without image records",db.execute("SELECT count(*) FROM chapters WHERE coalesce(image_count,0)=0").fetchone()[0])

