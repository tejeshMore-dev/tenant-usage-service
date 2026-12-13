"""Creates future monthly partitions of usage_events before they are needed."""

import asyncpg


async def ensure_partitions(conn: asyncpg.Connection) -> None:
    created = await conn.fetchval(
        "SELECT ensure_usage_partitions(now() - interval '1 month', now() + interval '2 months')"
    )
    if created:
        print(f"created {created} partition(s)", flush=True)
