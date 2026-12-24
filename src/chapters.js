import { createHash } from 'node:crypto';
import { positive } from './catalog.js';

const text = value => typeof value === 'string' && value.trim().length > 0;
const sha = value => /^[a-f0-9]{64}$/.test(value);
const stop = reason => ({ state: 'blocked', reason });

// Called against an independently approved, immutable snapshot, never a directory listing.
export function inspectTitle(plan, active, records) {
  if (!positive(plan.mal) || ![plan.titleId,plan.edition,plan.language,plan.sourceTitle].every(text) ||
      plan.rightsConfirmed !== true || !plan.chapters?.length) return stop('missing-approval');
  const digest = createHash('sha256').update(JSON.stringify(plan)).digest('hex');
  if (active.mal !== plan.mal || active.digest !== digest) return stop('wrong-active-plan');
  const keys = new Set(), ids = new Set(), chapters = new Set(), remaining = [], pending = [];
  const index = new Map(records.map(r => [JSON.stringify([r.chapter,r.page]), r]));
  if (index.size !== records.length) return stop('duplicate-record');
  for (const chapter of plan.chapters) {
    if (!text(chapter.uuid) || chapters.has(chapter.uuid) || !text(chapter.number) || !text(chapter.revision) ||
        !positive(chapter.count) || chapter.hashes?.length !== chapter.count) return stop('invalid-chapter');
    chapters.add(chapter.uuid);
    for (let i = 0; i < chapter.count; i++) {
      const key = JSON.stringify([chapter.uuid,i+1]);
      const row = index.get(key), hash = chapter.hashes[i];
      if (!row || row.digest !== digest || !sha(hash) || row.localHash !== hash) return stop('page-mismatch');
      keys.add(key);
      if (row.inflight !== false) return stop('reconciliation-required');
      if (row.id == null) {
        if (row.remoteHash != null) return stop('missing-id');
        remaining.push(key);
        continue;
      }
      if (!text(row.id) || ids.has(row.id)) return stop('invalid-image-id');
      ids.add(row.id);
      if (row.remoteHash == null) pending.push(key);
      else if (row.remoteHash !== hash) return stop('readback-mismatch');
    }
  }
  if (keys.size !== index.size) return stop('unexpected-page');
  if (pending.length) return { state:'verify-only', pending:pending.length, unsent:remaining.length };
  if (remaining.length) return { state:'remaining', pages:remaining };
  return { state:'verified', orderedIds:[...ids], digest };
}

export function readback(bytes, mime, status, limit) {
  if (status !== 200 || !/^image\/(jpeg|png|webp|avif)$/i.test(mime) ||
      !Buffer.isBuffer(bytes) || !bytes.length || !positive(limit) || bytes.length > limit ||
      /^\s*</.test(bytes.subarray(0,100).toString())) throw new Error('Readback blocked');
  return createHash('sha256').update(bytes).digest('hex');
}