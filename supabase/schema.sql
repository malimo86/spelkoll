-- Spelkoll: en tabell med dokument (samma upplägg som den gamla appen: samling + id + data).
-- Klistra in allt i Supabase > SQL Editor och tryck Run. Byt e-postadresserna längst ned först.

create table if not exists public.docs (
  collection text not null,
  id         text not null,
  data       jsonb not null default '{}'::jsonb,
  version    integer not null default 1,
  updated_at timestamptz not null default now(),
  primary key (collection, id)
);

-- Vilka som får läsa och skriva (bara ni två).
create table if not exists public.members (email text primary key);

create or replace function public.is_member() returns boolean
language sql stable security definer set search_path = public as $$
  select exists (select 1 from public.members m
                 where lower(m.email) = lower(coalesce(auth.jwt() ->> 'email', '')));
$$;

alter table public.docs enable row level security;
alter table public.members enable row level security;

drop policy if exists "members read" on public.docs;
drop policy if exists "members write" on public.docs;
create policy "members read"  on public.docs for select to authenticated using (public.is_member());
create policy "members write" on public.docs for all    to authenticated using (public.is_member()) with check (public.is_member());

-- Versionsnummer och tidsstämpel räknas upp vid varje ändring.
create or replace function public.docs_touch() returns trigger language plpgsql as $$
begin
  new.version := old.version + 1;
  new.updated_at := now();
  return new;
end $$;
drop trigger if exists docs_touch on public.docs;
create trigger docs_touch before update on public.docs for each row execute function public.docs_touch();

-- Slå ihop fält i ett dokument (som update i den gamla appen). Felar om dokumentet saknas.
create or replace function public.merge_doc(c text, i text, patch jsonb) returns void
language plpgsql security invoker as $$
begin
  update public.docs set data = data || patch where collection = c and id = i;
  if not found then raise exception 'Dokumentet %/% finns inte', c, i; end if;
end $$;

-- Behörigheter för Data API (inloggade medlemmar via RLS ovan, robotarna via service_role).
grant usage on schema public to anon, authenticated, service_role;
grant select, insert, update, delete on public.docs to authenticated, service_role;
grant select on public.members to service_role;
grant execute on function public.merge_doc(text, text, jsonb) to authenticated, service_role;
grant execute on function public.is_member() to authenticated, service_role;

-- Livesynk mellan era telefoner.
do $$ begin
  alter publication supabase_realtime add table public.docs;
exception when duplicate_object then null; end $$;

-- BYT TILL ERA E-POSTADRESSER:
insert into public.members(email) values
  ('DIN-EPOST@exempel.se'),
  ('FREDRICS-EPOST@exempel.se')
on conflict do nothing;
