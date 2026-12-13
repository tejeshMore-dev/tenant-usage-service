"""Loads a realistic dataset: SEED_EVENTS events (default 50M) over SEED_TENANTS tenants.

    docker compose run --rm seed

What makes it realistic:
  * Tenant sizes follow a long tail (chance of tenant k is about 1/k): tenant 1
    has ~9% of all events, most tenants have a few thousand. Real SaaS customer
    bases look like this: a few big customers, many small ones.
  * Five metrics a voice-AI product would bill on, each with its own quantity shape.
  * 90 days of history, busier towards today (a growing product).
  * Random UUID idempotency keys, like real clients send.
  * received_at is 0-3 seconds after occurred_at, like a live client.

It replaces all existing data and rebuilds the hourly totals. Run it on an idle
stack: API writes fail while the primary key is being rebuilt, and the worker
waits until the seed ends.

Each tenant's API key is "tk_seed_<id>" (development only; the load test uses them).
"""

import asyncio
import os
import time
from datetime import UTC, datetime

import asyncpg

from tenant_usage.core.config import settings
from tenant_usage.core.db import connect_with_retry

EVENTS = int(os.environ.get("SEED_EVENTS", 50_000_000))
TENANTS = int(os.environ.get("SEED_TENANTS", 2000))
CHUNK = int(os.environ.get("SEED_CHUNK", 1_000_000))
PARALLEL = int(os.environ.get("SEED_PARALLEL", 4))

# Generates rows inside Postgres with generate_series, so nothing travels over
# the network. $1-$2 is the chunk's row range, $3 the tenant count, $4 "now".
INSERT_CHUNK = """
INSERT INTO usage_events (tenant_id, occurred_at, received_at, quantity, metric, idempotency_key)
SELECT
    tenant_id,
    occurred_at,
    occurred_at + r_delay * interval '3 seconds',
    CASE metric
        WHEN 'api_requests' THEN 1
        WHEN 'llm_tokens'   THEN 50 + floor(r_qty * 4000)::bigint
        WHEN 'call_seconds' THEN 1 + floor(-ln(1 - r_qty) * 90)::bigint
        WHEN 'stt_seconds'  THEN 1 + floor(-ln(1 - r_qty) * 60)::bigint
        ELSE                     20 + floor(r_qty * 1500)::bigint
    END,
    metric,
    gen_random_uuid()::text
FROM (
    SELECT
        -- floor(e^(U * ln(N+1))) picks tenant k with chance ~ 1/k.
        LEAST($3::int, floor(exp(random() * ln($3::int + 1))))::bigint AS tenant_id,
        CASE WHEN r_metric < 0.40 THEN 'api_requests'
             WHEN r_metric < 0.65 THEN 'llm_tokens'
             WHEN r_metric < 0.85 THEN 'call_seconds'
             WHEN r_metric < 0.93 THEN 'stt_seconds'
             ELSE 'tts_characters' END AS metric,
        -- 1 - sqrt(U) leans towards 0, so recent days get more events.
        $4::timestamptz - (1 - sqrt(random())) * interval '90 days' AS occurred_at,
        random() AS r_qty, random() AS r_delay
    FROM (SELECT random() AS r_metric FROM generate_series($1::bigint, $2::bigint)) s
) t
"""

INDEXES = [
    ("primary key", "ALTER TABLE usage_events ADD CONSTRAINT usage_events_pkey "
                    "PRIMARY KEY (tenant_id, occurred_at, idempotency_key)"),
    ("(tenant_id, received_at) index",
     "CREATE INDEX usage_events_tenant_received_idx ON usage_events (tenant_id, received_at)"),
    ("received_at index", "CREATE INDEX usage_events_received_idx ON usage_events (received_at)"),
]


def log(msg: str) -> None:
    print(f"[{datetime.now(UTC):%H:%M:%S}] {msg}", flush=True)


async def main() -> None:
    dsn = settings.owner_database_url
    conn = await connect_with_retry(dsn)
    # Held for the whole seed: the worker waits on this row instead of adding
    # half-loaded data. The hourly totals are rebuilt in this same transaction.
    lock = await connect_with_retry(dsn)
    lock_tx = lock.transaction()
    await lock_tx.start()
    await lock.execute("SELECT 1 FROM rollup_state FOR UPDATE")
    started = time.perf_counter()
    log(f"seeding {EVENTS:,} events for {TENANTS:,} tenants ({PARALLEL} parallel loaders)")

    await conn.execute("TRUNCATE usage_events, usage_hourly, tenants RESTART IDENTITY")
    await conn.execute(
        "INSERT INTO tenants (name, api_key_hash) "
        "SELECT 'tenant-' || g, sha256(convert_to('tk_seed_' || g, 'UTF8')) "
        "FROM generate_series(1, $1) g",
        TENANTS,
    )
    # Loading into a table without its indexes and building them once at the end
    # is several times faster than updating them row by row.
    # IF EXISTS: a previous seed that was stopped half-way may have left them dropped.
    await conn.execute("ALTER TABLE usage_events DROP CONSTRAINT IF EXISTS usage_events_pkey")
    await conn.execute(
        "DROP INDEX IF EXISTS usage_events_tenant_received_idx, usage_events_received_idx"
    )

    now = datetime.now(UTC)
    chunks = [(lo, min(lo + CHUNK - 1, EVENTS)) for lo in range(1, EVENTS + 1, CHUNK)]
    loaded = 0
    load_started = time.perf_counter()
    # synchronous_commit off: don't wait for each chunk to reach disk. Safe for a
    # seed: a crash would only lose seed data, which we'd regenerate.
    pool = await asyncpg.create_pool(
        dsn, min_size=PARALLEL, max_size=PARALLEL,
        server_settings={"synchronous_commit": "off"},
    )
    limit = asyncio.Semaphore(PARALLEL)

    async def load(lo: int, hi: int) -> None:
        nonlocal loaded
        async with limit, pool.acquire() as c:
            await c.execute(INSERT_CHUNK, lo, hi, TENANTS, now, timeout=None)
        loaded += hi - lo + 1
        rate = loaded / (time.perf_counter() - load_started)
        log(f"  {loaded:>12,} / {EVENTS:,} rows  ({rate:,.0f} rows/s)")

    await asyncio.gather(*(load(lo, hi) for lo, hi in chunks))
    await pool.close()
    log(f"rows loaded in {time.perf_counter() - load_started:.0f}s")

    await conn.execute("SET maintenance_work_mem = '512MB'")
    for name, sql in INDEXES:
        t = time.perf_counter()
        await conn.execute(sql, timeout=None)
        log(f"built {name} in {time.perf_counter() - t:.0f}s")

    t = time.perf_counter()
    await lock.execute("SET LOCAL work_mem = '256MB'")
    await lock.execute(
        "INSERT INTO usage_hourly (tenant_id, hour, metric, quantity_sum, event_count) "
        "SELECT tenant_id, date_trunc('hour', occurred_at, 'UTC'), metric, sum(quantity), count(*) "
        "FROM usage_events GROUP BY 1, 2, 3",
        timeout=None,
    )
    # Every seeded event is now in the totals: put the bookmark just after the last one.
    await lock.execute(
        "UPDATE rollup_state SET watermark = greatest(now(), "
        "(SELECT max(received_at) FROM usage_events) + interval '1 microsecond')"
    )
    await lock_tx.commit()
    hourly = await conn.fetchval("SELECT count(*) FROM usage_hourly")
    log(f"built {hourly:,} hourly total rows in {time.perf_counter() - t:.0f}s")

    t = time.perf_counter()
    # Fresh statistics for the query planner, and the visibility map that lets
    # reads answer from the index alone (index-only scans).
    await conn.execute("VACUUM (ANALYZE) usage_events", timeout=None)
    await conn.execute("VACUUM (ANALYZE) usage_hourly", timeout=None)
    log(f"vacuum + analyze in {time.perf_counter() - t:.0f}s")

    size = await conn.fetchval("SELECT pg_size_pretty(pg_database_size(current_database()))")
    log(f"done in {time.perf_counter() - started:.0f}s, database size {size}")
    await lock.close()
    await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
