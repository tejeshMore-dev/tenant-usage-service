-- Query plans and timings for the biggest tenant (tenant 1, ~9% of all events),
-- for the API's queries now (AFTER, with hourly totals) and before hourly totals,
-- run as the API's database user with row-level security on, like the API does:
--
--   docker compose exec -T db psql -U postgres -d usage -f - < loadtest/explain.sql

\timing on
SET ROLE usage_app;
SET jit = off;  -- as the API runs (005_no_jit.sql)
BEGIN;
SELECT set_config('app.tenant_id', '1', true);

\echo '--- AFTER: this month by day, all metrics (hourly totals + events not yet added)'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF)
WITH parts AS (
    SELECT metric, hour AS ts, quantity_sum AS quantity, event_count
    FROM usage_hourly
    WHERE tenant_id = 1 AND hour >= date_trunc('month', now()) AND hour < now()
    UNION ALL
    SELECT metric, occurred_at, quantity, 1
    FROM usage_events
    WHERE tenant_id = 1 AND received_at >= (SELECT watermark FROM rollup_state)
      AND occurred_at >= date_trunc('month', now()) AND occurred_at < now()
)
SELECT date_trunc('day', ts, 'UTC') AS bucket, metric, sum(quantity), sum(event_count)
FROM parts GROUP BY 1, 2;

\echo '--- AFTER: 90-day total, one metric'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF)
WITH parts AS (
    SELECT metric, quantity_sum AS quantity, event_count
    FROM usage_hourly
    WHERE tenant_id = 1 AND hour >= now() - interval '90 days' AND hour < now()
      AND metric = 'llm_tokens'
    UNION ALL
    SELECT metric, quantity, 1
    FROM usage_events
    WHERE tenant_id = 1 AND received_at >= (SELECT watermark FROM rollup_state)
      AND occurred_at >= now() - interval '90 days' AND occurred_at < now()
      AND metric = 'llm_tokens'
)
SELECT metric, sum(quantity), sum(event_count) FROM parts GROUP BY metric;

\echo '--- BEFORE (raw events only): this month by day, all metrics'
EXPLAIN (ANALYZE, BUFFERS, COSTS OFF)
SELECT date_trunc('day', occurred_at, 'UTC') AS bucket, metric, sum(quantity), count(*)
FROM usage_events
WHERE tenant_id = 1 AND occurred_at >= date_trunc('month', now()) AND occurred_at < now()
GROUP BY 1, 2;

\echo '--- BEFORE (raw events only): 90-day total, one metric'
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
