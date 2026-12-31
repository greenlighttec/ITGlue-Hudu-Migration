-- pgTAP: structure rules and negative access cases. Runs in one transaction and leaves nothing behind.
begin;
create extension if not exists pgtap;
grant usage on schema public to authenticated, run_worker, auth_service, launcher;
grant run_worker, launcher to postgres;  -- so that this test can act as them
select no_plan();

-- ---------- structure ----------
select is_empty($$ select c.oid::regclass from pg_class c join pg_namespace n on n.oid = c.relnamespace
  where n.nspname in ('app', 'app_migrations') and c.relkind in ('r', 'p') and not (c.relrowsecurity and c.relforcerowsecurity) $$, 'every table has RLS enabled and forced');
select is_empty($$ select p.oid::regprocedure from pg_proc p join pg_namespace n on n.oid = p.pronamespace
  where n.nspname in ('app', 'app_private') and p.prosecdef $$, 'no SECURITY DEFINER');
select is_empty($$ select p.oid::regprocedure from pg_proc p join pg_namespace n on n.oid = p.pronamespace
  where n.nspname in ('app', 'app_private') and not coalesce(p.proconfig @> array['search_path=""'], false) $$, 'every function pins search_path');
select is_empty($$ select p.oid::regprocedure from pg_proc p join pg_namespace n on n.oid = p.pronamespace, aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
  where n.nspname in ('app', 'app_private') and a.grantee = 0 $$, 'PUBLIC may not execute any function');
select is_empty($$ select c.oid::regclass from pg_class c join pg_namespace n on n.oid = c.relnamespace, aclexplode(c.relacl) a
  where n.nspname in ('app', 'app_migrations') and a.grantee = 0 $$, 'PUBLIC has no grant on any table, view or sequence');
select is_empty($$ select policyname from pg_policies where schemaname = 'app' and cmd = 'ALL' $$, 'no FOR ALL policies');
select is_empty($$ select tablename, policyname from pg_policies where schemaname = 'app' and cmd in ('INSERT', 'UPDATE') and with_check is null $$, 'INSERT and UPDATE policies have WITH CHECK');
select is_empty($$ select tablename, policyname from pg_policies where schemaname = 'app' and 'public' = any(roles) $$, 'every policy names its role');
select is_empty($$ select c.oid::regclass from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = 'app' and c.relkind = 'v'
  and not coalesce(c.reloptions @> array['security_invoker=true'], false) $$, 'views run with the rights of the caller');
select is_empty($$ select extname from pg_extension where extname not in ('plpgsql', 'pgtap', 'uuid-ossp', 'pgcrypto', 'pg_stat_statements', 'supabase_vault') $$, 'only the extensions that Supabase itself brings');
select is_empty($$ select e.extname from pg_extension e join pg_namespace n on n.oid = e.extnamespace where n.nspname in ('app', 'app_private') or (n.nspname = 'public' and e.extname <> 'pgtap') $$, 'no extension in our schemas or in public');
select ok(not has_schema_privilege(r, s, 'usage'), r || ' cannot use schema ' || s) from unnest(array['anon', 'service_role']) r, unnest(array['app', 'app_private', 'app_migrations']) s;
select is_empty($$ select id from storage.buckets where id in ('migration-data', 'run-logs') and public $$, 'both buckets are private');
select results_eq($$ select count(*)::int from storage.buckets where id in ('migration-data', 'run-logs') $$, array[2], 'both buckets exist');
select is((select string_agg(policyname || ' ' || cmd || ' ' || roles::text, ',') collate "default" from pg_policies where schemaname = 'storage'), 'hudutools_logs_sel SELECT {authenticated}', 'people can only read from Storage, by one policy');
select is_empty($$ select rolname from pg_roles where rolname in ('authenticated', 'run_worker', 'auth_service', 'launcher', 'api_login', 'launcher_login') and (rolsuper or rolbypassrls or rolcreaterole or rolcreatedb) $$, 'service roles have no special powers');
select ok(not has_column_privilege('authenticated', 'app.connections', c, 'select'), 'users cannot read ' || c) from unnest(array['hudu_key_enc', 'itglue_key_enc']) c;
select ok(not has_column_privilege('launcher', 'app.connections', c, 'select'), 'the launcher cannot read ' || c) from unnest(array['hudu_key_enc', 'itglue_key_enc']) c;
select ok(not has_column_privilege('authenticated', 'app.api_keys', 'key_hash', 'select'), 'users cannot read key hashes');
select ok(not has_table_privilege('authenticated', t, 'select'), 'users cannot read ' || t) from unnest(array['app.profiles', 'app.invites', 'app.rate_buckets', 'app.item_tasks', 'app.item_links', 'app.connection_state', 'auth.users', 'auth.sessions']) t;
select ok(not has_table_privilege('run_worker', t, 'select'), 'workers cannot read ' || t) from unnest(array['app.profiles', 'app.invites', 'auth.users', 'storage.objects', 'app.api_keys', 'app.memberships', 'app.audit_log', 'app.tenants']) t;
select ok(not has_schema_privilege('api_login', 'app', 'usage'), 'the API login has no rights without choosing a role');

-- ---------- data: two tenants ----------
insert into app.tenants (id, name) values ('a0000000-0000-0000-0000-000000000000', 'A'), ('b0000000-0000-0000-0000-000000000000', 'B');
insert into auth.users (id, email) values ('a1000000-0000-0000-0000-000000000000', 'owner-a@example.com'), ('a2000000-0000-0000-0000-000000000000', 'member-a@example.com'), ('b1000000-0000-0000-0000-000000000000', 'owner-b@example.com');
insert into app.profiles (id, email) select id, email from auth.users where id::text like '%000000-0000-0000-0000-000000000000';
insert into app.memberships values ('a1000000-0000-0000-0000-000000000000', 'a0000000-0000-0000-0000-000000000000', 'owner'), ('a2000000-0000-0000-0000-000000000000', 'a0000000-0000-0000-0000-000000000000', 'member'),
  ('b1000000-0000-0000-0000-000000000000', 'b0000000-0000-0000-0000-000000000000', 'owner');
insert into app.connections (id, tenant_id, created_by, name, hudu_url, itglue_region, hudu_key_enc, itglue_key_enc, keys_expire_at) values
  ('ac000000-0000-0000-0000-000000000000', 'a0000000-0000-0000-0000-000000000000', 'a1000000-0000-0000-0000-000000000000', 'A', 'https://a.example.com', 'us', 'x', 'x', now() + interval '1 day'),
  ('bc000000-0000-0000-0000-000000000000', 'b0000000-0000-0000-0000-000000000000', 'b1000000-0000-0000-0000-000000000000', 'B', 'https://b.example.com', 'us', 'x', 'x', now() + interval '1 day');
insert into app.runs (id, tenant_id, connection_id, created_by, name, options, status) values
  ('ad000000-0000-0000-0000-000000000000', 'a0000000-0000-0000-0000-000000000000', 'ac000000-0000-0000-0000-000000000000', 'a1000000-0000-0000-0000-000000000000', 'A', '{}', 'running'),
  ('bd000000-0000-0000-0000-000000000000', 'b0000000-0000-0000-0000-000000000000', 'bc000000-0000-0000-0000-000000000000', 'b1000000-0000-0000-0000-000000000000', 'B', '{}', 'running');
insert into app.run_issues (run_id, tenant_id, dedupe_key, severity, stage, kind, message) values
  ('ad000000-0000-0000-0000-000000000000', 'a0000000-0000-0000-0000-000000000000', '1', 'error', 's', 'k', 'a'), ('bd000000-0000-0000-0000-000000000000', 'b0000000-0000-0000-0000-000000000000', '1', 'error', 's', 'k', 'b');
insert into app.run_threads (run_id, tenant_id, attempt, name, busy_seconds) values ('ad000000-0000-0000-0000-000000000000', 'a0000000-0000-0000-0000-000000000000', 1, 't', 3600), ('bd000000-0000-0000-0000-000000000000', 'b0000000-0000-0000-0000-000000000000', 1, 't', 3600);
insert into app.items (connection_id, tenant_id, kind, itg_id, hudu_type, hudu_id, name, origin) values
  ('ac000000-0000-0000-0000-000000000000', 'a0000000-0000-0000-0000-000000000000', 'organizations', '1', 'Company', 1, 'a', 'created'), ('bc000000-0000-0000-0000-000000000000', 'b0000000-0000-0000-0000-000000000000', 'organizations', '1', 'Company', 1, 'b', 'created');
insert into app.item_tasks (connection_id, tenant_id, task, key) select c.id, c.tenant_id, t, '1' from app.connections c, unnest(array['read:organizations', 'content:documents']) t where c.id::text like '_c000000-0000-0000-0000-000000000000';
insert into app.connection_state (connection_id, tenant_id, key, value) select c.id, c.tenant_id, 'export_id', '1' from app.connections c where c.id::text like '_c000000-0000-0000-0000-000000000000';
insert into app.run_logs (run_id, tenant_id, attempt, bytes) values ('ad000000-0000-0000-0000-000000000000', 'a0000000-0000-0000-0000-000000000000', 1, 1), ('bd000000-0000-0000-0000-000000000000', 'b0000000-0000-0000-0000-000000000000', 1, 1);
insert into storage.objects (bucket_id, name) values ('run-logs', 'a0000000-0000-0000-0000-000000000000/ad000000-0000-0000-0000-000000000000/1'), ('run-logs', 'b0000000-0000-0000-0000-000000000000/bd000000-0000-0000-0000-000000000000/1'),
  ('migration-data', 'a0000000-0000-0000-0000-000000000000/ac000000-0000-0000-0000-000000000000/export/000000');
insert into app.audit_log (tenant_id, action) values ('a0000000-0000-0000-0000-000000000000', 'x'), ('b0000000-0000-0000-0000-000000000000', 'x');

create function pg_temp.act(role name, claims text) returns void language plpgsql as $$ begin
  perform set_config('request.jwt.claims', claims, true); execute format('set local role %I', role); end $$;

-- ---------- no identity ----------
select pg_temp.act('authenticated', '');
select is_empty('select id from app.runs', 'without a token nothing is visible');
reset role;

-- ---------- cross-tenant ----------
select pg_temp.act('authenticated', '{"sub":"a1000000-0000-0000-0000-000000000000","aal":"aal2"}');
select results_eq('select name from app.runs', array['A'], 'owner A sees only runs of A');
select results_eq('select name from app.connections', array['A'], 'owner A sees only connections of A');
select results_eq('select message from app.run_issues', array['a'], 'owner A sees only issues of A');
select results_eq('select count(*)::int from app.run_thread_costs', array[1], 'the cost view does not show tenant B');
select results_eq('select count(*)::int from app.audit_log', array[1], 'owner A sees only the audit log of A');
select results_eq('select name from app.items', array['a'], 'owner A sees only the items and clients of A');
select results_eq('select count(*)::int from app.run_logs', array[1], 'owner A sees only the list of logs of A');
select results_eq('select split_part(name, ''/'', 1) || bucket_id from storage.objects', array['a0000000-0000-0000-0000-000000000000run-logs'], 'in Storage, owner A sees the logs of A and never the migration data');
select throws_ok($$ insert into storage.objects (bucket_id, name) values ('run-logs', 'a0000000-0000-0000-0000-000000000000/x/1') $$, '42501', null, 'nobody can write to Storage with a user token');
select is_empty($$ update storage.objects set name = 'x' returning id $$, 'or change something there');
select throws_ok($$ update app.items set name = 'x' $$, '42501', null, 'users cannot change saved progress');
select throws_ok($$ insert into app.connections (id, tenant_id, created_by, name, hudu_url, itglue_region, keys_expire_at) values (gen_random_uuid(), 'b0000000-0000-0000-0000-000000000000', 'a1000000-0000-0000-0000-000000000000', 'x', 'https://x.example.com', 'us', now()) $$,
  '42501', null, 'owner A cannot add a connection to B');
select throws_ok($$ insert into app.runs (tenant_id, connection_id, created_by, name, options) values ('a0000000-0000-0000-0000-000000000000', 'bc000000-0000-0000-0000-000000000000', 'a1000000-0000-0000-0000-000000000000', 'x', '{}') $$,
  '42501', null, 'owner A cannot run a migration on the connection of B');
select throws_ok($$ insert into app.runs (tenant_id, connection_id, created_by, name, options) values ('a0000000-0000-0000-0000-000000000000', 'ac000000-0000-0000-0000-000000000000', 'b1000000-0000-0000-0000-000000000000', 'x', '{}') $$,
  '42501', null, 'nobody can act in the name of someone else');
select is_empty($$ update app.runs set cancel_requested = true where name = 'B' returning id $$, 'owner A cannot stop a run of B');
select throws_ok('select hudu_key_enc from app.connections', '42501', null, 'stored keys cannot be read');
select throws_ok('delete from app.runs', '42501', null, 'users cannot delete runs');
select throws_ok('update app.tenants set thread_hour_rate = 0', '42501', null, 'owners cannot change their own rate');
reset role;

-- ---------- member vs owner ----------
select pg_temp.act('authenticated', '{"sub":"a2000000-0000-0000-0000-000000000000","aal":"aal2"}');
select is_empty('select id from app.audit_log', 'members do not see the audit log');
select throws_ok($$ insert into app.api_keys (tenant_id, created_by, name, prefix, key_hash, scopes, expires_at) values ('a0000000-0000-0000-0000-000000000000', 'a2000000-0000-0000-0000-000000000000', 'x', 'x', 'x', '{read}', now()) $$,
  '42501', null, 'members cannot create API keys');
reset role;

-- ---------- aal1 vs aal2, API key scopes ----------
select pg_temp.act('authenticated', '{"sub":"a1000000-0000-0000-0000-000000000000","aal":"aal1"}');
select results_eq('select name from app.runs', array['A'], 'aal1 may read');
select is_empty('select id from storage.objects', 'aal1 cannot read logs');
select is_empty($$ update app.runs set cancel_requested = true returning id $$, 'aal1 cannot change a run');
select throws_ok($$ insert into app.connections (id, tenant_id, created_by, name, hudu_url, itglue_region, keys_expire_at) values (gen_random_uuid(), 'a0000000-0000-0000-0000-000000000000', 'a1000000-0000-0000-0000-000000000000', 'x', 'https://x.example.com', 'us', now()) $$,
  '42501', null, 'aal1 cannot store keys');
select throws_ok($$ insert into app.api_keys (tenant_id, created_by, name, prefix, key_hash, scopes, expires_at) values ('a0000000-0000-0000-0000-000000000000', 'a1000000-0000-0000-0000-000000000000', 'x', 'x', 'x', '{read}', now()) $$,
  '42501', null, 'aal1 cannot create API keys');
reset role;
select pg_temp.act('authenticated', '{"sub":"a1000000-0000-0000-0000-000000000000","aal":"aal1","scopes":["read"]}');
select is_empty($$ update app.runs set cancel_requested = true returning id $$, 'a read-only API key cannot change a run');
reset role;
select pg_temp.act('authenticated', '{"sub":"a1000000-0000-0000-0000-000000000000","aal":"aal1","scopes":["runs:write","connections:write"]}');
select isnt_empty($$ update app.runs set cancel_requested = true returning id $$, 'an API key with runs:write can');
select is_empty($$ update app.runs set cancel_requested = true where name = 'B' returning id $$, 'but not beyond the tenants of its owner');
select throws_ok($$ insert into app.api_keys (tenant_id, created_by, name, prefix, key_hash, scopes, expires_at) values ('a0000000-0000-0000-0000-000000000000', 'a1000000-0000-0000-0000-000000000000', 'x', 'x', 'x', '{read}', now()) $$,
  '42501', null, 'an API key cannot create API keys');
reset role;

-- ---------- an API key stays in its tenant although its owner belongs to two ----------
insert into app.memberships values ('a1000000-0000-0000-0000-000000000000', 'b0000000-0000-0000-0000-000000000000', 'owner');
select pg_temp.act('authenticated', '{"sub":"a1000000-0000-0000-0000-000000000000","aal":"aal2"}');
select results_eq('select name from app.runs order by name', array['A', 'B'], 'a person sees every tenant they belong to');
reset role;
select pg_temp.act('authenticated', '{"sub":"a1000000-0000-0000-0000-000000000000","aal":"aal1","scopes":["read","runs:write","connections:write"],"api_key_id":"1","tenant_id":"a0000000-0000-0000-0000-000000000000"}');
select results_eq('select name from ' || t, array['A'], 'a key of A sees only A in ' || t) from unnest(array['app.tenants', 'app.runs', 'app.connections']) t;
select results_eq('select count(*)::int from ' || t, array[1], 'a key of A sees only A in ' || t) from unnest(array['app.memberships', 'app.run_issues', 'app.run_threads', 'app.run_logs', 'app.items', 'app.audit_log']) t;
select is_empty($$ update app.runs set cancel_requested = true where name = 'B' returning id $$, 'a key of A cannot change a run of B');
select throws_ok($$ insert into app.connections (id, tenant_id, created_by, name, hudu_url, itglue_region, keys_expire_at) values (gen_random_uuid(), 'b0000000-0000-0000-0000-000000000000', 'a1000000-0000-0000-0000-000000000000', 'x', 'https://x.example.com', 'us', now()) $$,
  '42501', null, 'a key of A cannot add a connection to B');
reset role;
select pg_temp.act('authenticated', '{"sub":"a1000000-0000-0000-0000-000000000000","aal":"aal1","scopes":["read"],"api_key_id":"1"}');
select is_empty('select id from app.runs', 'a key without a tenant sees nothing');
reset role;
delete from app.memberships where user_id = 'a1000000-0000-0000-0000-000000000000' and tenant_id = 'b0000000-0000-0000-0000-000000000000';

-- ---------- worker ----------
select pg_temp.act('run_worker', '{"sub":"ad000000-0000-0000-0000-000000000000","run_id":"ad000000-0000-0000-0000-000000000000"}');
select results_eq('select name from app.runs', array['A'], 'a worker sees its own run only');
select results_eq('select hudu_url from app.connections', array['https://a.example.com'], 'a worker sees the connection of its run only');
select throws_ok($$ insert into app.run_issues (run_id, tenant_id, dedupe_key, severity, stage, kind, message) values ('bd000000-0000-0000-0000-000000000000', 'b0000000-0000-0000-0000-000000000000', '2', 'info', 's', 'k', 'x') $$,
  '42501', null, 'a worker cannot write to another run');
select throws_ok($$ insert into app.run_issues (run_id, tenant_id, dedupe_key, severity, stage, kind, message) values ('ad000000-0000-0000-0000-000000000000', 'b0000000-0000-0000-0000-000000000000', '2', 'info', 's', 'k', 'x') $$,
  '42501', null, 'a worker cannot label its rows with another tenant');
select results_eq('select name from app.items', array['a'], 'a worker sees the saved progress of its connection only');
select is_empty($$ delete from app.items where connection_id = 'bc000000-0000-0000-0000-000000000000' returning 1 $$, 'and cannot delete that of another');
select throws_ok($$ insert into app.items (connection_id, tenant_id, kind, itg_id, hudu_type, hudu_id, name, origin) values ('bc000000-0000-0000-0000-000000000000', 'b0000000-0000-0000-0000-000000000000', 'x', '2', 'Company', 1, 'x', 'created') $$,
  '42501', null, 'or write to it');
select throws_ok($$ insert into app.connection_state (connection_id, tenant_id, key, value) values ('ac000000-0000-0000-0000-000000000000', 'b0000000-0000-0000-0000-000000000000', 'x', '1') $$, '42501', null, 'or label it with another tenant');
select throws_ok($$ update app.runs set status = 'queued' $$, '42501', null, 'a worker cannot queue itself again');
select throws_ok($$ update app.runs set thread_hour_rate = 0 $$, '42501', null, 'a worker cannot change the rate');
select isnt_empty($$ update app.runs set status = 'succeeded' returning id $$, 'a worker can finish');
select is_empty('select id from app.connections', 'after that the keys are out of reach');
select is_empty('select 1 from app.items', 'and the saved progress too');
reset role;

-- ---------- launcher ----------
select pg_temp.act('launcher', '');
select throws_ok($$ update app.connections set hudu_key_enc = null where false or keys_expire_at > now() returning hudu_key_enc $$, '42501', null, 'the launcher cannot read keys while updating');
select lives_ok($$ update app.connections set hudu_key_enc = null, itglue_key_enc = null where keys_expire_at < now() $$, 'the launcher can clear expired keys');
select throws_ok('select message from app.run_issues', '42501', null, 'the launcher cannot read issues');
select throws_ok('select name from app.items', '42501', null, 'the launcher cannot read items');
select throws_ok('select otp_hash from app.invites', '42501', null, 'the launcher cannot read one-time codes back');
select is_empty($$ delete from app.item_tasks where connection_id = 'ac000000-0000-0000-0000-000000000000' returning 1 $$, 'the launcher cannot remove progress while the keys are valid');
reset role;
update app.connections set keys_expire_at = now() - interval '1 second' where id = 'bc000000-0000-0000-0000-000000000000';
select pg_temp.act('launcher', '');
select results_eq($$ delete from app.item_tasks where connection_id = 'bc000000-0000-0000-0000-000000000000' returning task $$, array['read:organizations'], 'after that it removes the notes about source data and nothing else');
reset role;
select results_eq($$ select count(*)::int from app.connections where id = 'ac000000-0000-0000-0000-000000000000' and hudu_key_enc is not null $$, array[1], 'keys that are still valid stay');

select * from finish();
rollback;
