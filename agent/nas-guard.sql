-- Run once in Supabase SQL Editor. Existing queue/owner policies are preserved.
begin;
alter table public.moviehub_queue add column if not exists nas_approval text
 check (nas_approval is null or nas_approval ~ '^[0-9a-f]{64}$');
grant insert(nas_approval), select(nas_approval) on public.moviehub_queue to authenticated;
commit;
