-- =====================================================================
-- Cineverse Bot: server-side moderation + welcome bot (Supabase / Postgres)
--
-- Run this once in Supabase Dashboard -> SQL Editor.
--
-- BEFORE RUNNING: this file assumes these names. If yours differ,
-- find & replace them in this file:
--   public.community_messages   (columns: id, user_id, content, created_at)
--   public.profiles             (columns: id, username, avatar_url)
-- If your messages table has other NOT NULL columns (e.g. room_id),
-- edit mod_bot_say() below to fill them.
-- =====================================================================

-- ---------- 1. Tables ------------------------------------------------

create table if not exists public.mod_roles (
  user_id    uuid primary key references auth.users(id) on delete cascade,
  role       text not null default 'moderator' check (role in ('moderator','admin')),
  created_at timestamptz not null default now()
);

create table if not exists public.mod_user_state (
  user_id        uuid primary key references auth.users(id) on delete cascade,
  welcomed       boolean not null default false,
  muted_until    timestamptz,
  banned         boolean not null default false,
  last_notice_at timestamptz,
  updated_at     timestamptz not null default now()
);

create table if not exists public.mod_banned_words (word text primary key);
create table if not exists public.mod_allowed_domains (domain text primary key);

create table if not exists public.mod_violations (
  id         bigint generated always as identity primary key,
  user_id    uuid not null,
  kind       text not null,            -- profanity | spam_flood | spam_repeat | spam_link
  excerpt    text,
  action     text not null,            -- warned | muted
  created_at timestamptz not null default now()
);
create index if not exists mod_violations_user_idx on public.mod_violations(user_id, created_at desc);

create table if not exists public.mod_actions (
  id         bigint generated always as identity primary key,
  actor_id   uuid,                     -- null = automatic (bot)
  target_id  uuid not null,
  action     text not null,            -- warn | mute | unmute | ban | unban | delete_message | resolve_report
  reason     text,
  minutes    int,
  created_at timestamptz not null default now()
);
create index if not exists mod_actions_created_idx on public.mod_actions(created_at desc);

create table if not exists public.mod_reports (
  id               bigint generated always as identity primary key,
  message_id       text,
  reported_user_id uuid not null,
  reporter_id      uuid,               -- null = raised automatically by the bot
  reason           text not null,
  source           text not null default 'user' check (source in ('user','auto')),
  status           text not null default 'open' check (status in ('open','resolved')),
  resolution       text,
  resolved_by      uuid,
  created_at       timestamptz not null default now(),
  resolved_at      timestamptz
);
create unique index if not exists mod_reports_once_idx
  on public.mod_reports(message_id, reporter_id) where source = 'user';
create index if not exists mod_reports_status_idx on public.mod_reports(status, created_at desc);

-- ---------- 2. Seed data (edit freely; these are plain tables) -------

insert into public.mod_banned_words(word) values
  ('fuck'),('fucking'),('fucker'),('fuckers'),('motherfucker'),('shit'),('shitty'),
  ('bitch'),('bitches'),('bastard'),('asshole'),('assholes'),('dickhead'),('cunt'),
  ('slut'),('whore'),('nigger'),('nigga'),('faggot'),('retard'),('retarded')
on conflict do nothing;

-- Domains users may link to. Subdomains are allowed automatically.
-- ADD YOUR OWN SITE DOMAIN and the host your GIF/image attachments use.
insert into public.mod_allowed_domains(domain) values
  ('youtube.com'),('youtu.be'),('imdb.com'),('themoviedb.org'),('tmdb.org'),
  ('tenor.com'),('giphy.com'),('imgur.com'),('wikipedia.org'),('myanimelist.net'),
  ('anilist.co'),('letterboxd.com'),('rottentomatoes.com'),('supabase.co'),
  ('pages.dev')
on conflict do nothing;

-- ---------- 3. Helpers ----------------------------------------------

create or replace function public.mod_bot_id() returns uuid
language sql immutable as $$ select '00000000-0000-4000-8000-0000000c1be0'::uuid $$;

create or replace function public.mod_is_moderator(uid uuid) returns boolean
language sql stable security definer set search_path = public as $$
  select exists (select 1 from public.mod_roles where user_id = uid)
$$;

create or replace function public.mod_collapse(t text) returns text
language sql immutable as $$ select regexp_replace(lower(coalesce(t,'')), '(.)\1+', '\1', 'g') $$;

-- Two normalised forms of a message used for profanity matching:
--  [1] leetspeak decoded, repeats collapsed, non-letters -> spaces
--  [2] same, but separators like f.u.c.k / f*ck / f-u-c-k are joined first
create or replace function public.mod_forms(t text) returns text[]
language sql immutable as $$
  with b as (
    select regexp_replace(translate(lower(coalesce(t,'')), '@$01347!5', 'asoieatis'), '(.)\1+', '\1', 'g') s
  )
  select array[
    ' ' || regexp_replace(s, '[^a-z]+', ' ', 'g') || ' ',
    -- also joins runs of single letters: "f u c k" -> "fuck"
    ' ' || regexp_replace(
             regexp_replace(regexp_replace(s, '[._*\-]+', '', 'g'), '[^a-z]+', ' ', 'g'),
             '\m([a-z]) (?=[a-z]\M)', '\1', 'g') || ' '
  ] from b
$$;

create or replace function public.mod_has_profanity(t text) returns boolean
language sql stable security definer set search_path = public as $$
  select exists (
    select 1 from public.mod_banned_words w, (select public.mod_forms(t) f) x
    where position(' ' || public.mod_collapse(w.word) || ' ' in x.f[1]) > 0
       or position(' ' || public.mod_collapse(w.word) || ' ' in x.f[2]) > 0
  )
$$;

-- True if the text contains a link/domain that is not on the allow-list.
create or replace function public.mod_has_bad_link(t text) returns boolean
language plpgsql stable security definer set search_path = public as $$
declare h text;
begin
  for h in
    select lower(r.m[1]) from regexp_matches(t, '(?:https?://|www\.)([a-z0-9.-]+)', 'gi') as r(m)
    union all
    select lower(r.m[1]) from regexp_matches(
      t, '\m((?:[a-z0-9-]+\.)+(?:com|net|org|io|gg|ly|xyz|top|tk|ru|cc|me|co|info|biz|link|click|club|site|online|shop|live|app|to|ml|ga|cf|gq|icu|vip|fun))\M', 'gi') as r(m)
  loop
    h := rtrim(regexp_replace(h, '^www\.', ''), '.');
    if not exists (select 1 from public.mod_allowed_domains a
                   where h = a.domain or h like '%.' || a.domain) then
      return true;
    end if;
  end loop;
  return false;
end $$;

create or replace function public.mod_norm(t text) returns text
language sql immutable as $$
  select regexp_replace(lower(coalesce(t,'')), '[^a-z0-9]+', '', 'g')
$$;

create or replace function public.mod_display_name(uid uuid) returns text
language sql stable security definer set search_path = public as $$
  select coalesce(
    (select nullif(p.username,'') from public.profiles p where p.id = uid),
    (select nullif(u.raw_user_meta_data->>'username','') from auth.users u where u.id = uid),
    (select nullif(u.raw_user_meta_data->>'full_name','') from auth.users u where u.id = uid),
    (select nullif(u.raw_user_meta_data->>'name','') from auth.users u where u.id = uid),
    'there')
$$;

-- The bot speaks by inserting a real row in the real chat table.
create or replace function public.mod_bot_say(p_text text) returns void
language plpgsql security definer set search_path = public as $$
begin
  insert into public.community_messages(user_id, content) values (public.mod_bot_id(), p_text);
end $$;

-- Rate-limited public notice for muted/banned users who keep typing.
create or replace function public.mod_notice(uid uuid, p_kind text, p_minutes int default null) returns void
language plpgsql security definer set search_path = public as $$
declare ok boolean;
begin
  update public.mod_user_state
     set last_notice_at = now()
   where user_id = uid and (last_notice_at is null or last_notice_at < now() - interval '30 seconds')
  returning true into ok;
  if ok then
    if p_kind = 'ban' then
      perform public.mod_bot_say('@' || public.mod_display_name(uid) || ' your account is banned from chat.');
    else
      perform public.mod_bot_say('@' || public.mod_display_name(uid) || ' you are muted for about '
        || greatest(1, p_minutes) || ' more minute(s). Your message was not sent.');
    end if;
  end if;
end $$;

-- ---------- 4. Bot account (real auth user + profile) ----------------

insert into auth.users (instance_id, id, aud, role, email, encrypted_password, email_confirmed_at,
                        raw_app_meta_data, raw_user_meta_data, created_at, updated_at)
values ('00000000-0000-0000-0000-000000000000', public.mod_bot_id(), 'authenticated', 'authenticated',
        'cineverse-bot@cineverse.invalid', '', now(),
        '{"provider":"system","providers":[]}', '{"username":"Cineverse Bot"}', now(), now())
on conflict (id) do nothing;      -- empty password hash: nobody can log in as the bot

insert into public.profiles (id, username, avatar_url)
values (public.mod_bot_id(), 'Cineverse Bot', '/cineverse-bot.svg')
on conflict (id) do update set username = excluded.username, avatar_url = excluded.avatar_url;

-- ---------- 5. Enforcement: runs inside the database -----------------
-- Returning NULL from a BEFORE INSERT trigger silently drops the row while
-- keeping our log writes, so violations are recorded even though the message
-- is blocked. Clients cannot bypass this: every insert path hits the trigger.

create or replace function public.mod_before_message() returns trigger
language plpgsql security definer set search_path = public as $$
declare
  st      public.mod_user_state%rowtype;
  v_kind  text;
  v_norm  text;
  v_n     int;
  v_mins  int;
  v_act   text;
  v_name  text;
  v_reason text;
begin
  if new.user_id = public.mod_bot_id()
     or public.mod_is_moderator(new.user_id)
     or new.content is null then
    return new;
  end if;

  insert into public.mod_user_state(user_id) values (new.user_id) on conflict do nothing;
  select * into st from public.mod_user_state where user_id = new.user_id for update; -- serialises per user

  if st.banned then
    perform public.mod_notice(new.user_id, 'ban');
    return null;
  end if;
  if st.muted_until is not null and st.muted_until > now() then
    perform public.mod_notice(new.user_id, 'mute',
      ceil(extract(epoch from (st.muted_until - now())) / 60)::int);
    return null;
  end if;

  -- detection
  if public.mod_has_profanity(new.content) then
    v_kind := 'profanity';
  elsif (select count(*) from public.community_messages
          where user_id = new.user_id and created_at > now() - interval '10 seconds') >= 5 then
    v_kind := 'spam_flood';                                   -- 6th message in 10s
  else
    v_norm := public.mod_norm(new.content);
    if length(v_norm) > 0 and (
         select count(*) from (
           select content from public.community_messages
            where user_id = new.user_id and created_at > now() - interval '60 seconds'
            order by created_at desc limit 5) r
          where public.mod_norm(r.content) = v_norm) >= 2 then
      v_kind := 'spam_repeat';                                -- 3rd identical message in 60s
    elsif public.mod_has_bad_link(new.content) then
      v_kind := 'spam_link';
    end if;
  end if;

  if v_kind is null then
    return new;
  end if;

  -- escalation ladder, based on violations in the last 24h
  select count(*) + 1 into v_n from public.mod_violations
   where user_id = new.user_id and created_at > now() - interval '24 hours';

  v_mins := case when v_n >= 7 then 1440 when v_n >= 5 then 30 when v_n >= 3 then 5 else 0 end;
  v_act  := case when v_mins > 0 then 'muted' else 'warned' end;
  v_name := public.mod_display_name(new.user_id);
  v_reason := case v_kind
    when 'profanity'   then 'inappropriate language'
    when 'spam_flood'  then 'sending messages too fast'
    when 'spam_repeat' then 'repeating the same message'
    else 'a link that is not allowed' end;

  insert into public.mod_violations(user_id, kind, excerpt, action)
  values (new.user_id, v_kind, left(new.content, 200), v_act);

  if v_mins > 0 then
    update public.mod_user_state
       set muted_until = now() + make_interval(mins => v_mins), updated_at = now()
     where user_id = new.user_id;
    insert into public.mod_actions(actor_id, target_id, action, reason, minutes)
    values (null, new.user_id, 'mute', 'auto: ' || v_kind || ' (' || v_n || ' violations/24h)', v_mins);
    perform public.mod_bot_say('@' || v_name || ' was muted for ' ||
      case when v_mins >= 60 then (v_mins / 60) || ' hour(s)' else v_mins || ' minutes' end ||
      ' for repeated rule violations (' || v_reason || ').');
  else
    insert into public.mod_actions(actor_id, target_id, action, reason)
    values (null, new.user_id, 'warn', 'auto: ' || v_kind);
    perform public.mod_bot_say('@' || v_name || ' your message was removed for ' || v_reason ||
      '. Warning ' || v_n || '/2 before a temporary mute.');
  end if;

  -- admin review for persistent offenders (one open auto-report per user)
  if v_n >= 7 and not exists (select 1 from public.mod_reports
                               where reported_user_id = new.user_id and source = 'auto' and status = 'open') then
    insert into public.mod_reports(reported_user_id, reason, source)
    values (new.user_id, 'Auto: ' || v_n || ' violations in 24h (latest: ' || v_kind || ')', 'auto');
  end if;

  return null;   -- drop the offending message
end $$;

-- Welcome on the user's first real message.
create or replace function public.mod_after_message() returns trigger
language plpgsql security definer set search_path = public as $$
declare first_msg boolean;
begin
  if new.user_id = public.mod_bot_id() then return new; end if;
  insert into public.mod_user_state(user_id, welcomed) values (new.user_id, true)
  on conflict (user_id) do update set welcomed = true, updated_at = now()
    where public.mod_user_state.welcomed = false
  returning true into first_msg;
  if first_msg then
    perform public.mod_bot_say('Welcome to Cineverse, @' || public.mod_display_name(new.user_id) ||
      '! Keep chat friendly: no abusive language, spam or unapproved links.');
  end if;
  return new;
end $$;

-- Editing a message must not become a way around the filters.
create or replace function public.mod_before_edit() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if new.content is distinct from old.content
     and new.user_id <> public.mod_bot_id()
     and not public.mod_is_moderator(new.user_id)
     and (public.mod_has_profanity(new.content) or public.mod_has_bad_link(new.content)) then
    raise exception 'Edit blocked by Cineverse moderation' using errcode = 'P0001';
  end if;
  return new;
end $$;

-- Existing authors are not "new": do not welcome them retroactively.
insert into public.mod_user_state(user_id, welcomed)
select distinct user_id, true from public.community_messages
 where user_id <> public.mod_bot_id()
on conflict (user_id) do update set welcomed = true;

drop trigger if exists mod_before_message on public.community_messages;
create trigger mod_before_message before insert on public.community_messages
  for each row execute function public.mod_before_message();

drop trigger if exists mod_after_message on public.community_messages;
create trigger mod_after_message after insert on public.community_messages
  for each row execute function public.mod_after_message();

drop trigger if exists mod_before_edit on public.community_messages;
create trigger mod_before_edit before update of content on public.community_messages
  for each row execute function public.mod_before_edit();

-- ---------- 6. Moderator / user RPCs ---------------------------------

create or replace function public.mod_require() returns void
language plpgsql stable security definer set search_path = public as $$
begin
  if auth.uid() is null or not public.mod_is_moderator(auth.uid()) then
    raise exception 'Moderator access required' using errcode = '42501';
  end if;
end $$;

create or replace function public.mod_am_i_moderator() returns boolean
language sql stable security definer set search_path = public as $$
  select auth.uid() is not null and public.mod_is_moderator(auth.uid())
$$;

create or replace function public.mod_my_status() returns json
language sql stable security definer set search_path = public as $$
  select json_build_object(
    'banned', coalesce(s.banned, false),
    'muted_until', case when s.muted_until > now() then s.muted_until end)
  from (select 1) d left join public.mod_user_state s on s.user_id = auth.uid()
$$;

create or replace function public.mod_mute(p_user uuid, p_minutes int, p_reason text default null) returns void
language plpgsql security definer set search_path = public as $$
begin
  perform public.mod_require();
  if public.mod_is_moderator(p_user) or p_user = public.mod_bot_id() then
    raise exception 'Cannot moderate this user'; end if;
  if p_minutes is null or p_minutes < 1 or p_minutes > 43200 then
    raise exception 'Minutes must be between 1 and 43200'; end if;
  insert into public.mod_user_state(user_id, muted_until) values (p_user, now() + make_interval(mins => p_minutes))
  on conflict (user_id) do update set muted_until = excluded.muted_until, updated_at = now();
  insert into public.mod_actions(actor_id, target_id, action, reason, minutes)
  values (auth.uid(), p_user, 'mute', p_reason, p_minutes);
  perform public.mod_bot_say('@' || public.mod_display_name(p_user) || ' was muted by a moderator for '
    || p_minutes || ' minute(s).');
end $$;

create or replace function public.mod_unmute(p_user uuid, p_reason text default null) returns void
language plpgsql security definer set search_path = public as $$
begin
  perform public.mod_require();
  update public.mod_user_state set muted_until = null, updated_at = now() where user_id = p_user;
  insert into public.mod_actions(actor_id, target_id, action, reason) values (auth.uid(), p_user, 'unmute', p_reason);
end $$;

create or replace function public.mod_ban(p_user uuid, p_reason text default null) returns void
language plpgsql security definer set search_path = public as $$
begin
  perform public.mod_require();
  if public.mod_is_moderator(p_user) or p_user = public.mod_bot_id() then
    raise exception 'Cannot moderate this user'; end if;
  insert into public.mod_user_state(user_id, banned) values (p_user, true)
  on conflict (user_id) do update set banned = true, updated_at = now();
  insert into public.mod_actions(actor_id, target_id, action, reason) values (auth.uid(), p_user, 'ban', p_reason);
  perform public.mod_bot_say('@' || public.mod_display_name(p_user) || ' was banned from chat by a moderator.');
end $$;

create or replace function public.mod_unban(p_user uuid, p_reason text default null) returns void
language plpgsql security definer set search_path = public as $$
begin
  perform public.mod_require();
  update public.mod_user_state set banned = false, updated_at = now() where user_id = p_user;
  insert into public.mod_actions(actor_id, target_id, action, reason) values (auth.uid(), p_user, 'unban', p_reason);
end $$;

create or replace function public.mod_warn(p_user uuid, p_reason text default null) returns void
language plpgsql security definer set search_path = public as $$
begin
  perform public.mod_require();
  insert into public.mod_actions(actor_id, target_id, action, reason) values (auth.uid(), p_user, 'warn', p_reason);
  perform public.mod_bot_say('@' || public.mod_display_name(p_user) || ' you have received a warning from a moderator'
    || coalesce(': ' || nullif(p_reason, ''), '.'));
end $$;

create or replace function public.mod_delete_message(p_message_id text) returns void
language plpgsql security definer set search_path = public as $$
declare v_uid uuid;
begin
  perform public.mod_require();
  delete from public.community_messages where id::text = p_message_id returning user_id into v_uid;
  if v_uid is not null then
    insert into public.mod_actions(actor_id, target_id, action, reason)
    values (auth.uid(), v_uid, 'delete_message', 'message ' || p_message_id);
  end if;
end $$;

create or replace function public.mod_resolve_report(p_report bigint, p_resolution text default null) returns void
language plpgsql security definer set search_path = public as $$
declare v_uid uuid;
begin
  perform public.mod_require();
  update public.mod_reports
     set status = 'resolved', resolution = p_resolution, resolved_by = auth.uid(), resolved_at = now()
   where id = p_report and status = 'open' returning reported_user_id into v_uid;
  if v_uid is not null then
    insert into public.mod_actions(actor_id, target_id, action, reason)
    values (auth.uid(), v_uid, 'resolve_report', p_resolution);
  end if;
end $$;

-- Any signed-in user can report a message (max 10 reports / hour).
create or replace function public.report_message(p_message_id text, p_reason text) returns void
language plpgsql security definer set search_path = public as $$
declare v_uid uuid;
begin
  if auth.uid() is null then raise exception 'Sign in required' using errcode = '42501'; end if;
  if coalesce(length(trim(p_reason)), 0) = 0 then raise exception 'Reason required'; end if;
  select user_id into v_uid from public.community_messages where id::text = p_message_id;
  if v_uid is null then raise exception 'Message not found'; end if;
  if v_uid = auth.uid() or v_uid = public.mod_bot_id() then raise exception 'You cannot report this message'; end if;
  if (select count(*) from public.mod_reports where reporter_id = auth.uid()
        and created_at > now() - interval '1 hour') >= 10 then
    raise exception 'Too many reports, try again later'; end if;
  insert into public.mod_reports(message_id, reported_user_id, reporter_id, reason)
  values (p_message_id, v_uid, auth.uid(), left(p_reason, 500))
  on conflict do nothing;
end $$;

-- ---------- 7. Security: RLS + function grants ------------------------

alter table public.mod_roles          enable row level security;
alter table public.mod_user_state     enable row level security;
alter table public.mod_banned_words   enable row level security;
alter table public.mod_allowed_domains enable row level security;
alter table public.mod_violations     enable row level security;
alter table public.mod_actions        enable row level security;
alter table public.mod_reports        enable row level security;

-- Moderators may read everything; nobody writes tables directly (RPCs/triggers only).
do $$ declare t text; begin
  foreach t in array array['mod_roles','mod_user_state','mod_banned_words','mod_allowed_domains',
                           'mod_violations','mod_actions','mod_reports'] loop
    execute format('drop policy if exists "mod read" on public.%I', t);
    execute format('create policy "mod read" on public.%I for select to authenticated
                    using (public.mod_is_moderator(auth.uid()))', t);
  end loop;
end $$;

-- Internal helpers must not be callable from the browser.
revoke execute on function
  public.mod_bot_say(text), public.mod_notice(uuid,text,int), public.mod_display_name(uuid),
  public.mod_before_message(), public.mod_after_message(), public.mod_before_edit(),
  public.mod_has_profanity(text), public.mod_has_bad_link(text), public.mod_require()
from public, anon, authenticated;

-- Public RPCs: signed-in users only (each admin RPC re-checks moderator role).
revoke execute on function
  public.mod_mute(uuid,int,text), public.mod_unmute(uuid,text), public.mod_ban(uuid,text),
  public.mod_unban(uuid,text), public.mod_warn(uuid,text), public.mod_delete_message(text),
  public.mod_resolve_report(bigint,text), public.report_message(text,text),
  public.mod_am_i_moderator(), public.mod_my_status()
from public, anon;
grant execute on function
  public.mod_mute(uuid,int,text), public.mod_unmute(uuid,text), public.mod_ban(uuid,text),
  public.mod_unban(uuid,text), public.mod_warn(uuid,text), public.mod_delete_message(text),
  public.mod_resolve_report(bigint,text), public.report_message(text,text),
  public.mod_am_i_moderator(), public.mod_my_status()
to authenticated;

-- ---------- 8. Make yourself a moderator (run separately, once) -------
-- insert into public.mod_roles(user_id, role)
-- select id, 'admin' from auth.users where email = 'YOUR_EMAIL_HERE';
