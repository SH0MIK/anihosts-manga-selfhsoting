"""Check public Tapas poster headers, never storing downloaded images."""
import concurrent.futures, json, subprocess, re, struct
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from config import INPUT_DIR
out=Path(__file__).resolve().parents[2]/"output"
rows=json.loads((out/"tapas_snapshot.json").read_text())
linked={x["tapas_id"] for x in json.loads((out/"tapas_mappings.json").read_text())}
eligible=linked|{x["tid"] for x in rows if x["kind"]=="comic"}
raw=json.loads((INPUT_DIR/"tapas_series(4).json").read_text(encoding="utf-8-sig"))

def check(t):
    url=t["poster"]
    if not url or not re.fullmatch(r"https://us-a[.]tapas[.]io/sa/[a-zA-Z0-9/_-]+[.](?:jpg|jpeg|png)",url):
        return None
    p=subprocess.run(["curl.exe","-fs","--max-time","12","--max-filesize","5000000","--range","0-65535",url],stdout=subprocess.PIPE)
    b=p.stdout
    if p.returncode: return None
    if b.startswith(b"\x89PNG") and len(b)>=24:
        w,h=struct.unpack(">II",b[16:24])
    elif b.startswith(b"\xff\xd8"):
        i=2
        while i+9<len(b) and b[i]==255:
            if b[i+1] in (192,193,194):
                h,w=struct.unpack(">HH",b[i+5:i+9])
                break
            i+=2+int.from_bytes(b[i+2:i+4],"big")
        else: return None
    else: return None
    return dict(url=url,width=w,height=h)

ts=[t for t in raw if (t["id"] in eligible or t["meta_tags"].get("og:title","").endswith("| Tapas Web Comics")) and t["id"] in {r["tid"] for r in rows}]
with concurrent.futures.ThreadPoolExecutor(4) as pool:
    info={t["id"]:v for t,v in zip(ts,pool.map(check,ts)) if v}
print(len(ts),len(info),list((v["width"],v["height"]) for v in info.values())[:6])
(out/"tapas_art.json").write_text(json.dumps(info,indent=2),encoding="utf8")

