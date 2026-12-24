import { archive, scan } from './archive.js';
import { publicCatalog } from './catalog.js';
import { dashboard } from './dashboard.js';

async function main(command='status') {
  const data = await archive();
  if (command==='status') return {
    mode:'offline', source:'manifest only', files:data.files.length, records:data.stats.total,
    groups:data.stats.groups, uploads:'disabled', publication:'disabled', workers:'not connected'
  };
  if (command==='audit') return scan(data,{full:true});
  if (command==='compare') return scan(data,{publicRows:await publicCatalog()});
  if (command==='plan') {
    const {Registry} = await import('./registry.js');
    const queue = new Registry();
    try {
      const report = await scan(data,{visit(group,stage){
        const kind = {mappingReview:'mapping',artworkMissing:'artwork',artworkReview:'artwork'}[stage];
        if (kind) queue.enqueue(kind,group.key);
      }});
      return {...report, mode:'simulation only', jobs:queue.summary()};
    } finally { queue.close(); }
  }
  if (command==='dashboard') {
    const rows=[];
    const report=await scan(data,{visit({title,key},stage){rows.push({title,key,stage});}});
    const server=dashboard(report,rows);
    await new Promise((resolve,reject)=>server.once('error',reject).listen(3781,'127.0.0.1',resolve));
    return {preview:'http://127.0.0.1:3781', stop:'Ctrl+C'};
  }
  throw new Error('Use status, audit, compare, plan or dashboard');
}

try { console.log(JSON.stringify(await main(process.argv[2]),null,2)); }
catch (error) {
  const code = error.cause?.code ?? error.code;
  const message = /^(Source mismatch|Index mismatch|Catalog paused|Use status|Invalid manifest|Inconsistent catalog|Manifest size|Missing or repeated public ID)/.test(error.message)
    ? error.message : /^[A-Z0-9_]+$/.test(String(code)) ? code : error.name;
  console.error('Stopped:',message);
  process.exitCode=1;
}
