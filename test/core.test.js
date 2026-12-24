import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { Registry, affordable } from '../src/registry.js';
import { inspectTitle, readback } from '../src/chapters.js';
import { classify, identities, publicCatalog } from '../src/catalog.js';

const budget={balance:250000,cost:20000,checkpoint:10000,margin:20000,at:1000,verified:true,exclusive:true,diskSafe:true};
test('reserve, unknown, stale and shared budget',()=>{
  assert.ok(affordable(budget,1000));
  for(const b of [null,{...budget,balance:249999},{...budget,cost:NaN},{...budget,exclusive:false}]) assert.ok(!affordable(b,1000));
  assert.ok(!affordable(budget,62000));
});
test('one title; expired chapter lease stays blocked',t=>{
  let now=1000;
  const q=new Registry(':memory:',()=>now);t.after(()=>q.close());
  assert.ok(q.enqueue('chapter','A'));
  assert.ok(!q.enqueue('chapter','B'));
  assert.equal(q.claim(2,budget),null);
  const job=q.claim(3,budget);
  assert.ok(job);
  assert.equal(q.claim(3,budget),null);
  now+=30001;
  assert.throws(()=>q.update(job,'done',budget,'a'.repeat(64)));
  assert.equal(q.claim(3,budget),null);
  assert.equal(q.summary()[0].status,'blocked');
  assert.ok(!q.enqueue('chapter','B'));
});
test('idempotent retries, pause, fencing and completion receipt',t=>{
  let now=1000;
  const q=new Registry(':memory:',()=>now);t.after(()=>q.close());
  q.enqueue('mapping','x');assert.ok(!q.enqueue('mapping','x'));
  const job=q.claim(2,budget);
  q.update(job,'fail',budget);assert.equal(q.claim(2,budget),null);
  now+=3000;
  const next=q.claim(2,budget);
  assert.throws(()=>q.update(job,'heartbeat',budget));
  q.pause();assert.throws(()=>q.update(next,'heartbeat',budget));q.pause(false);
  q.update(next,'heartbeat',budget);
  assert.throws(()=>q.update(next,'done',budget));
  q.update(next,'done',budget,'a'.repeat(64));
  assert.equal(q.summary()[0].status,'done');
});
test('ordered one-shot and decimal manifest rejects ambiguous state',()=>{
  const plan={titleId:'abc',mal:123,edition:'a',language:'en',sourceTitle:'s',rightsConfirmed:true,
    chapters:['0','0.1'].map((number,i)=>({uuid:`ch${i}`,number,revision:'1',count:1,hashes:[String(i).repeat(64)]}))};
  const digest=createHash('sha256').update(JSON.stringify(plan)).digest('hex');
  const rows=plan.chapters.map((c,i)=>({chapter:c.uuid,page:1,digest,id:`id${i}`,inflight:false,localHash:c.hashes[0],remoteHash:c.hashes[0]})).reverse();
  const check=()=>inspectTitle(plan,{mal:123,digest},rows);
  assert.deepEqual(check().orderedIds,['id0','id1']);
  rows[0].id='id0';assert.equal(check().state,'blocked');
  rows[0].id=null;rows[0].remoteHash=null;assert.equal(check().state,'remaining');
  rows[1].remoteHash=null;assert.equal(check().state,'verify-only');
  rows[0].inflight=true;assert.equal(check().state,'blocked');
  rows.shift();assert.equal(check().state,'blocked');
  assert.throws(()=>readback(Buffer.from('abc'),'image/jpeg',403,10));
  assert.throws(()=>readback(Buffer.from('<html>'),'image/jpeg',200,10));
});
test('catalog overlap and art restrictions',()=>{
  const g={key:'mal:55',title:'Sample',flags:[],anilistIds:['88'],poster:'https://s4.anilist.co/x',banner:'https://example.org/b'};
  assert.equal(classify(g),'artworkMissing');
  assert.equal(classify({...g,title:'Dragon Ball Z'}),'excludedReview');
  assert.equal(classify(g,identities([{mal_id:55,anilist_id:89}])),'conflictReview');
  assert.equal(classify(g,identities([{mal_id:55,anilist_id:88}])),'existingPair');
});
test('pagination guards',async()=>{
  const first={offset:0,total:2,items:[{id:1}]};
  const read=second=>publicCatalog(async url=>Response.json(url.endsWith('=0')?first:second));
  const last={offset:1,total:2,items:[{id:2}]};
  assert.equal((await read(last)).length,2);
  for(const bad of [first,{...last,total:3},{...last,items:[]},{...last,items:[{id:1}]}]) await assert.rejects(read(bad));
  await assert.rejects(publicCatalog(async()=>new Response(null,{status:429})),/429/);
});