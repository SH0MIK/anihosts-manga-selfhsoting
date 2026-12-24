import { createReadStream } from 'node:fs';
import { readFile, realpath, stat } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { resolve, relative, isAbsolute } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createInterface } from 'node:readline';
import { classify, identities } from './catalog.js';

const root = fileURLToPath(new URL('../Anihosts-Data/', import.meta.url));
async function inside(base, path) {
  const file = await realpath(resolve(base, path));
  const rel = relative(base, file);
  if (isAbsolute(rel) || rel.startsWith('..')) throw new Error('Archive path outside root');
  return file;
}
export async function archive(folder = root) {
  const base = await realpath(folder);
  const {files, stats} = JSON.parse(await readFile(await inside(base,'manifest.json'),'utf8'));
  let count = 0;
  const hashes = new Set();
  for (const [i,f] of files.entries()) {
    if (f.i !== i || f.startLine !== count+1 || !Number.isSafeInteger(f.rows) || f.rows < 0 ||
        !/^[a-f0-9]{64}$/.test(f.sha256) || !f.path.startsWith('sources/') ||
        (f.duplicateOf != null && (f.duplicateOf >= i || files[f.duplicateOf]?.sha256 !== f.sha256)))
      throw new Error(`Invalid manifest entry ${i}`);
    f.repeat = hashes.has(f.sha256);
    hashes.add(f.sha256);
    count += f.rows;
  }
  const combined = await inside(base,'combined.jsonl');
  if (count !== stats.total || (await stat(combined)).size !== stats.bytes) throw new Error('Manifest size mismatch');
  return {files,stats,base,combined,catalog:await inside(base,'catalog.jsonl')};
}

async function* lines(file) {
  const input = createReadStream(file);
  try {
    for await (const line of createInterface({input,crlfDelay:Infinity})) {
      yield [JSON.parse(line),Buffer.byteLength(line)+1];
    }
  } finally { input.destroy(); }
}

export async function scan(data, {full=false, publicRows, visit} = {}) {
  const {files,stats,base,combined,catalog} = data;
  const live = publicRows && identities(publicRows);
  const counts = {}, seen = new Set(), refs = new Map();
  let repeatedRows = 0;
  if (full) for (const f of files) {
    const hash = createHash('sha256');
    let size = 0;
    for await (const bytes of createReadStream(await inside(base,f.path))) {
      hash.update(bytes);
      size += bytes.length;
    }
    if (size !== f.size || hash.digest('hex') !== f.sha256) throw new Error(`Source mismatch: file ${f.i}`);
  }
  for await (const [group] of lines(catalog)) {
    if (!group.key || seen.has(group.key) || !group.refs?.length) throw new Error('Invalid index group');
    seen.add(group.key);
    let eligible = false;
    for (const [file,row,pos,len] of group.refs) {
      const f = files[file];
      if (!f || ![row,pos,len].every(Number.isSafeInteger) || row < 1 || row > f.rows || pos < 0 || len < 1 || pos+len > stats.bytes)
        throw new Error('Reference outside archive');
      if (f.repeat) repeatedRows++;
      else if (!/^mangadot-(images|chapters|mappings)\.csv$/i.test(f.name)) eligible = true;
      if (full) {
        if (refs.has(pos)) throw new Error('Repeated byte offset');
        refs.set(pos,[file,row,len,group.key]);
      }
    }
    const stage = eligible ? classify(group,live) : 'childOrDuplicate';
    counts[stage] = (counts[stage] ?? 0)+1;
    visit?.(group,stage);
  }
  if (seen.size !== stats.groups) throw new Error('Index group count mismatch');
  if (full) {
    let offset=0, n=0;
    for await (const [r,len] of lines(combined)) {
      const a = refs.get(offset), f = files[r.file];
      if (!a || a[0] !== r.file || a[1] !== r.row || a[2] !== len || a[3] !== r.key ||
          f.source !== r.source || f.startLine+r.row-1 !== ++n || !r.data || typeof r.data !== 'object')
        throw new Error(`Index mismatch at byte ${offset}`);
      refs.delete(offset);
      offset += len;
    }
    if (offset !== stats.bytes || n !== stats.total || refs.size) throw new Error('Unmatched archive records');
  }
  return {check: full ? 'source-hashes-and-references' : 'index-only', files:files.length,
    groups:seen.size, rows:stats.total, repeatedRows, publicTotal:publicRows?.length, counts};
}