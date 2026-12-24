import sqlite3
from pathlib import Path

db_path = Path("catalog-pipeline/output/catalog_master.db")
db = sqlite3.connect(str(db_path))
db.row_factory = sqlite3.Row

print("=== DATABASE TABLES AND COUNTS ===")
tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
for t in tables:
    try:
        c = db.execute(f"SELECT count(*) FROM [{t}]").fetchone()[0]
        print(f"  {t}: {c:,}")
    except Exception as e:
        print(f"  {t}: ERROR {e}")

print("\n=== MAIN CATALOGUE ELIGIBILITY (main_verified.db) ===")
mv = sqlite3.connect("catalog-pipeline/output/main_verified.db")
mv.row_factory = sqlite3.Row
mv_tables = [r[0] for r in mv.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
for t in mv_tables:
    try:
        c = mv.execute(f"SELECT count(*) FROM [{t}]").fetchone()[0]
        print(f"  {t}: {c:,}")
    except Exception as e:
        print(f"  {t}: ERROR {e}")
mv.close()

print("\n=== PROVIDER LINKS ===")
for tbl in ["lunarx_links", "tapas_links", "provider_fallbacks", "provider_counts"]:
    try:
        c = db.execute(f"SELECT count(*) FROM [{tbl}]").fetchone()[0]
        print(f"  {tbl}: {c:,}")
    except Exception as e:
        print(f"  {tbl}: NOT FOUND")

print("\n=== TITLES BY TIER ===")
try:
    for row in db.execute("SELECT catalog_tier, count(*) as c FROM chapter_completeness GROUP BY catalog_tier ORDER BY c DESC"):
        print(f"  {row['catalog_tier']}: {row['c']:,}")
except Exception as e:
    print(f"  ERROR: {e}")

print("\n=== TITLES WITH CHAPTERS ===")
try:
    for row in db.execute("SELECT saved_chapters, count(*) as c FROM chapter_completeness GROUP BY saved_chapters ORDER BY saved_chapters LIMIT 10"):
        print(f"  {row['saved_chapters']} chapters: {row['c']:,} titles")
except Exception as e:
    print(f"  ERROR: {e}")

print("\n=== POSTER/BANNER COVERAGE ===")
try:
    posters = db.execute("SELECT count(*) FROM titles WHERE trim(coalesce(primary_poster,''))<>''").fetchone()[0]
    banners = db.execute("SELECT count(*) FROM titles WHERE has_real_wide_banner=1").fetchone()[0]
    total = db.execute("SELECT count(*) FROM titles").fetchone()[0]
    print(f"  Total titles: {total:,}")
    print(f"  With poster: {posters:,} ({posters/total*100:.1f}%)")
    print(f"  With wide banner: {banners:,} ({banners/total*100:.1f}%)")
except Exception as e:
    print(f"  ERROR: {e}")

print("\n=== DASHBOARD PROVIDER TABS ===")
with open("catalog-pipeline/scripts/dashboard/dashboard.py", "r", encoding="utf-8") as f:
    content = f.read()
for prov in ["lunarx", "tapas", "mangafire", "baetoon", "yaoi"]:
    count = content.lower().count(prov.lower())
    print(f"  {prov}: {count} references")

db.close()
print("\n=== DIAG COMPLETE ===")