-- Portfolio Intel: reconciliation tables (Jira KAN-55, recon PR 1).
--
-- FOR THE OWNER: run in Supabase: SQL Editor > New query > paste this whole file > Run.
-- Safe to run twice. Not applied automatically.
--
-- What it does:
--   1. Creates public.recon_runs (one row per run and chamber: match rate, counts, status).
--   2. Creates public.recon_queue (unresolved House mismatches for the learning agent). Public filing fields only.
--   3. Turns RLS on with no policies, and revokes every right from anon and authenticated.
--      Only service_role (scripts/recon_sink.py in GitHub Actions) reads or writes these tables.
--
-- What it does NOT change: any other table, policy or grant.
--
-- The last statement is a check query. After the file runs it must return no rows.

-- 1. Runs.
create table if not exists public.recon_runs (
  run_id               text        not null,
  chamber              text        not null check (chamber in ('house', 'senate')),
  run_at               timestamptz not null,
  source_label         text,
  match_rate           double precision,
  matched              integer,
  only_official        integer,
  only_fmp             integer,
  filing_completeness  double precision,
  target               double precision,
  status               text        not null check (status in ('ok', 'failed')),
  error                text,
  primary key (run_id, chamber)
);
create index if not exists recon_runs_run_at_idx on public.recon_runs (run_at desc);

-- 2. Learning queue.
create table if not exists public.recon_queue (
  run_id     text        not null,
  key        text        not null,
  side       text        not null,
  raw_diff   jsonb       not null default '{}'::jsonb,
  cause      text,
  queued_at  timestamptz not null default now(),
  resolved   boolean     not null default false,
  primary key (run_id, key, side)
);
create index if not exists recon_queue_open_idx on public.recon_queue (queued_at desc) where not resolved;

-- 3. Service role only.
alter table public.recon_runs  enable row level security;
alter table public.recon_queue enable row level security;
revoke all on table public.recon_runs, public.recon_queue from anon, authenticated;
grant select, insert, update, delete on table public.recon_runs, public.recon_queue to service_role;

-- Check: every row returned is a right or a setting that should not be there. Expect no rows.
select 'grant' as kind, c.relname::text as object, r.rolname::text as role, p.priv as detail
from pg_class c
join pg_namespace n on n.oid = c.relnamespace
cross join (select rolname from pg_roles where rolname in ('anon', 'authenticated')) r
cross join (values ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'), ('TRIGGER'), ('REFERENCES')) p(priv)
where n.nspname = 'public'
  and c.relname in ('recon_runs', 'recon_queue')
  and has_table_privilege(r.rolname, c.oid, p.priv)
union all
select 'rls off', c.relname::text, '', 'relrowsecurity = false'
from pg_class c
join pg_namespace n on n.oid = c.relnamespace
where n.nspname = 'public'
  and c.relname in ('recon_runs', 'recon_queue')
  and not c.relrowsecurity
order by 1, 2, 3, 4;
