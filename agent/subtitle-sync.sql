begin;
create table if not exists public.moviehub_subsync (
 id uuid primary key default gen_random_uuid(),
 owner_id uuid not null default auth.uid(),
 device_id uuid not null default 'a1000000-0000-4000-8000-000000000001',
 history_id text not null check(history_id ~ '^[a-f0-9]{64}$'),
 mode text not null check(mode in ('auto','repair')),
 status text not null default 'pending' check(status in ('pending','processing','aligned','shift','corrected','inconclusive','review')),
 detail text check(detail is null or length(detail)<=300),
 created_at timestamptz not null default now(),
 started_at timestamptz,
 checked_at timestamptz
);
create unique index if not exists moviehub_subsync_pending on public.moviehub_subsync(owner_id,device_id,history_id) where status in ('pending','processing');
create index if not exists moviehub_subsync_history on public.moviehub_subsync(owner_id,history_id,created_at desc);
alter table public.moviehub_subsync enable row level security;
revoke all on public.moviehub_subsync from anon,authenticated;
grant select,insert,update on public.moviehub_subsync to authenticated;
-- Reuse the owner/agent authorization already used by MovieHub, fail closed.
do $$
declare oread text; oinsert text; aread text; aqual text; acheck text;
begin
 select qual into oread from pg_policies where schemaname='public' and tablename='moviehub_queue' and policyname='queue_owner_read' and cmd='SELECT';
 select with_check into oinsert from pg_policies where schemaname='public' and tablename='moviehub_queue' and policyname='queue_owner_insert' and cmd='INSERT';
 select qual into aread from pg_policies where schemaname='public' and tablename='moviehub_queue' and policyname='queue_agent_read' and cmd='SELECT';
 select qual,with_check into aqual,acheck from pg_policies where schemaname='public' and tablename='moviehub_queue' and policyname='queue_agent_update' and cmd='UPDATE';
 if oread is null or oinsert is null or aread is null or aqual is null or acheck is null then raise exception 'Existing MovieHub authorization policies not found'; end if;
 drop policy if exists timing_owner_read on public.moviehub_subsync;
 drop policy if exists timing_owner_insert on public.moviehub_subsync;
 drop policy if exists timing_agent_read on public.moviehub_subsync;
 drop policy if exists timing_agent_insert on public.moviehub_subsync;
 drop policy if exists timing_agent_update on public.moviehub_subsync;
 execute format('create policy timing_owner_read on public.moviehub_subsync for select to authenticated using (%s)',oread);
 execute format('create policy timing_owner_insert on public.moviehub_subsync for insert to authenticated with check ((%s) and mode=''repair'' and status=''pending'' and started_at is null and checked_at is null and detail is null)',oinsert);
 execute format('create policy timing_agent_read on public.moviehub_subsync for select to authenticated using (%s)',aread);
 execute format('create policy timing_agent_insert on public.moviehub_subsync for insert to authenticated with check ((%s) and mode=''auto'' and status=''pending'')',acheck);
 execute format('create policy timing_agent_update on public.moviehub_subsync for update to authenticated using (%s) with check (%s)',aqual,acheck);
end $$;
commit;
