"""One round of the hourly totals (usage_hourly) update.

In one all-or-nothing transaction:
  1. Read the bookmark (rollup_state.watermark). The window runs from the
     bookmark to "now - 10 s".
  2. Group the events received in that window by tenant, metric and the hour
     they happened in.
  3. Add those sums to usage_hourly, creating rows that don't exist yet.
  4. Move the bookmark to the end of the window.

Why 10 s behind: an event's received_at is the start time of the transaction
that saved it, and that transaction may commit a moment later. API transactions
are capped at 5 s (003_time_limits.sql), so after 10 s no event can still appear
with a received_at inside the window.

If the worker crashes, nothing is half-applied, and the next run redoes the window.
"""

from datetime import timedelta

import asyncpg

from tenant_usage.core.config import settings

ADD_WINDOW = """
INSERT INTO usage_hourly (tenant_id, hour, metric, quantity_sum, event_count)
SELECT tenant_id, date_trunc('hour', occurred_at, 'UTC'), metric, sum(quantity), count(*)
FROM usage_events
WHERE received_at >= $1 AND received_at < $2
GROUP BY 1, 2, 3
ON CONFLICT (tenant_id, hour, metric) DO UPDATE
SET quantity_sum = usage_hourly.quantity_sum + EXCLUDED.quantity_sum,
    event_count  = usage_hourly.event_count  + EXCLUDED.event_count
"""


async def rollup_once(conn: asyncpg.Connection) -> tuple[int, float]:
    """One round. Returns (hourly rows touched, seconds the bookmark is behind now)."""
    async with conn.transaction():
        # FOR UPDATE: a second worker (or the seed) makes this wait, so a window
        # is never added twice.
        row = await conn.fetchrow(
            "SELECT watermark, now() - make_interval(secs => $1) AS target, now() AS now "
            "FROM rollup_state FOR UPDATE",
            settings.rollup_lag_seconds,
        )
        start, target, now = row["watermark"], row["target"], row["now"]
        if start >= target:
            return 0, (now - start).total_seconds()
        # Cap one round's work when catching up after downtime.
        end = min(target, start + timedelta(seconds=settings.rollup_max_window_seconds))
        status = await conn.execute(ADD_WINDOW, start, end)
        await conn.execute("UPDATE rollup_state SET watermark = $1", end)
        return int(status.rsplit(" ", 1)[1]), (now - end).total_seconds()
