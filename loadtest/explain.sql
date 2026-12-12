-- Query plans and timings for the biggest tenant (tenant 1, ~9% of all events),
-- run as the API's database user with row-level security on, like the API does:
--
--   docker compose exec -T db psql -U postgres -d usage -f - < loadtest/explain.sql

\timing on
SET ROLE usage_app;
BEGIN;
SELECT set_config('app.tenant_id', '1', true);

\echo '--- This month by day, all metrics (GET /v1/usage default)'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF)
SELECT date_trunc('day', occurred_at, 'UTC') AS bucket, metric, sum(quantity), count(*)
FROM usage_events
WHERE tenant_id = 1 AND occurred_at >= date_trunc('month', now()) AND occurred_at < now()
GROUP BY 1, 2;

\echo '--- 90-day total, one metric'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF)
SELECT metric, sum(quantity), count(*)
FROM usage_events
WHERE tenant_id = 1 AND occurred_at >= now() - interval '90 days' AND occurred_at < now()
  AND metric = 'llm_tokens'
GROUP BY metric;

\echo '--- Event list page: last hour, 100 rows'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF)
SELECT idempotency_key, metric, quantity, occurred_at, received_at
FROM usage_events
WHERE tenant_id = 1 AND occurred_at >= now() - interval '1 hour' AND occurred_at < now()
  AND (occurred_at, idempotency_key) > (now() - interval '1 hour', '')
ORDER BY occurred_at, idempotency_key
LIMIT 101;

ROLLBACK;
RESET ROLE;

\echo '--- Sizes'
SELECT relname, pg_size_pretty(pg_total_relation_size(oid)) AS total,
       pg_size_pretty(pg_relation_size(oid)) AS table_only
FROM pg_class
WHERE relname LIKE 'usage_events_20%' OR relname LIKE 'usage_hourly%'
ORDER BY relname;
SELECT pg_size_pretty(pg_database_size('usage')) AS database;
