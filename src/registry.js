import { DatabaseSync } from 'node:sqlite';
import { randomUUID } from 'node:crypto';

// Integer microdollars. Require an independently verified account estimate.
export function affordable(b, now) {
  if (!b || b.verified !== true || b.diskSafe !== true || b.exclusive !== true) return false;
  const {balance,cost,checkpoint,margin,at} = b;
  return [balance,cost,checkpoint,margin,at].every(n => Number.isSafeInteger(n) && n >= 0) &&
    at <= now && now-at <= 60000 && cost > 0 && checkpoint > 0 && margin > 0 &&
    balance-cost-checkpoint-margin >= 200000;
}

const routes = {catalog:1, mapping:2, chapter:3, artwork:4};
export class Registry {
  constructor(path = ':memory:', clock = Date.now) {
    this.clock = clock;
    this.db = new DatabaseSync(path);
    this.db.exec(`PRAGMA busy_timeout=5000;
      CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, vm INTEGER NOT NULL, priority INTEGER NOT NULL,
        state TEXT DEFAULT 'queued', token TEXT UNIQUE, beat INTEGER, expires INTEGER,
        attempts INTEGER DEFAULT 0, receipt TEXT, retry INTEGER DEFAULT 0);
      CREATE UNIQUE INDEX IF NOT EXISTS occupied ON jobs(vm) WHERE state='running';
      CREATE UNIQUE INDEX IF NOT EXISTS title_gate ON jobs(kind) WHERE kind='chapter' AND state!='done';
      CREATE TABLE IF NOT EXISTS controls (id INTEGER PRIMARY KEY, paused INTEGER);
      INSERT OR IGNORE INTO controls VALUES (1,0);`);
  }
  close() { this.db.close(); }
  pause(value=true) {
    this.db.prepare('UPDATE controls SET paused=? WHERE id=1').run(value ? 1 : 0);
  }
  enqueue(kind,key,priority=0) {
    if (!Object.hasOwn(routes,kind) || !key || !Number.isSafeInteger(priority)) throw new Error('Invalid job');
    return this.db.prepare('INSERT INTO jobs(id,kind,vm,priority) VALUES(?,?,?,?) ON CONFLICT DO NOTHING')
      .run(`${kind}:${key}`,kind,routes[kind],priority).changes === 1;
  }
  claim(vm,budget) {
    const now=this.clock();
    if (!affordable(budget,now)) return null;
    this.db.prepare(`UPDATE jobs SET state=CASE WHEN kind='chapter' OR attempts>=4 THEN 'blocked' ELSE 'queued' END,
      token=NULL WHERE state='running' AND expires<=?`).run(now);
    return this.db.prepare(`UPDATE jobs SET state='running',token=?,beat=?,expires=?,attempts=attempts+1
      WHERE id=(SELECT id FROM jobs WHERE vm=? AND state='queued' AND retry<=? ORDER BY priority DESC,rowid LIMIT 1)
      AND NOT EXISTS(SELECT 1 FROM jobs WHERE vm=? AND state='running') AND (SELECT paused FROM controls WHERE id=1)=0
      RETURNING id,token,attempts`).get(randomUUID(),now,now+30000,vm,now,vm) ?? null;
  }
  update(job,action,budget,receipt) {
    const now=this.clock();
    if (!['heartbeat','done','fail','block'].includes(action)) throw new Error('Invalid action');
    if (action==='done' && !/^[a-f0-9]{64}$/.test(receipt ?? '')) throw new Error('Missing receipt digest');
    const safe = affordable(budget,now);
    const state = action==='fail' ? 'retry' : action==='block' ? 'blocked' : action==='done' ? 'done' : 'running';
    const saved = this.db.prepare(`UPDATE jobs SET state=CASE
        WHEN ?='retry' THEN CASE WHEN kind='chapter' OR attempts>=4 THEN 'blocked' ELSE 'queued' END ELSE ? END,
        beat=?,expires=?,retry=?,receipt=?,token=CASE WHEN ?='running' THEN token END
      WHERE id=? AND token=? AND state='running' AND expires>?
        AND (? IN ('retry','blocked') OR (?=1 AND (SELECT paused FROM controls WHERE id=1)=0))`)
      .run(state,state,now,now+30000,now+1000*2**job.attempts,action==='done'?receipt:null,state,
        job.id,job.token,now,state,safe?1:0);
    if (!saved.changes) throw new Error('Lease expired, paused or unsafe');
  }
  summary() {
    return this.db.prepare(`SELECT vm,kind,CASE WHEN state='running' AND expires<=? THEN 'expired' ELSE state END AS status,
      count(*) AS total FROM jobs GROUP BY vm,kind,status`).all(this.clock());
  }
}