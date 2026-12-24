"""Check provider identity and final chapter/volume declarations. Never infer unknown totals."""
from pathlib import Path
import json,sqlite3,subprocess,re,urllib.parse
out=Path(__file__).resolve().parents[2]/"output"
db=sqlite3.connect((out/"catalog_master.db").as_uri()+"?mode=ro",uri=True)
records=json.loads((out/"main_validation.json").read_text())["candidates"]
ids=[db.execute("SELECT mangadex_id FROM mappings WHERE manga_id=?",(m,)).fetchone()[0]
     for m,r in records.items() if "fingerprint" in r]
ids=sorted({i for i in ids if i and re.fullmatch("[0-9a-f-]{36}",i)})
results={}
for start in range(0,len(ids),50):
    q=urllib.parse.urlencode([("ids[]",i) for i in ids[start:start+50]]+[("limit",50),("contentRating[]","safe")])
    data=json.loads(subprocess.check_output(["curl.exe","-fsS","--max-time","25","https://api.mangadex.org/manga?"+q]))
    for item in data["data"]:
        a=item["attributes"]
        results[item["id"]]=dict(mal=(a.get("links") or {}).get("mal"),anilist=(a.get("links") or {}).get("al"),
            volume=a.get("lastVolume"),chapter=a.get("lastChapter"),title=a.get("title"),updated=a.get("updatedAt"))
print(len(results),"public records")
(out/"main_source_checks.json").write_text(json.dumps(results,indent=2),encoding="utf8")
