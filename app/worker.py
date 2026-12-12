"""Worker: keeps the hourly totals (usage_hourly) up to date.

    python -m app.worker   (Docker Compose runs it as the "worker" service)

Every 2 seconds, in one all-or-nothing transaction:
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
It also creates future monthly partitions once an hour.
"""

import asyncio
import time
from datetime import timedelta

import asyncpg

from app.config import settings
from app.migrate import connect_with_retry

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


async def ensure_partitions(conn: asyncpg.Connection) -> None:
    created = await conn.fetchval(
        "SELECT ensure_usage_partitions(now() - interval '1 month', now() + interval '2 months')"
    )
    if created:
        print(f"created {created} partition(s)", flush=True)


async def main() -> None:
    conn = await connect_with_retry(settings.owner_database_url)
    last_partition_check = 0.0
    print("worker started", flush=True)
    while True:
        started = time.perf_counter()
        try:
            if started - last_partition_check > 3600:
                await ensure_partitions(conn)
                last_partition_check = started
            rows, behind = await rollup_once(conn)
            if rows:
                took_ms = (time.perf_counter() - started) * 1000
                print(f"added {rows} hourly rows in {took_ms:.0f} ms, {behind:.1f}s behind", flush=True)
            # Still catching up: go again straight away.
            if behind > settings.rollup_lag_seconds + settings.rollup_max_window_seconds:
                continue
        except (asyncpg.PostgresError, OSError) as exc:
            print(f"worker error: {exc!r}", flush=True)
            if conn.is_closed():
                conn = await connect_with_retry(settings.owner_database_url)
        await asyncio.sleep(settings.rollup_interval_seconds)


if __name__ == "__main__":
    asyncio.run(main())
