import sqlite3
db = sqlite3.connect('catalog-pipeline/output/main_verified.db')
tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
print('Tables:', tables)
for t in tables:
    try:
        c = db.execute(f'SELECT count(*) FROM [{t}]').fetchone()[0]
        print(f'  {t}: {c:,}')
    except Exception as e:
        print(f'  {t}: ERROR {e}')
db.close()