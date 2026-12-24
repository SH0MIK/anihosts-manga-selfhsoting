import { createServer } from 'node:http';

const escape = s => String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');

export function dashboard(report,rows) {
  return createServer((req,res)=>{
    const headers={'Cache-Control':'no-store','Content-Type':'text/html; charset=utf-8',
      'Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"};
    if (req.headers.host!==`127.0.0.1:${req.socket.localPort}` || req.method!=='GET' || !/^\/(\?|$)/.test(req.url)) {
      res.writeHead(404,headers).end(); return;
    }
    const params=new URLSearchParams(req.url.slice(2));
    const q=(params.get('q')??'').slice(0,100).trim().toLowerCase();
    const stage=params.get('stage');
    const match=rows.filter(r=>(!stage||stage===r.stage)&&(!q||`${r.title} ${r.key}`.toLowerCase().includes(q)));
    const pages=Math.max(1,Math.ceil(match.length/36));
    const page=Math.max(1,Math.min(pages,parseInt(params.get('page'),10)||1));
    const link=(n,label)=> n<1||n>pages?'':`<a href="?${escape(new URLSearchParams({q,stage:stage??'',page:n}))}">${label}</a>`;
    res.writeHead(200,headers).end(`<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>Anihosts · Archive</title><style>
    body{background:#090f18;color:#e1edff;font:16px system-ui;margin:4vw}main{display:grid;gap:12px;grid-template-columns:repeat(auto-fill,minmax(240px,1fr))}
    article,input,select,button{background:#121e2c;color:inherit;border:1px solid #29405c;border-radius:9px;padding:14px;overflow-wrap:anywhere;max-width:100%}
    a,small,button{color:#66efcc}small{display:block;margin-top:12px}form{display:flex;gap:8px;flex-wrap:wrap}h1{letter-spacing:-1px}</style>
    <h1>Anihosts / Archive</h1><p>${report.groups} lookup groups · offline index · no verified reader status</p>
    <form><input name="q" aria-label="Title or key" placeholder="Title or mal:102165" value="${escape(q)}"><select name="stage" aria-label="Stage"><option value="">All stages</option>
    ${Object.entries(report.counts).map(([s,n])=>`<option value="${escape(s)}" ${stage===s?'selected':''}>${escape(s)} (${n})</option>`).join('')}</select><button>Search</button></form>
    <p>${match.length} matches · ${link(page-1,'Previous')} ${page} / ${pages} ${link(page+1,'Next')}</p><main>
    ${match.slice((page-1)*36,page*36).map(r=>`<article>${escape(r.title)}<small>${escape(r.key)} · ${escape(r.stage)}</small></article>`).join('')}</main></html>`);
  });
}