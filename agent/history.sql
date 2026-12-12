begin;
alter table public.moviehub_devices add column if not exists live_task_ids text[];
alter table public.moviehub_devices add column if not exists tasks_snapshot_at timestamptz;
grant select(live_task_ids,tasks_snapshot_at), update(live_task_ids,tasks_snapshot_at) on public.moviehub_devices to authenticated;
create table if not exists public.moviehub_history (
 owner_id uuid not null, device_id uuid not null,
 history_id text not null check(history_id ~ '^[a-f0-9]{64}$'),
 task_id text not null check(task_id ~ '^[0-9]{1,20}$'),
 title text not null check(length(title) between 1 and 500),
 quality text check(quality is null or length(quality)<=20),
 size_bytes bigint not null check(size_bytes>=0),
 size_kind text not null check(size_kind in ('task','video')),
 added_at timestamptz, completed_at timestamptz, processed_at timestamptz,
 recorded_at timestamptz not null, updated_at timestamptz not null,
 sort_at timestamptz generated always as (coalesce(completed_at,processed_at,recorded_at)) stored,
 source text not null check(source in ('live','receipt')),
 subtitle_status text not null check(length(subtitle_status) between 1 and 80),
 subtitle_done bigint not null check(subtitle_done>=0),
 subtitle_total bigint not null check(subtitle_total>=subtitle_done),
 primary key(device_id,history_id)
);
create index if not exists moviehub_history_date on public.moviehub_history(owner_id,sort_at desc);
alter table public.moviehub_history enable row level security;
revoke all on public.moviehub_history from anon, authenticated;
grant select,insert,update on public.moviehub_history to authenticated;
-- Reuse the existing, private owner/agent authorization rules.
do $$
declare owner_rule text; agent_read_rule text; agent_update_rule text; agent_write_rule text;
begin
 select qual into owner_rule from pg_policies where schemaname='public' and tablename='moviehub_queue' and policyname='queue_owner_read' and cmd='SELECT';
 select qual into agent_read_rule from pg_policies where schemaname='public' and tablename='moviehub_queue' and policyname='queue_agent_read' and cmd='SELECT';
 select qual,with_check into agent_update_rule,agent_write_rule from pg_policies where schemaname='public' and tablename='moviehub_queue' and policyname='queue_agent_update' and cmd='UPDATE';
 if owner_rule is null or agent_read_rule is null or agent_update_rule is null or agent_write_rule is null
 then raise exception 'Expected MovieHub queue authorization rules not found; no changes applied'; end if;
 drop policy if exists history_owner_read on public.moviehub_history;
 drop policy if exists history_agent_read on public.moviehub_history;
 drop policy if exists history_agent_insert on public.moviehub_history;
 drop policy if exists history_agent_update on public.moviehub_history;
 execute format('create policy history_owner_read on public.moviehub_history for select to authenticated using (%s)',owner_rule);
 execute format('create policy history_agent_read on public.moviehub_history for select to authenticated using (%s)',agent_read_rule);
 execute format('create policy history_agent_insert on public.moviehub_history for insert to authenticated with check (%s)',agent_write_rule);
 execute format('create policy history_agent_update on public.moviehub_history for update to authenticated using (%s) with check (%s)',agent_update_rule,agent_write_rule);
end $$;
commit;
