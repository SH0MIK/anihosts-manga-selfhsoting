import json
v = json.loads(open('catalog-pipeline/output/main_validation.json').read())
print('Counts:', json.dumps(v['counts'], indent=2))
print()
print('Candidates:', len(v['candidates']))
for mid, rec in list(v['candidates'].items())[:5]:
    print(f'  {mid}: {rec.get("title","?")} -> {rec.get("status","?")}')