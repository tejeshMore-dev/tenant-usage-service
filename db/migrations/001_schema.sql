-- Step 1: customers and their raw usage events. See docs/SPEC.md sections 2 and 3.

CREATE TABLE tenants (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name         text        NOT NULL,
    -- SHA-256 of the API key. The key itself is never stored.
    api_key_hash bytea       NOT NULL UNIQUE,
    created_at   timestamptz NOT NULL DEFAULT now()
);

-- One row per usage event. Split into one piece (partition) per month of occurred_at.
CREATE TABLE usage_events (
    tenant_id       bigint      NOT NULL REFERENCES tenants (id),
    metric          text        NOT NULL,
    quantity        bigint      NOT NULL CHECK (quantity >= 0),
    occurred_at     timestamptz NOT NULL,
    received_at     timestamptz NOT NULL DEFAULT now(),
    idempotency_key text        NOT NULL CHECK (char_length(idempotency_key) BETWEEN 1 AND 128),
    -- The one index on this table. It blocks duplicate events (a retry is skipped),
    -- and finds one tenant's events in a time range. It starts with tenant_id,
    -- so no separate tenant_id index is needed.
    PRIMARY KEY (tenant_id, occurred_at, idempotency_key)
) PARTITION BY RANGE (occurred_at);

-- Creates the monthly partitions covering [p_from, p_to) that don't exist yet,
-- named usage_events_YYYY_MM, with month boundaries in UTC. Safe to call repeatedly.
CREATE FUNCTION ensure_usage_partitions(p_from timestamptz, p_to timestamptz)
RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE
    month_start timestamp := date_trunc('month', p_from AT TIME ZONE 'UTC');
    part_name   text;
    created     integer := 0;
BEGIN
    WHILE (month_start AT TIME ZONE 'UTC') < p_to LOOP
        part_name := 'usage_events_' || to_char(month_start, 'YYYY_MM');
        IF to_regclass(part_name) IS NULL THEN
            EXECUTE format(
                'CREATE TABLE %I PARTITION OF usage_events FOR VALUES FROM (%L) TO (%L)',
                part_name,
                month_start AT TIME ZONE 'UTC',
                (month_start + interval '1 month') AT TIME ZONE 'UTC'
            );
            created := created + 1;
        END IF;
        month_start := month_start + interval '1 month';
    END LOOP;
    RETURN created;
END;
$$;

-- Events may be up to 30 days old (seed data goes back 90 days), so start 4 months back.
-- Two months ahead for now; from step 9 the worker keeps creating future months.
SELECT ensure_usage_partitions(now() - interval '4 months', now() + interval '2 months');
