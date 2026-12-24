import sharp from 'sharp'
import {createHash} from 'node:crypto'
import {readFileSync} from 'node:fs'
import worker from '../proxy/worker_v5.js'
const input=JSON.parse(readFileSync(0,'utf8'))
const remote=globalThis.fetch
globalThis.fetch=async (url,options={})=>{
  const res=await remote(url,{...options,redirect:'error',signal:AbortSignal.timeout(12000)})
  if(+res.headers.get('content-length')>25000000)throw Error('oversized')
  if(!res.ok)throw Error('HTTP '+res.status)
  const bytes=await res.arrayBuffer()
  if(bytes.byteLength>25000000)throw Error('oversized')
  return new Response(bytes,{status:res.status,headers:res.headers})
}
async function check(url,kind){
  const u=new URL(url)
  if(u.protocol!=='https:'||u.port||u.username||u.password||!/(^|\.)(mangadex\.network|mangadex\.org|pstatic\.net|anilistcdn\.com|anilist\.co|kitsu\.app|kitsu\.io|comick\.pictures|aniworks\.net|atsu\.moe|mangadot\.net|tapas\.io|webtoons\.com|mangabaka\.dev|mangabaka\.org)$/i.test(u.hostname))throw Error('unsupported host')
  const res=/(^|\.)(mangadex\.network|pstatic\.net)$/.test(u.hostname)
    ? await worker.fetch(new Request('http://localhost/img?url='+encodeURIComponent(url)),{},{}):await fetch(url)
  if(res.status!==200||!/^image\/(jpeg|png|webp|avif)/i.test(res.headers.get('content-type')||''))throw Error('image HTTP '+res.status)
  const bytes=Buffer.from(await res.arrayBuffer())
  const img=sharp(bytes,{failOn:'warning',limitInputPixels:55000000}).rotate().flatten({background:'#fff'})
  const {data,info:{width:w,height:h}}=await img.greyscale().raw().toBuffer({resolveWithObject:true})
  if(kind==='poster'&&!(w>=240&&h>=340&&w/h>=.45&&w/h<=.85))throw Error('portrait dimensions')
  if(kind==='banner'&&!(w>=640&&h>=180&&w/h>=1.75&&w/h<=5))throw Error('wide dimensions')
  if(kind==='page'&&(w<240||h<100))throw Error('page dimensions')
  let sum=0,sq=0,edge=0,n=0
  for(let i=w+1;i<data.length-w-1;i+=3){
    if(i%w===0||i%w===w-1)continue
    const v=data[i];sum+=v;sq+=v*v;n++
    edge+=(4*v-data[i-1]-data[i+1]-data[i-w]-data[i+w])**2
  }
  if(!n||sq/n-(sum/n)**2<35||edge/n<12)throw Error('blank or low detail')
  return {url,w,h,hash:createHash('sha256').update(data).digest('hex')}
}
async function choose(urls,kind){
  let last='missing'
  for(const u of new Set(urls.filter(Boolean)))try{return await check(u,kind)}catch(e){last=e.message}
  throw Error(kind+': '+last)
}
try{
  const poster=await choose(input.posters,'poster'),banner=await choose(input.banners,'banner')
  const pages=[],seen=new Set()
  for(let i=0;i<input.pages.length;i+=4){
    for(const p of await Promise.all(input.pages.slice(i,i+4).map(u=>choose([u],'page')))){
    if(seen.has(p.hash))throw Error('duplicate page content')
    seen.add(p.hash);pages.push(p.hash)}
  }
  console.log(JSON.stringify({poster,banner,pages}))
}catch(e){console.log(JSON.stringify({error:e.message}))}



