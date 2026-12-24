import urllib.request, json
try:
    r = urllib.request.urlopen('http://127.0.0.1:8787/api/stats', timeout=5)
    data = json.loads(r.read())
    print('Stats:', json.dumps(data, indent=2)[:1000])
except Exception as e:
    print('Error:', e)

try:
    r = urllib.request.urlopen('http://127.0.0.1:8787/', timeout=5)
    html = r.read().decode()
    print('Homepage size:', len(html), 'chars')
    print('Has Yaoi tab:', 'yaoi' in html.lower())
    print('Has Tapas tab:', 'tapas' in html.lower())
    print('Has MangaFire tab:', 'mangafire' in html.lower())
except Exception as e:
    print('Error:', e)