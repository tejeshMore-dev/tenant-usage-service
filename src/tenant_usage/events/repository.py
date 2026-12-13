"""SQL for usage events. Every function runs inside a tenant transaction (db.tenant_tx)."""

from datetime import datetime

import asyncpg

from tenant_usage.events.schemas import EventIn

# The whole batch is saved by one statement: the events travel as arrays and
# unnest() turns them back into rows. One round trip, however big the batch.
# ON CONFLICT DO NOTHING skips events whose (tenant, occurred_at, key) is already
# saved, which is what makes retries safe.
INSERT_EVENTS = """
INSERT INTO usage_events (tenant_id, occurred_at, idempotency_key, metric, quantity)
SELECT $1, e.occurred_at, e.key, e.metric, e.quantity
FROM unnest($2::timestamptz[], $3::text[], $4::text[], $5::bigint[])
     AS e(occurred_at, key, metric, quantity)
ON CONFLICT DO NOTHING
"""

# Keyset paging: each page continues right after the last (occurred_at, key) of the
# previous one. That is one jump in the primary key index, however deep the page,
# unlike OFFSET, which would re-read every earlier row.
LIST_EVENTS = """
SELECT idempotency_key, metric, quantity, occurred_at, received_at
FROM usage_events
WHERE tenant_id = $1 AND occurred_at >= $2 AND occurred_at < $3
  AND (occurred_at, idempotency_key) > ($4, $5)
  AND ($6::text IS NULL OR metric = $6)
ORDER BY occurred_at, idempotency_key
LIMIT $7
"""


async def insert_events(conn: asyncpg.Connection, tenant_id: int, events: list[EventIn]) -> int:
    """Saves the events, skipping ones already saved. Returns how many were new."""
    status = await conn.execute(
        INSERT_EVENTS,
        tenant_id,
        [e.occurred_at for e in events],
        [e.idempotency_key for e in events],
        [e.metric for e in events],
        [e.quantity for e in events],
    )
    return int(status.rsplit(" ", 1)[1])  # Postgres replies "INSERT 0 <rows saved>"


async def list_events(
    conn: asyncpg.Connection,
    tenant_id: int,
    start: datetime,
    end: datetime,
    after_time: datetime,
    after_key: str,
    metric: str | None,
    limit: int,
) -> list[asyncpg.Record]:
    """Up to `limit` events in [start, end), oldest first, after (after_time, after_key)."""
    return await conn.fetch(
        LIST_EVENTS, tenant_id, start, end, after_time, after_key, metric, limit
    )
