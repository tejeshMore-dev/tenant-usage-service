-- Step 9: hourly totals, kept up to date by the worker (app/worker.py).
-- See docs/SPEC.md section 7.

-- Running totals per tenant, hour (UTC, of occurred_at) and metric.
CREATE TABLE usage_hourly (
    tenant_id    bigint      NOT NULL,
    hour         timestamptz NOT NULL,
    metric       text        NOT NULL,
    quantity_sum bigint      NOT NULL,
    event_count  bigint      NOT NULL,
    PRIMARY KEY (tenant_id, hour, metric)
);

-- The worker's bookmark: every event with received_at < watermark is already in
-- usage_hourly. Exactly one row.
CREATE TABLE rollup_state (
    only_one  boolean     PRIMARY KEY DEFAULT true CHECK (only_one),
    watermark timestamptz NOT NULL
);

-- Reads add "events received after the bookmark" for one tenant.
CREATE INDEX usage_events_tenant_received_idx ON usage_events (tenant_id, received_at);
-- The worker finds "all events received in this 2-second window".
-- A BRIN index (min/max received_at per block of rows) would be far smaller and
-- cheaper to keep up to date, and suits live data, which lands on disk in arrival
-- order. But the 50M seed writes 90 days in random order, and on that data
-- Postgres judged BRIN useless and walked the whole (tenant_id, received_at) index
-- instead (30+ s per round). A plain index on received_at works for both.
CREATE INDEX usage_events_received_idx ON usage_events (received_at);

-- Fold in events that already exist. Run while the API is stopped (Docker Compose
-- runs migrations before the API starts), so no event is mid-write.
SET LOCAL work_mem = '256MB';
INSERT INTO rollup_state (watermark)
SELECT greatest(now(), max(received_at) + interval '1 microsecond') FROM usage_events;
INSERT INTO usage_hourly (tenant_id, hour, metric, quantity_sum, event_count)
SELECT tenant_id, date_trunc('hour', occurred_at, 'UTC'), metric, sum(quantity), count(*)
FROM usage_events
WHERE received_at < (SELECT watermark FROM rollup_state)
GROUP BY 1, 2, 3;

GRANT SELECT ON usage_hourly, rollup_state TO usage_app;

ALTER TABLE usage_hourly ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON usage_hourly
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::bigint);
