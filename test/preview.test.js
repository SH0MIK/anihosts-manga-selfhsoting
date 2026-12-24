import test from 'node:test';
import assert from 'node:assert/strict';
import { once } from 'node:events';
import { dashboard } from '../src/dashboard.js';
import { archive,scan } from '../src/archive.js';
import { existsSync } from 'node:fs';

test('loopback preview escapes untrusted text, filters and denies writes',async t=>{
  const server=dashboard({groups:1,counts:{mappingReview:1}},[{title:'<script>bad()</script>',key:'mal:123',stage:'mappingReview'}]);
  server.listen(0,'127.0.0.1');
  await once(server,'listening');
  t.after(()=>server.close());
  const url=`http://127.0.0.1:${server.address().port}/`;
  const html=await (await fetch(url+'?q=123')).text();
  assert.match(html,/&lt;script&gt;/);
  assert.doesNotMatch(html,/<script>/);
  assert.match(await (await fetch(url+'?q=missing')).text(),/0 matches/);
  assert.equal((await fetch(url,{method:'POST'})).status,404);
});

test('private index totals and invalid manifest guard',{
  skip:!existsSync(new URL('../Anihosts-Data/manifest.json',import.meta.url))
},async()=>{
  const data=await archive();
  const result=await scan(data);
  assert.equal(Object.values(result.counts).reduce((a,b)=>a+b,0),data.stats.groups);
  const files=data.files.map((f,i)=>i===0?{...f,sha256:'invalid'}:f);
  await assert.rejects(scan({...data,files},{full:true}),/Source mismatch/);
});