begin;
alter table public.moviehub_devices add column if not exists translator_status text
 check (translator_status in ('online','offline','auth_error','unconfigured'));
alter table public.moviehub_devices add column if not exists translator_checked_at timestamptz;
grant select(translator_status,translator_checked_at), update(translator_status,translator_checked_at) on public.moviehub_devices to authenticated;
-- The existing device RLS policies remain unchanged.
commit;
