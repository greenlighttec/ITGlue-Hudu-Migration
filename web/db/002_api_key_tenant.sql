-- An API key works in the tenant it was made for, also when its owner belongs to others. Every policy for `authenticated` finds the
-- caller's tenants through app.memberships, so limiting what a key sees there limits it everywhere.
create function app_private.in_key_tenant(tenant uuid) returns boolean language sql stable security invoker set search_path = ''
  as $$ select not (app_private.claims() ? 'api_key_id') or coalesce(tenant = nullif(app_private.claims() ->> 'tenant_id', '')::uuid, false) $$;
revoke execute on function app_private.in_key_tenant(uuid) from public;
grant execute on function app_private.in_key_tenant(uuid) to authenticated;
create policy m_sel_key on app.memberships as restrictive for select to authenticated using (app_private.in_key_tenant(tenant_id));
