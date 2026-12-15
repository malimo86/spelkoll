-- Spelkoll: Supabase startar GitHub-jobben i stället för GitHubs eget schema (som stryps på gratiskonton).
-- Kräver en GitHub-nyckel i Vault med namnet github_token (fine-grained, bara malimo86/spelkoll, Actions: read and write):
--   select vault.create_secret('github_pat_...', 'github_token');

create extension if not exists pg_cron;
create extension if not exists pg_net;

-- Startar ett GitHub-arbetsflöde (tips.yml eller closing.yml).
create or replace function public.gh_dispatch(workflow text) returns void
language plpgsql security definer set search_path = public, extensions as $$
declare tok text;
begin
  select decrypted_secret into tok from vault.decrypted_secrets where name = 'github_token' limit 1;
  if tok is null then raise warning 'github_token saknas i Vault'; return; end if;
  perform net.http_post(
    url := 'https://api.github.com/repos/malimo86/spelkoll/actions/workflows/' || workflow || '/dispatches',
    body := '{"ref":"main"}'::jsonb,
    headers := jsonb_build_object('Authorization', 'Bearer ' || tok, 'Accept', 'application/vnd.github+json',
                                  'User-Agent', 'spelkoll-cron', 'Content-Type', 'application/json'));
end $$;
revoke all on function public.gh_dispatch(text) from public, anon, authenticated;

-- Kl 10 och 17 svensk tid, även efter omställning till sommartid.
create or replace function public.cron_tips() returns void language plpgsql security definer set search_path = public as $$
begin
  if extract(hour from now() at time zone 'Europe/Stockholm') in (10, 17) then
    perform public.gh_dispatch('tips.yml');
  end if;
end $$;

-- Stängningsodds: starta bara när ett öppet spel utan stängningsodds börjar inom 40 minuter.
create or replace function public.cron_closing() returns void language plpgsql security definer set search_path = public as $$
begin
  if exists (
    select 1 from public.docs b
    where b.collection = 'bets' and b.data->>'status' = 'open' and coalesce(b.data->>'closingOdds', '') = ''
      and b.data->>'eventId' is not null
      and (case when b.data->>'kickoff' ~ '^\d{4}-\d{2}-\d{2}T' then (b.data->>'kickoff')::timestamptz end)
          between now() and now() + interval '40 minutes'
      and not exists (select 1 from public.docs c where c.collection = 'config' and c.id = 'closing'
                      and c.data->'events' ? (b.data->>'eventId'))
  ) then
    perform public.gh_dispatch('closing.yml');
  end if;
end $$;
revoke all on function public.cron_tips() from public, anon, authenticated;
revoke all on function public.cron_closing() from public, anon, authenticated;

select cron.unschedule(jobname) from cron.job where jobname in ('spelkoll-tips', 'spelkoll-closing');
select cron.schedule('spelkoll-tips', '0 * * * *', 'select public.cron_tips()');
select cron.schedule('spelkoll-closing', '*/10 * * * *', 'select public.cron_closing()');
