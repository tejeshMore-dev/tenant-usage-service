"""Worker: keeps the hourly totals (usage_hourly) up to date.

    python -m tenant_usage.worker   (Docker Compose runs it as the "worker" service)

Every 2 seconds it runs one round (see rollup.py). Once an hour it also creates
future monthly partitions (see partitions.py).
"""

import asyncio
import time

import asyncpg

from tenant_usage.core.config import settings
from tenant_usage.core.db import connect_with_retry
from tenant_usage.worker.partitions import ensure_partitions
from tenant_usage.worker.rollup import rollup_once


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
