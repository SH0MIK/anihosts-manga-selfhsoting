import json, sqlite3

# Check main_validation
with open('catalog-pipeline/output/main_validation.json') as f:
    val = json.load(f)
print('=== Main Validation ===')
print('Counts:', json.dumps(val['counts'], indent=2))
print('Candidates:', len(val['candidates']))
print()

# Check main_source_checks
with open('catalog-pipeline/output/main_source_checks.json') as f:
    checks = json.load(f)
print('=== Source Checks ===')
print('Total source records:', len(checks))
valid = sum(1 for v in checks.values() if v.get('mal') and v.get('chapter') and v.get('volume'))
print('Valid (mal+chapter+volume):', valid)
print()

# Check main_verified.db
db = sqlite3.connect('catalog-pipeline/output/main_verified.db')
titles = db.execute('SELECT count(*) FROM titles').fetchone()[0]
chapters = db.execute('SELECT count(*) FROM chapters').fetchone()[0]
images = db.execute('SELECT count(*) FROM chapter_images').fetchone()[0]
volumes = db.execute('SELECT count(*) FROM volumes').fetchone()[0]
print('=== Main Verified DB ===')
print(f'Titles: {titles}, Chapters: {chapters}, Images: {images}, Volumes: {volumes}')
db.close()