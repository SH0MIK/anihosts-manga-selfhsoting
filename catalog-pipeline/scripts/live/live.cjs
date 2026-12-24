const {chromium}=require('playwright-core'),fs=require('node:fs'),path=require('node:path'),{DatabaseSync}=require('node:sqlite')
const out=path.resolve(__dirname,'../../output'), db=new DatabaseSync(path.join(out,'catalog_master.db'))
db.exec('pragma busy_timeout=15000')
const urls=require('./urls.json'),sleep=n=>new Promise(r=>setTimeout(r,n))
const query=db.prepare("select p.*,t.saved_chapters,t.chapters_with_images, c.episode_total from provider_fallbacks p join titles t using(manga_id) left join provider_counts c on c.provider=p.provider and c.ref=p.title_id where not(t.saved_chapters>0 and t.saved_chapters=t.chapters_with_images) order by coalesce(c.episode_total,99999), t.saved_chapters")
const queue=query.all(),log=(...v)=>console.log(new Date().toISOString(),...v)
const root=path.join(out,'live_editions')
fs.mkdirSync(root,{recursive:true})
function save(x,b){
 const key=[x.provider,x.title_id,b.cid].join('_')
 const file=path.join(root,key+'.json')
 const rec={mid:x.manga_id,src:x.provider,tid:x.title_id,...b}
 if(!fs.existsSync(file))fs.writeFileSync(file,JSON.stringify(rec),{flag:'wx'})
 const info=db.prepare("UPDATE provider_fallbacks SET bundles=json_insert(bundles,'$[#]',json(?)) WHERE provider=? AND title_id=? AND manga_id=? AND NOT EXISTS(SELECT 1 FROM provider_fallbacks p,json_each(p.bundles) j WHERE p.provider=? AND json_extract(j.value,'$.cid')=?)").run(JSON.stringify(b),x.provider,x.title_id,x.manga_id,x.provider,b.cid)
 log(x.provider,x.title_id,'chapter',b.number,'pages',b.pages.length,'added',info.changes)
}
async function visit(p,u){
 const r=await p.goto(u,{waitUntil:'domcontentloaded',timeout:30000})
 if([401,403,429].includes(r.status()))throw Error('STOP '+r.status())
 if(!r.ok()||new URL(p.url()).origin!==new URL(u).origin)throw Error('navigation')
}
async function listing(p,x,u,mf){
 await visit(p,u.titleUrl)
 const selector=mf?'a.chapter__num':'a[href^="/chapter-detail/"]'
 await p.locator(selector).first().waitFor({timeout:14000})
 const text=await p.locator('body').innerText()
 if(!text.toLowerCase().includes(u.title.toLowerCase())||/age verification|adult only|mature content|explicit content/i.test(text)||(mf&&!text.split('\n').slice(0,15).includes('Safe')))throw Error('identity/rating')
 const list=[],seen=new Set()
 for(let i=0;i<150;i++){
  const rows=await p.locator(selector).evaluateAll((as,mf)=>as.map(a=>[a.pathname,a.innerText,mf?a.querySelector('img.flag')?.src:'']),mf)
  const first=rows[0]?.[0]
  if(!first||seen.has(first))break
  seen.add(first)
  for(const [uri,label,flag] of rows){
   if(mf&&(!flag?.endsWith('/gb.png')||!uri.startsWith(new URL(u.titleUrl).pathname+'/chapter/')))continue
   const cid=uri.split('/').pop(),number=label.match(/(?:Ch|C)\.\s*(\d+(?:\.\d+)?)(?=\s|$)/i)?.[1]
   if(!number||!(/^[a-z0-9]+$/i.test(cid)))continue
   list.push({cid,number,volume:label.match(/Vol\s*([\d.]+)/)?.[1]||'',url:new URL(uri,u.titleUrl).href})
  }
  const next=mf?p.locator('button[aria-label="Next page"]').first():p.getByRole('button',{name:'Next ›',exact:true}).first()
  if(!await next.count()||!await next.isEnabled())break
  await next.evaluate(b=>b.click())
  await p.waitForFunction(([s,f])=>document.querySelector(s)&&document.querySelector(s).pathname!==f,[selector,first],{timeout:9000}).catch(()=>{})
  await sleep(500)
 }
 return list.sort((a,b)=>Number(a.number)-Number(b.number))
}
async function reader(p,x,c,mf,title){
 await visit(p,c.url)
 if(new URL(p.url()).pathname!==new URL(c.url).pathname)throw Error('different edition')
 const sel=mf?'.reader-progress':'img[alt*="Page 1"]'
 await p.locator(sel).first().waitFor({state:'attached',timeout:14000})
 if(!(await p.title()).toLowerCase().includes(title.toLowerCase()))throw Error('title mismatch')
 const total=await p.evaluate(m=>m?document.querySelector('.reader-progress')?.childElementCount:Number(document.body.innerText.match(/1\s*\/\s*(\d+)/)?.[1]),mf)
 if(!total||total>600)throw Error('no page count')
 const pages=new Map()
 let stalls=0
 for(let step=0;step<total*3+15&&pages.size<total;step++){
  const before=pages.size
  const items=await p.evaluate(()=>Array.from(document.images,i=>[i.alt,i.currentSrc||i.src]))
  for(const [alt,url] of items){
   const no=Number(alt.match(/Page\s+(\d+)/i)?.[1])
   if(!no||no>total||!url.startsWith('https://'))continue
   const a=new URL(url)
   if(mf){
    if(!/^Page \d+$/i.test(alt)||!/^[-a-z0-9]+\.mfcdn\d*\.(xyz|nl)$/.test(a.hostname)||!a.pathname.startsWith('/mf/'))continue
   }else if(!a.hostname.endsWith('.poke-black-and-white.net')||!a.pathname.includes('/'+x.title_id+'/')||!a.pathname.includes('/en/')||!(a.pathname.endsWith('/'+c.cid+'-'+String(no).padStart(3,'0')+'.webp') || (a.pathname.split('/')[4]===c.number && a.pathname.endsWith('/en/'+String(no).padStart(3,'0')+'.webp'))))continue
   pages.set(no,url)
  }
  if(pages.size===total)break
  stalls=pages.size===before?stalls+1:0
  if(stalls>12)break
  if(mf){
    await p.keyboard.press('ArrowRight')
    }else{
    let target=1
    while(pages.has(target))target++
    await p.evaluate(n=>document.querySelector('[data-chapter-page-idx="'+n+'"]')?.scrollIntoView({block:'center'}),target-1)
  }
  await sleep(mf?380:300)
 }
 if(pages.size!==total||new Set(pages.values()).size!==total)throw Error('partial '+pages.size+'/'+total)
 return Array.from({length:total},(_,i)=>pages.get(i+1))
}
async function run(browser,src){
 const mf=src==='mangafire'
 const ctx=await browser.newContext({viewport:{width:1280,height:1000}})
 const p=await ctx.newPage()
 let failures=0
 try{
 for(const x of queue.filter(t=>t.provider===src)){
  const u=urls.find(v=>v.titleId===x.title_id)
  if(!u||!u.titleUrl.startsWith(mf?'https://mangafire.to/title/':'https://baetoon.com/title-detail/')||!new URL(u.titleUrl).pathname.includes(x.title_id)||(mf&&u.contentRating!=='safe'))continue
  const listFile=path.join(root,src+'_'+x.title_id+'.list.json')
  if(process.argv.includes('--lists-only') && fs.existsSync(listFile))continue
  const done=new Set(JSON.parse(x.bundles).map(b=>Number(b.number)))
  try{
   const chapters=await listing(p,x,u,mf)
   log(src,x.title_id,'listed',chapters.length,'existing',done.size)
   fs.writeFileSync(path.join(root,src+'_'+x.title_id+'.list.json'),JSON.stringify({mid:x.manga_id,tid:x.title_id,src,chapters}))
   if(process.argv.includes('--lists-only')){
    await sleep(1500)
    continue
   }
   let misses=0
   for(const c of chapters){
    if(done.has(Number(c.number)))continue
    await sleep(1200)
    try{
     const pages=await reader(p,x,c,mf,u.title)
     save(x,{...c,pages})
     done.add(Number(c.number));misses=0;failures=0
    }catch(e){
     if(e.message.startsWith('STOP'))throw e
     log(src,x.title_id,c.number,e.message.split('\n')[0])
     if(++misses>=3)break
    }
   }
   if(misses>=3)failures++
  }catch(e){log(src,e.message.split('\n')[0]);if(e.message.startsWith('STOP'))break;failures++}
  if(failures>=4)break
  await sleep(1200)
 }
 }finally{await ctx.close()}
 log(src,'finished')
}
;(async()=>{log('start',queue.length);const b=await chromium.launch({channel:'chrome'});try{await Promise.all(['mangafire','baetoon'].filter(s=>!process.argv[2]||process.argv[2]===s).map(s=>run(b,s)))}finally{await b.close();db.close()}})().catch(e=>{console.error(e);process.exitCode=1})


