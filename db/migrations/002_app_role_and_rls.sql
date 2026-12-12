-- Step 6: a second wall between tenants, inside the database itself.
--
-- The API connects as usage_app (created by app/migrate.py, password from the
-- environment). It doesn't own the tables, so row-level security applies to it:
-- Postgres only returns, and only accepts, rows whose tenant_id matches the
-- tenant the current transaction is running as. Even a query that forgot
-- "WHERE tenant_id = ..." can't see or write another tenant's data.
--
-- The API sets app.tenant_id at the start of each transaction with
-- set_config('app.tenant_id', <id>, true); "true" means it ends with the
-- transaction, so a reused connection never carries one tenant's id into
-- another tenant's request. If it isn't set, no rows match at all.

-- tenants has no row-level security: the API must look up any key to find out
-- who is calling. It only gets SELECT; tenants are added outside the API.
GRANT SELECT ON tenants TO usage_app;
GRANT SELECT, INSERT ON usage_events TO usage_app;

ALTER TABLE usage_events ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON usage_events
    USING      (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::bigint)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::bigint);
