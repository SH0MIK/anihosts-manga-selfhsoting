import React, { useCallback, useEffect, useState } from 'react';
import type { SupabaseClient } from '@supabase/supabase-js';

/**
 * Standalone moderator dashboard. Pass your existing Supabase client:
 *   <ModerationPanel supabase={supabase} />
 * It renders nothing for non-moderators. All real authorization is enforced
 * by the database (mod_* RPCs + RLS); this UI is only a convenience.
 */
type Row = Record<string, any>;
type Tab = 'reports' | 'users' | 'logs';

export default function ModerationPanel({ supabase }: { supabase: SupabaseClient }) {
  const [isMod, setIsMod] = useState<boolean | null>(null);
  const [tab, setTab] = useState<Tab>('reports');
  const [rows, setRows] = useState<Row[]>([]);
  const [names, setNames] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    supabase.rpc('mod_am_i_moderator').then(({ data }) => setIsMod(!!data));
  }, [supabase]);

  const load = useCallback(async () => {
    setErr(null);
    let data: Row[] = [];
    if (tab === 'reports') {
      const r = await supabase.from('mod_reports').select('*').eq('status', 'open')
        .order('created_at', { ascending: false }).limit(100);
      if (r.error) return setErr(r.error.message);
      data = r.data ?? [];
    } else if (tab === 'users') {
      const r = await supabase.from('mod_user_state').select('*')
        .or(`banned.eq.true,muted_until.gt.${new Date().toISOString()}`).limit(200);
      if (r.error) return setErr(r.error.message);
      data = r.data ?? [];
    } else {
      const [v, a] = await Promise.all([
        supabase.from('mod_violations').select('*').order('created_at', { ascending: false }).limit(50),
        supabase.from('mod_actions').select('*').order('created_at', { ascending: false }).limit(50),
      ]);
      if (v.error || a.error) return setErr((v.error || a.error)!.message);
      data = ([
        ...(v.data ?? []).map((x: Row) => ({ ...x, _type: 'violation' })),
        ...(a.data ?? []).map((x: Row) => ({ ...x, _type: 'action', user_id: x.target_id })),
      ] as Row[]).sort((x, y) => +new Date(y.created_at) - +new Date(x.created_at));
    }
    const ids = Array.from(new Set(data.flatMap((d) => [d.user_id, d.reported_user_id, d.reporter_id, d.actor_id, d.target_id]).filter(Boolean)));
    if (ids.length) {
      const p = await supabase.from('profiles').select('id, username').in('id', ids);
      setNames(Object.fromEntries((p.data ?? []).map((x: Row) => [x.id, x.username])));
    }
    setRows(data);
  }, [supabase, tab]);

  useEffect(() => { if (isMod) load(); }, [isMod, load]);

  const run = async (fn: string, args: Row) => {
    setBusy(true); setErr(null);
    const { error } = await supabase.rpc(fn, args);
    setBusy(false);
    if (error) setErr(error.message); else load();
  };
  const who = (id?: string) => (id ? names[id] || id.slice(0, 8) : 'Cineverse Bot');

  if (isMod === null || !isMod) return null;

  const btn = 'px-2 py-1 rounded bg-white/10 hover:bg-white/20 text-xs disabled:opacity-50';
  return (
    <div className="max-w-4xl mx-auto p-4 text-sm text-gray-200">
      <div className="flex items-center gap-2 mb-4">
        <h2 className="text-lg font-semibold mr-4">Moderation</h2>
        {(['reports', 'users', 'logs'] as Tab[]).map((t) => (
          <button key={t} onClick={() => setTab(t)}
            className={`px-3 py-1 rounded capitalize ${tab === t ? 'bg-red-600 text-white' : 'bg-white/10'}`}>{t}</button>
        ))}
        <button onClick={load} className={`${btn} ml-auto`}>Refresh</button>
      </div>
      {err && <div className="mb-3 p-2 rounded bg-red-900/40 text-red-200">{err}</div>}
      {rows.length === 0 && <div className="opacity-60">Nothing here.</div>}

      <div className="space-y-2">
        {tab === 'reports' && rows.map((r) => (
          <div key={r.id} className="p-3 rounded bg-white/5 space-y-2">
            <div>
              <b>{who(r.reported_user_id)}</b> reported by {r.source === 'auto' ? 'Cineverse Bot' : who(r.reporter_id)}
              <span className="opacity-50"> · {new Date(r.created_at).toLocaleString()}</span>
            </div>
            <div className="opacity-80">{r.reason}</div>
            <div className="flex flex-wrap gap-2">
              <button disabled={busy} className={btn} onClick={() => run('mod_warn', { p_user: r.reported_user_id, p_reason: r.reason })}>Warn</button>
              <button disabled={busy} className={btn} onClick={() => run('mod_mute', { p_user: r.reported_user_id, p_minutes: 60, p_reason: r.reason })}>Mute 1h</button>
              <button disabled={busy} className={btn} onClick={() => run('mod_mute', { p_user: r.reported_user_id, p_minutes: 1440, p_reason: r.reason })}>Mute 24h</button>
              <button disabled={busy} className={btn} onClick={() => run('mod_ban', { p_user: r.reported_user_id, p_reason: r.reason })}>Ban</button>
              {r.message_id && <button disabled={busy} className={btn} onClick={() => run('mod_delete_message', { p_message_id: r.message_id })}>Delete message</button>}
              <button disabled={busy} className={btn} onClick={() => run('mod_resolve_report', { p_report: r.id, p_resolution: 'reviewed' })}>Resolve</button>
            </div>
          </div>
        ))}

        {tab === 'users' && rows.map((r) => (
          <div key={r.user_id} className="p-3 rounded bg-white/5 flex items-center gap-3">
            <b>{who(r.user_id)}</b>
            <span className="opacity-70">
              {r.banned ? 'banned' : `muted until ${new Date(r.muted_until).toLocaleString()}`}
            </span>
            <div className="ml-auto flex gap-2">
              {r.banned
                ? <button disabled={busy} className={btn} onClick={() => run('mod_unban', { p_user: r.user_id })}>Unban</button>
                : <button disabled={busy} className={btn} onClick={() => run('mod_unmute', { p_user: r.user_id })}>Unmute</button>}
            </div>
          </div>
        ))}

        {tab === 'logs' && rows.map((r) => (
          <div key={`${r._type}-${r.id}`} className="p-2 rounded bg-white/5 flex gap-3">
            <span className="opacity-50 w-40 shrink-0">{new Date(r.created_at).toLocaleString()}</span>
            {r._type === 'violation'
              ? <span><b>{who(r.user_id)}</b> · {r.kind} · {r.action} · <i className="opacity-70">{r.excerpt}</i></span>
              : <span><b>{who(r.actor_id)}</b> → {who(r.target_id)} · {r.action}{r.minutes ? ` ${r.minutes}m` : ''}{r.reason ? ` · ${r.reason}` : ''}</span>}
          </div>
        ))}
      </div>
    </div>
  );
}
