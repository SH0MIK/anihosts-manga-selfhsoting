import sqlite3
db = sqlite3.connect('catalog-pipeline/output/catalog_master.db')
for prov in ['mangafire', 'baetoon', 'yaoi']:
    c = db.execute("SELECT count(*) FROM provider_fallbacks WHERE provider=?", (prov,)).fetchone()[0]
    print(f'{prov}: {c}')
db.close()