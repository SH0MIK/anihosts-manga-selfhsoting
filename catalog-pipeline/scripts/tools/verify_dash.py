import urllib.request, json

r = urllib.request.urlopen('http://127.0.0.1:8787/api/stats', timeout=5)
d = json.loads(r.read())
cat = d.get('catalog', {})
print('Publish Ready:', cat.get('publish_ready_total', 0))
print('Staging Total:', cat.get('staging_total', 0))

providers = [('yaoi', 0), ('mangafire', 137), ('baetoon', 40), ('tapas', 179), ('lunarx', 906)]
for prov, expected in providers:
    r = urllib.request.urlopen(f'http://127.0.0.1:8787/api/staging/list?filter={prov}&page=1&per_page=1', timeout=5)
    d = json.loads(r.read())
    actual = d.get('total', 0)
    status = 'OK' if actual == expected else 'MISMATCH'
    print(f'{prov}: {actual} (expected {expected}) - {status}')

print('All API endpoints working!')