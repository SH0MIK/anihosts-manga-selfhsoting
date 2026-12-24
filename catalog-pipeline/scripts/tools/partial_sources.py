"""Refresh safe public chapter metadata for partial-volume candidates."""
import json,sqlite3,subprocess,time,re,urllib.parse
from pathlib import Path
out=Path(__file__).resolve().parents[2]/"output"
source=out/"partial_sources.json"
focused_source=out/"main_sources.json"

def metadata(focused=True):
    original=json.loads(source.read_text())
    if focused and focused_source.exists():
        newer=json.loads(focused_source.read_text())
        if newer["time"]>original["time"]:return newer
    return original
_selection="""SELECT t.manga_id,t.title,m.mal_id,m.mangadex_id,m.anilist_id,m.kitsu_id,c.chapter_id,c.volume,c.chapter_number,c.pages,c.language
FROM titles t JOIN mappings m USING(manga_id) JOIN chapters c USING(manga_id)
WHERE lower(t.type) IN ('manga','manhwa','manhua','webtoon','one-shot','comic')
AND t.manga_id='mal_'||m.mal_id AND m.mal_id>0
AND (length(t.primary_banner)>0 OR t.fallback_banner_count>0)
AND (length(t.primary_poster)>0 OR t.fallback_poster_count>0)
AND c.pages>0 AND ({page_condition}) AND c.language='en' AND c.source='mangadex'
AND CAST(c.volume AS INTEGER)>0 AND CAST(c.chapter_number AS REAL)>0
AND NOT EXISTS(SELECT 1 FROM franchise_members f WHERE f.manga_id=t.manga_id AND f.is_official=0)
ORDER BY CASE WHEN c.pages>=4 THEN 0 ELSE 1 END, t.saved_chapters, CAST(c.volume AS REAL),CAST(c.chapter_number AS REAL),c.pages"""
query=_selection.format(page_condition="c.pages=c.image_count AND c.has_images")
missing_query=_selection.format(page_condition="coalesce(c.image_count,0)=0 AND coalesce(c.has_images,0)=0")
def get(kind,ids):
    params=[('ids[]',i) for i in ids]+[('limit',len(ids)),('contentRating[]','safe')]
    url='https://api.mangadex.org/'+kind+'?'+urllib.parse.urlencode(params)
    data=json.loads(subprocess.check_output(['curl.exe','-fsS','--max-time','20','--retry','1',url]))
    time.sleep(.5)
    return data['data']
def save(data,path=source):
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data),encoding='utf8')
    tmp.replace(path)
def run(focus=None):
    db=sqlite3.connect((out/'catalog_master.db').as_uri()+'?mode=ro',uri=True,timeout=30)
    db.row_factory=sqlite3.Row
    db.execute('PRAGMA temp_store=MEMORY')
    rows=db.execute(query).fetchall()
    db.close()
    if focus is not None:
        rows=[r for r in rows if r['manga_id'] in focus]
        if not rows or set(r['manga_id'] for r in rows)!=set(focus):
            raise ValueError("Focused selection changed. Keeping previous source snapshot.")
    ids=list(dict.fromkeys(r['mangadex_id'] for r in rows if re.fullmatch('[a-f0-9-]{36}',r['mangadex_id'] or '')))
    print('titles',len(ids),'chapters',len(rows),flush=True)
    data={'time':time.time(),'manga':{},'chapters':{}}
    if focus is not None:data['focus']=sorted(focus)
    def collect(items,kind):
        for i in range(0,len(items),40):
            for item in get(kind,items[i:i+40]):
                a=item['attributes']
                if kind=='manga':
                    if a.get('contentRating')!='safe':continue
                    data['manga'][item['id']]=dict(names=[v for obj in [a['title'],*a.get('altTitles',[])] for v in obj.values()],links=a.get('links') or {},vol=a.get('lastVolume'),last=a.get('lastChapter'))
                else:
                    owners=[r['id'] for r in item['relationships'] if r['type']=='manga']
                    if len(owners)==1 and owners[0] in data['manga']:
                        data['chapters'][item['id']]=dict(owner=owners[0],volume=a.get('volume'),chapter=a.get('chapter'),pages=a.get('pages'),language=a.get('translatedLanguage'))
            print(kind,i,len(data['manga']),len(data['chapters']),flush=True)
    collect(ids,'manga')
    eligible=[r for r in rows if str(data['manga'].get(r['mangadex_id'],{}).get('links',{}).get('mal'))==str(r['mal_id'])]
    first={}
    for r in eligible: first.setdefault(r['manga_id'],r['chapter_id'])
    collect(list(dict.fromkeys([*first.values(),*(r['chapter_id'] for r in eligible)])),'chapter')
    if not data['chapters']:raise ValueError('No chapter metadata returned')
    if focus is not None:
        if set(r['manga_id'] for r in eligible)!=set(focus):
            raise ValueError('Unconfirmed MangaDex/MAL title link. Keeping previous source snapshot.')
        save(data,focused_source)
    else:save(data)
    return data
if __name__=='__main__':run()
