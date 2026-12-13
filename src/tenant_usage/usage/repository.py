"""SQL for usage totals. Every function runs inside a tenant transaction (db.tenant_tx)."""

from datetime import datetime

import asyncpg

from tenant_usage.usage.schemas import Granularity


def usage_sql(granularity: Granularity) -> str:
    """Usage totals = hourly totals + events the worker hasn't added yet.

    usage_hourly holds every event received before the bookmark
    (rollup_state.watermark, passed in as $5); the raw part adds only events
    received since, a few seconds' worth. The bookmark is read first, in the same
    repeatable-read transaction, so both reads see the same moment: the worker
    moves events and the bookmark in one transaction, so each event is counted
    exactly once. Passing the bookmark as a value (rather than a subquery) lets
    Postgres see it's recent and use the (tenant_id, received_at) index.

    granularity comes from a fixed list (the Granularity enum), so putting it in
    the SQL text is safe. Everything the client sends goes in as a parameter.
    """
    if granularity is Granularity.total:
        bucket = "NULL::timestamptz"
    else:
        bucket = f"date_trunc('{granularity.value}', ts, 'UTC')"
    return f"""
    WITH parts AS (
        SELECT metric, hour AS ts, quantity_sum AS quantity, event_count
        FROM usage_hourly
        WHERE tenant_id = $1 AND hour >= $2 AND hour < $3
          AND ($4::text IS NULL OR metric = $4)
        UNION ALL
        SELECT metric, occurred_at, quantity, 1
        FROM usage_events
        WHERE tenant_id = $1
          AND received_at >= $5
          AND occurred_at >= $2 AND occurred_at < $3
          AND ($4::text IS NULL OR metric = $4)
    )
    SELECT {bucket} AS bucket, metric, sum(quantity)::bigint AS quantity,
           sum(event_count)::bigint AS event_count
    FROM parts
    GROUP BY 1, 2
    ORDER BY 1 NULLS FIRST, 2
    """


async def fetch_watermark(conn: asyncpg.Connection) -> datetime:
    """The worker's bookmark: every event received before it is in usage_hourly."""
    return await conn.fetchval("SELECT watermark FROM rollup_state")


async def fetch_usage(
    conn: asyncpg.Connection,
    tenant_id: int,
    start: datetime,
    end: datetime,
    metric: str | None,
    watermark: datetime,
    granularity: Granularity,
) -> list[asyncpg.Record]:
    return await conn.fetch(usage_sql(granularity), tenant_id, start, end, metric, watermark)
