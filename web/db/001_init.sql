-- Hudu Tools schema for a Supabase database. Applied by `hudutools migrate` as the role postgres, after Auth and Storage made their own tables.
-- It stays in schemas that the Data API does not expose; the server connects to PostgreSQL directly.
-- Rules enforced here (and re-checked by db/tests): RLS enabled + forced on every table, per-command policies,
-- no SECURITY DEFINER, pinned search_path, nothing granted to PUBLIC, identity from the JWT "sub".
create schema app;
create schema app_private;
revoke all on schema public, app, app_private from public;
revoke create on schema public from public;
revoke all on schema public from anon, authenticated;
alter default privileges in schema app revoke all on tables from public;
alter default privileges in schema app revoke all on sequences from public;
alter default privileges revoke execute on functions from public;

-- Group roles. The API logs in as api_login (no rights of its own) and switches role per transaction.
-- Supabase brings `authenticated`. Roles belong to the server, so ours can exist already in a restored database.
do $$ begin
  begin create role run_worker nologin; exception when duplicate_object then null; end;
  begin create role auth_service nologin; exception when duplicate_object then null; end;
  begin create role launcher nologin; exception when duplicate_object then null; end;
  begin create role api_login login noinherit; exception when duplicate_object then null; end;
  begin create role launcher_login login noinherit; exception when duplicate_object then null; end;
end $$;
grant authenticated, run_worker, auth_service to api_login;
grant launcher to launcher_login;
grant usage on schema app, app_private to authenticated, run_worker, auth_service, launcher;

-- Claims of the verified token, set by the API with SET LOCAL.
create function app_private.claims() returns jsonb language sql stable security invoker set search_path = ''
  as $$ select coalesce(nullif(pg_catalog.current_setting('request.jwt.claims', true), ''), '{}')::jsonb $$;
create function app_private.uid() returns uuid language sql stable security invoker set search_path = ''
  as $$ select nullif(app_private.claims() ->> 'sub', '')::uuid $$;
create function app_private.run_id() returns uuid language sql stable security invoker set search_path = ''
  as $$ select nullif(app_private.claims() ->> 'run_id', '')::uuid $$;
-- Interactive callers need a second factor; API keys need the scope that an aal2 session gave them.
create function app_private.may(scope text) returns boolean language sql stable security invoker set search_path = ''
  as $$ select app_private.claims() ->> 'aal' = 'aal2' or coalesce(app_private.claims() -> 'scopes' ? scope, false) $$;
create function app_private.is_aal2() returns boolean language sql stable security invoker set search_path = ''
  as $$ select coalesce(app_private.claims() ->> 'aal' = 'aal2', false) $$;

create table app.tenants (
  id uuid primary key default gen_random_uuid(),
  name text not null check (length(name) between 1 and 120),
  max_parallel_runs int not null default 2 check (max_parallel_runs between 1 and 20),
  max_threads int not null default 16 check (max_threads between 2 and 64),
  thread_hour_rate numeric(12,4) not null default 0 check (thread_hour_rate >= 0),
  currency text not null default 'USD' check (currency ~ '^[A-Z]{3}$'),
  created_at timestamptz not null default now()
);
-- Accounts, passwords, second factors and sessions belong to Supabase Auth. This is what the application adds to them.
create table app.profiles (
  id uuid primary key references auth.users on delete cascade,
  email text not null unique check (email = lower(email) and length(email) <= 254),
  mfa_enrolled boolean not null default false,
  signed_out_before timestamptz,  -- sessions that began earlier are refused, also while their token is still valid
  last_sign_in_at timestamptz,
  created_at timestamptz not null default now()
);
create table app.memberships (
  user_id uuid not null references app.profiles on delete cascade,
  tenant_id uuid not null references app.tenants on delete cascade,
  role text not null check (role in ('owner', 'member')),
  created_at timestamptz not null default now(),
  primary key (user_id, tenant_id)
);
create index on app.memberships (tenant_id);
create table app.invites (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references app.tenants on delete cascade,
  email text not null check (email = lower(email)),
  role text not null check (role in ('owner', 'member')),
  token_hash bytea not null unique,
  created_by uuid not null references app.profiles,
  -- How the invited person proves the account. The launcher prepares it: a new account gets a one-time code from Supabase Auth,
  -- an existing one has to sign in with its own password.
  method text not null default 'invite' check (method in ('invite', 'recovery', 'login')),
  otp_hash text,
  prepared_at timestamptz,
  expires_at timestamptz not null,
  used_at timestamptz
);
create index on app.invites (expires_at);
create table app.api_keys (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references app.tenants on delete cascade,
  created_by uuid not null references app.profiles on delete cascade,
  name text not null check (length(name) between 1 and 80),
  prefix text not null,
  key_hash bytea not null unique,
  scopes text[] not null check (scopes <@ array['read', 'connections:write', 'runs:write']),
  expires_at timestamptz not null,
  last_used_at timestamptz,
  revoked_at timestamptz,
  created_at timestamptz not null default now()
);
create table app.connections (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references app.tenants on delete cascade,
  created_by uuid not null references app.profiles,
  name text not null check (length(name) between 1 and 120),
  hudu_url text not null check (hudu_url ~ '^https?://[^/]+$'),
  itglue_region text not null check (itglue_region in ('us', 'eu', 'au')),
  hudu_key_enc bytea,
  itglue_key_enc bytea,
  keys_expire_at timestamptz not null,
  data_deleted_at timestamptz,  -- when the copy of the IT Glue data was removed from Storage
  created_at timestamptz not null default now()
);
create index on app.connections (tenant_id);
create index on app.connections (keys_expire_at) where data_deleted_at is null;
create table app.runs (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references app.tenants on delete cascade,
  connection_id uuid not null references app.connections,
  created_by uuid not null references app.profiles,
  name text not null check (length(name) between 1 and 120),
  status text not null default 'queued'
    check (status in ('queued', 'running', 'needs_input', 'succeeded', 'completed_with_issues', 'failed', 'cancelled')),
  mode text not null default 'check' check (mode in ('check', 'migrate')),
  options jsonb not null,
  checks jsonb,
  totals jsonb not null default '{}',
  error text,
  attempts int not null default 0,
  cancel_requested boolean not null default false,
  thread_hour_rate numeric(12,4) not null default 0,
  currency text not null default 'USD',
  heartbeat_at timestamptz,
  created_at timestamptz not null default now(),
  started_at timestamptz,
  finished_at timestamptz
);
create index on app.runs (tenant_id, created_at desc);
create index on app.runs (status) where status in ('queued', 'running');
-- One migration at a time per connection: two would create the same items twice.
create unique index runs_one_active_per_connection on app.runs (connection_id) where status in ('queued', 'running', 'needs_input');
create table app.run_stages (
  run_id uuid not null references app.runs on delete cascade,
  tenant_id uuid not null references app.tenants on delete cascade,
  name text not null,
  position int not null,
  title text not null,
  status text not null check (status in ('waiting', 'running', 'completed', 'completed_with_issues', 'failed', 'skipped')),
  total int not null default 0,
  done int not null default 0,
  created int not null default 0,
  updated int not null default 0,
  matched int not null default 0,
  skipped int not null default 0,
  failed int not null default 0,
  error text,
  started_at timestamptz,
  finished_at timestamptz,
  primary key (run_id, name)
);
-- One row per worker thread. attempt separates containers, so a resumed run adds to the cost instead of replacing it.
create table app.run_threads (
  run_id uuid not null references app.runs on delete cascade,
  tenant_id uuid not null references app.tenants on delete cascade,
  attempt int not null,
  name text not null,
  busy_seconds double precision not null default 0,
  cpu_seconds double precision not null default 0,
  itglue_calls bigint not null default 0,
  hudu_calls bigint not null default 0,
  bytes_in bigint not null default 0,
  bytes_out bigint not null default 0,
  items bigint not null default 0,
  current_task text,
  updated_at timestamptz not null default now(),
  primary key (run_id, attempt, name)
);
create table app.run_issues (
  id bigint generated always as identity primary key,
  run_id uuid not null references app.runs on delete cascade,
  tenant_id uuid not null references app.tenants on delete cascade,
  dedupe_key text not null,
  severity text not null check (severity in ('info', 'warning', 'error')),
  stage text not null,
  kind text not null,
  item text,
  company text,
  message text not null,
  action text,
  itglue_url text,
  hudu_url text,
  resolved boolean not null default false,
  created_at timestamptz not null default now(),
  unique (run_id, dedupe_key)
);
-- ---------- saved progress of a connection: a container that takes over continues from here ----------
-- Which IT Glue item became which Hudu item. Organizations are the clients.
create table app.items (
  connection_id uuid not null references app.connections on delete cascade,
  tenant_id uuid not null references app.tenants on delete cascade,
  kind text not null check (length(kind) <= 60),
  itg_id text not null check (length(itg_id) <= 200),
  hudu_type text not null,
  hudu_id bigint not null check (hudu_id > 0),
  company_id bigint,
  name text not null,
  url text,
  origin text not null check (origin in ('created', 'matched', 'embedded')),
  extra jsonb not null default '{}',
  updated_at timestamptz not null default now(),
  primary key (connection_id, kind, itg_id)
);
create index on app.items (connection_id, kind, name);
create table app.item_tasks (
  connection_id uuid not null references app.connections on delete cascade,
  tenant_id uuid not null references app.tenants on delete cascade,
  task text not null,
  key text not null,
  primary key (connection_id, task, key)
);
create table app.item_links (
  connection_id uuid not null references app.connections on delete cascade,
  tenant_id uuid not null references app.tenants on delete cascade,
  from_type text not null,
  from_id bigint not null,
  to_kind text not null,
  to_id text not null,
  primary key (connection_id, from_type, from_id, to_kind, to_id)
);
create table app.connection_state (
  connection_id uuid not null references app.connections on delete cascade,
  tenant_id uuid not null references app.tenants on delete cascade,
  key text not null,
  value jsonb not null,
  primary key (connection_id, key)
);
-- The log of each container is an encrypted object in the bucket run-logs.
create table app.run_logs (
  run_id uuid not null references app.runs on delete cascade,
  tenant_id uuid not null references app.tenants on delete cascade,
  attempt int not null,
  bytes bigint not null check (bytes >= 0),
  updated_at timestamptz not null default now(),
  primary key (run_id, attempt)
);
create table app.audit_log (
  id bigint generated always as identity primary key,
  tenant_id uuid references app.tenants on delete cascade,
  actor uuid,
  action text not null,
  target text,
  detail jsonb not null default '{}',
  ip inet,
  created_at timestamptz not null default now()
);
create index on app.audit_log (tenant_id, id desc);
create table app.rate_buckets (
  key text primary key,
  window_start timestamptz not null,
  hits int not null
);

-- Cost is derived, never stored: busy thread time x the rate the run started with.
create view app.run_thread_costs with (security_invoker = true, security_barrier = true) as
  select t.*, r.currency, round((t.busy_seconds / 3600.0)::numeric * r.thread_hour_rate, 4) as cost
  from app.run_threads t join app.runs r on r.id = t.run_id;

do $$ declare t record; begin
  for t in select c.oid::regclass as name from pg_class c join pg_namespace n on n.oid = c.relnamespace
           where n.nspname = 'app' and c.relkind = 'r' loop
    execute format('alter table %s enable row level security', t.name);
    execute format('alter table %s force row level security', t.name);
  end loop;
end $$;

-- ---------- authenticated: own tenants only, writes need aal2 or an API key scope ----------
grant select on app.tenants, app.memberships, app.runs, app.run_stages, app.run_threads, app.run_issues, app.run_thread_costs, app.run_logs, app.items, app.audit_log to authenticated;
grant select (id, tenant_id, created_by, name, prefix, scopes, expires_at, last_used_at, revoked_at, created_at) on app.api_keys to authenticated;
grant insert (tenant_id, created_by, name, prefix, key_hash, scopes, expires_at), update (revoked_at) on app.api_keys to authenticated;
-- The encrypted keys can be written by a user but never read back.
grant select (id, tenant_id, created_by, name, hudu_url, itglue_region, keys_expire_at, created_at) on app.connections to authenticated;
grant insert (id, tenant_id, created_by, name, hudu_url, itglue_region, hudu_key_enc, itglue_key_enc, keys_expire_at) on app.connections to authenticated;
grant update (name, hudu_key_enc, itglue_key_enc, keys_expire_at, data_deleted_at) on app.connections to authenticated;
grant insert (tenant_id, connection_id, created_by, name, options, mode, thread_hour_rate, currency) on app.runs to authenticated;
grant update (name, options, mode, status, cancel_requested, attempts, error, finished_at) on app.runs to authenticated;
grant update (resolved) on app.run_issues to authenticated;
grant insert on app.audit_log to authenticated;

create policy m_sel on app.memberships for select to authenticated using (user_id = (select app_private.uid()));
create policy t_sel on app.tenants for select to authenticated
  using (id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid())));
create policy k_sel on app.api_keys for select to authenticated
  using (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid()) and m.role = 'owner'));
create policy k_ins on app.api_keys for insert to authenticated with check (
  created_by = (select app_private.uid())
  and tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid()) and m.role = 'owner'));
create policy k_upd on app.api_keys for update to authenticated
  using (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid()) and m.role = 'owner'))
  with check (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid()) and m.role = 'owner'));
create policy k_ins_aal2 on app.api_keys as restrictive for insert to authenticated with check ((select app_private.is_aal2()));
create policy k_upd_aal2 on app.api_keys as restrictive for update to authenticated using ((select app_private.is_aal2())) with check ((select app_private.is_aal2()));

create policy c_sel on app.connections for select to authenticated
  using (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid())));
create policy c_ins on app.connections for insert to authenticated with check (
  created_by = (select app_private.uid()) and tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid())));
create policy c_upd on app.connections for update to authenticated
  using (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid())))
  with check (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid())));
create policy c_ins_mfa on app.connections as restrictive for insert to authenticated with check ((select app_private.may('connections:write')));
create policy c_upd_mfa on app.connections as restrictive for update to authenticated
  using ((select app_private.may('connections:write'))) with check ((select app_private.may('connections:write')));

create policy r_sel on app.runs for select to authenticated
  using (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid())));
create policy r_ins on app.runs for insert to authenticated with check (
  created_by = (select app_private.uid())
  and tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid()))
  and connection_id in (select c.id from app.connections c where c.tenant_id = runs.tenant_id));
create policy r_upd on app.runs for update to authenticated
  using (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid())))
  with check (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid()))
              and status in ('queued', 'running', 'cancelled'));
create policy r_ins_mfa on app.runs as restrictive for insert to authenticated with check ((select app_private.may('runs:write')));
create policy r_upd_mfa on app.runs as restrictive for update to authenticated
  using ((select app_private.may('runs:write'))) with check ((select app_private.may('runs:write')));

create policy s_sel on app.run_stages for select to authenticated
  using (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid())));
create policy th_sel on app.run_threads for select to authenticated
  using (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid())));
create policy lg_sel on app.run_logs for select to authenticated
  using (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid())));
create policy it_sel on app.items for select to authenticated
  using (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid())));
create policy i_sel on app.run_issues for select to authenticated
  using (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid())));
create policy i_upd on app.run_issues for update to authenticated
  using (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid())))
  with check (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid())));
create policy i_upd_mfa on app.run_issues as restrictive for update to authenticated
  using ((select app_private.may('runs:write'))) with check ((select app_private.may('runs:write')));
create policy a_sel on app.audit_log for select to authenticated
  using (tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid()) and m.role = 'owner'));
create policy a_ins on app.audit_log for insert to authenticated with check (
  actor = (select app_private.uid()) and tenant_id in (select m.tenant_id from app.memberships m where m.user_id = (select app_private.uid())));

-- ---------- run_worker: exactly the run named in its token, while that run is running ----------
grant select on app.runs to run_worker;
grant update (status, checks, totals, error, heartbeat_at, finished_at) on app.runs to run_worker;
grant select (id, tenant_id, hudu_url, itglue_region, hudu_key_enc, itglue_key_enc) on app.connections to run_worker;
grant select, insert, update on app.run_stages, app.run_threads, app.run_issues, app.run_logs to run_worker;
grant select, insert, update, delete on app.items, app.item_tasks, app.item_links, app.connection_state to run_worker;

create policy wr_sel on app.runs for select to run_worker using (id = (select app_private.run_id()));
create policy wr_upd on app.runs for update to run_worker using (id = (select app_private.run_id()) and status = 'running')
  with check (id = (select app_private.run_id()) and status in ('running', 'needs_input', 'succeeded', 'completed_with_issues', 'failed', 'cancelled'));
create policy wc_sel on app.connections for select to run_worker
  using (id in (select r.connection_id from app.runs r where r.id = (select app_private.run_id()) and r.status = 'running'));
do $$ declare t text; begin
  foreach t in array array['run_stages', 'run_threads', 'run_issues', 'run_logs'] loop
    execute format('create policy w_sel on app.%I for select to run_worker using (run_id = (select app_private.run_id()))', t);
    execute format('create policy w_ins on app.%I for insert to run_worker with check (run_id = (select app_private.run_id())
      and tenant_id = (select r.tenant_id from app.runs r where r.id = (select app_private.run_id())))', t);
    execute format('create policy w_upd on app.%I for update to run_worker using (run_id = (select app_private.run_id()))
      with check (run_id = (select app_private.run_id()) and tenant_id = (select r.tenant_id from app.runs r where r.id = (select app_private.run_id())))', t);
  end loop;
end $$;

-- Saved progress: only of the connection whose run it is doing now.
create function app_private.run_connection() returns uuid language sql stable security invoker set search_path = ''
  as $$ select r.connection_id from app.runs r where r.id = app_private.run_id() and r.status = 'running' $$;
create function app_private.run_tenant() returns uuid language sql stable security invoker set search_path = ''
  as $$ select r.tenant_id from app.runs r where r.id = app_private.run_id() and r.status = 'running' $$;
do $$ declare t text; begin
  foreach t in array array['items', 'item_tasks', 'item_links', 'connection_state'] loop
    execute format('create policy w_sel on app.%I for select to run_worker using (connection_id = (select app_private.run_connection()))', t);
    execute format('create policy w_ins on app.%I for insert to run_worker with check (connection_id = (select app_private.run_connection()) and tenant_id = (select app_private.run_tenant()))', t);
    execute format('create policy w_upd on app.%I for update to run_worker using (connection_id = (select app_private.run_connection()))
      with check (connection_id = (select app_private.run_connection()) and tenant_id = (select app_private.run_tenant()))', t);
    execute format('create policy w_del on app.%I for delete to run_worker using (connection_id = (select app_private.run_connection()))', t);
  end loop;
end $$;

-- ---------- launcher: queue, crash recovery, retention. Never sees the encrypted keys ----------
grant select on app.runs, app.tenants to launcher;
grant update (status, attempts, error, heartbeat_at, started_at, finished_at) on app.runs to launcher;
grant select (id, tenant_id, keys_expire_at, data_deleted_at), update (hudu_key_enc, itglue_key_enc, data_deleted_at) on app.connections to launcher;
grant select, delete on app.rate_buckets, app.run_logs, app.item_tasks, app.connection_state to launcher;
grant select (id, email) on app.profiles to launcher;
grant select (id, email, method, prepared_at, expires_at, used_at), update (method, otp_hash, prepared_at), delete on app.invites to launcher;
create policy l_sel on app.runs for select to launcher using (true);
create policy l_upd on app.runs for update to launcher using (true) with check (status in ('queued', 'running', 'failed', 'cancelled', 'succeeded', 'completed_with_issues', 'needs_input'));
create policy l_sel on app.tenants for select to launcher using (true);
create policy l_sel on app.connections for select to launcher using (true);
create policy l_upd on app.connections for update to launcher using (keys_expire_at < now())
  with check (hudu_key_enc is null and itglue_key_enc is null);
create policy l_sel on app.invites for select to launcher using (true);
create policy l_upd on app.invites for update to launcher using (used_at is null and expires_at > now()) with check (used_at is null);
create policy l_del on app.invites for delete to launcher using (expires_at < now());
create policy l_sel on app.profiles for select to launcher using (true);
create policy l_sel on app.run_logs for select to launcher using (true);
create policy l_del on app.run_logs for delete to launcher using (updated_at < now() - interval '1 day');
-- Of the saved progress it may remove only the notes about source data that is deleted with the keys.
create policy l_sel on app.item_tasks for select to launcher using (task like 'read:%' or task like 'related:%');
create policy l_del on app.item_tasks for delete to launcher using (
  (task like 'read:%' or task like 'related:%') and connection_id in (select c.id from app.connections c where c.keys_expire_at < now()));
create policy l_sel on app.connection_state for select to launcher using (key like 'export%' or key = 'run_id');
create policy l_del on app.connection_state for delete to launcher using (
  (key like 'export%' or key = 'run_id') and connection_id in (select c.id from app.connections c where c.keys_expire_at < now()));
create policy l_sel on app.rate_buckets for select to launcher using (window_start < now() - interval '1 day');
create policy l_del on app.rate_buckets for delete to launcher using (window_start < now() - interval '1 day');

-- ---------- auth_service: profiles and membership management, server code only ----------
grant select, insert, update on app.profiles, app.invites to auth_service;
grant select, insert, update, delete on app.memberships, app.rate_buckets to auth_service;
grant select, update (last_used_at, revoked_at) on app.api_keys to auth_service;
grant select on app.tenants to auth_service;
grant insert on app.audit_log to auth_service;
do $$ declare t text; begin
  foreach t in array array['profiles', 'invites', 'memberships', 'rate_buckets'] loop
    execute format('create policy au_sel on app.%I for select to auth_service using (true)', t);
    execute format('create policy au_ins on app.%I for insert to auth_service with check (true)', t);
    execute format('create policy au_upd on app.%I for update to auth_service using (true) with check (true)', t);
  end loop;
  foreach t in array array['memberships', 'rate_buckets'] loop
    execute format('create policy au_del on app.%I for delete to auth_service using (true)', t);
  end loop;
end $$;
create policy au_sel on app.api_keys for select to auth_service using (true);
create policy au_upd on app.api_keys for update to auth_service using (true) with check (true);
create policy au_sel on app.tenants for select to auth_service using (true);
create policy au_ins on app.audit_log for insert to auth_service with check (true);

grant execute on all functions in schema app_private to authenticated, run_worker, auth_service, launcher;

-- ---------- Storage: private buckets, paths begin with the tenant ----------
insert into storage.buckets (id, name, public, file_size_limit) values
  ('migration-data', 'migration-data', false, 50 * 1024 * 1024),  -- {tenant}/{connection}/export|raw/...: worker and launcher only
  ('run-logs', 'run-logs', false, 50 * 1024 * 1024)               -- {tenant}/{run}/{attempt}
on conflict (id) do update set public = false, file_size_limit = excluded.file_size_limit;
-- People read the logs of their tenants with their own token. There is no policy for anything else, so nothing else is possible.
create policy hudutools_logs_sel on storage.objects for select to authenticated using (
  bucket_id = 'run-logs' and (select app_private.is_aal2())
  and split_part(name, '/', 1) in (select m.tenant_id::text from app.memberships m where m.user_id = (select app_private.uid())));
