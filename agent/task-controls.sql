begin;
alter table public.moviehub_tasks add column if not exists control_fingerprint text;
alter table public.moviehub_tasks add column if not exists control_state text;
create table if not exists public.moviehub_actions (
 id uuid primary key default gen_random_uuid(),
 owner_id uuid not null default auth.uid(),
 device_id uuid not null default 'a1000000-0000-4000-8000-000000000001',
 task_id text not null check(task_id ~ '^[0-9]{1,20}$'),
 expected_fingerprint text not null check(expected_fingerprint ~ '^[a-f0-9]{64}$'),
 action text not null check(action in ('pause','resume','remove','retry')),
 status text not null default 'pending' check(status in ('pending','processing','done','review')),
 result text check(result is null or length(result)<=300),
 created_at timestamptz not null default now()
);
alter table public.moviehub_actions enable row level security;
revoke all on public.moviehub_actions from anon, authenticated;
grant select on public.moviehub_actions to authenticated;
grant insert(task_id,expected_fingerprint,action) on public.moviehub_actions to authenticated;
grant update(status,result) on public.moviehub_actions to authenticated;
create unique index if not exists moviehub_actions_one_pending
on public.moviehub_actions(owner_id,device_id,task_id)
where status in ('pending','processing');
-- Reuse the exact existing owner/agent authorization policies from the
-- installed MovieHub queue, rather than exposing private account IDs.
do $$
declare p record; policy_count integer;
begin
 select count(*) into policy_count from pg_policies
 where schemaname='public' and tablename='moviehub_queue'
 and (policyname,cmd) in (('queue_owner_read','SELECT'),('queue_owner_insert','INSERT'),('queue_agent_read','SELECT'),('queue_agent_update','UPDATE'));
 if policy_count<>4 then raise exception 'Expected MovieHub queue authorization policies not found; no changes applied'; end if;
 for p in select policyname,cmd,qual,with_check from pg_policies
 where schemaname='public' and tablename='moviehub_queue'
 and policyname in ('queue_owner_read','queue_owner_insert','queue_agent_read','queue_agent_update')
 loop
   execute format('drop policy if exists %I on public.moviehub_actions',replace(p.policyname,'queue_','actions_'));
   execute format('create policy %I on public.moviehub_actions for %s to authenticated%s%s',
     replace(p.policyname,'queue_','actions_'),p.cmd,
     case when p.qual is null then '' else ' using ('||p.qual||')' end,
     case when p.with_check is null then '' else ' with check ('||p.with_check||')' end);
 end loop;
end $$;
commit;
