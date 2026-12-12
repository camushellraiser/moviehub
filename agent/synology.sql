begin;
create table if not exists public.moviehub_sync (
 owner_id uuid not null, device_id uuid not null,
 history_id text not null check(history_id ~ '^[a-f0-9]{64}$'),
 task_id text not null check(task_id ~ '^[0-9]{1,20}$'),
 sync_status text not null check(sync_status in ('waiting','waiting_subtitles','partial','verified','nas_unavailable')),
 files_total integer not null check(files_total>0),
 files_verified integer not null check(files_verified between 0 and files_total),
 bytes_total bigint not null check(bytes_total>0),
 bytes_verified bigint not null check(bytes_verified between 0 and bytes_total),
 checked_at timestamptz not null,
 primary key(device_id,history_id)
);
create index if not exists moviehub_sync_owner on public.moviehub_sync(owner_id,checked_at desc);
alter table public.moviehub_sync enable row level security;
revoke all on public.moviehub_sync from anon, authenticated;
grant select,insert,update on public.moviehub_sync to authenticated;
-- Use the identical existing private owner/agent policies as permanent history.
do $$
declare owner_rule text; agent_read_rule text; agent_update_rule text; agent_write_rule text;
begin
 select qual into owner_rule from pg_policies where schemaname='public' and tablename='moviehub_history' and policyname='history_owner_read';
 select qual into agent_read_rule from pg_policies where schemaname='public' and tablename='moviehub_history' and policyname='history_agent_read';
 select qual,with_check into agent_update_rule,agent_write_rule from pg_policies where schemaname='public' and tablename='moviehub_history' and policyname='history_agent_update';
 if owner_rule is null or agent_read_rule is null or agent_update_rule is null or agent_write_rule is null
 then raise exception 'Existing MovieHub history authorization rules not found'; end if;
 drop policy if exists sync_owner_read on public.moviehub_sync;
 drop policy if exists sync_agent_read on public.moviehub_sync;
 drop policy if exists sync_agent_insert on public.moviehub_sync;
 drop policy if exists sync_agent_update on public.moviehub_sync;
 execute format('create policy sync_owner_read on public.moviehub_sync for select to authenticated using (%s)',owner_rule);
 execute format('create policy sync_agent_read on public.moviehub_sync for select to authenticated using (%s)',agent_read_rule);
 execute format('create policy sync_agent_insert on public.moviehub_sync for insert to authenticated with check (%s)',agent_write_rule);
 execute format('create policy sync_agent_update on public.moviehub_sync for update to authenticated using (%s) with check (%s)',agent_update_rule,agent_write_rule);
end $$;
commit;
