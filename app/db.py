import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg
from fastapi import HTTPException

from app.config import settings

_pool: asyncpg.Pool | None = None


async def open_pool() -> None:
    """Open a pool: a few database connections kept open and reused across requests."""
    global _pool
    _pool = await asyncpg.create_pool(
        settings.app_database_url,
        min_size=settings.db_pool_min,
        max_size=settings.db_pool_max,
        command_timeout=10,
    )


async def close_pool() -> None:
    if _pool is not None:
        await _pool.close()


def pool() -> asyncpg.Pool:
    assert _pool is not None, "pool not opened"
    return _pool


@asynccontextmanager
async def tenant_tx(
    tenant_id: int, isolation: str = "read_committed"
) -> AsyncIterator[asyncpg.Connection]:
    """A transaction that runs as one tenant.

    Row-level security then limits every query in it to that tenant's rows.
    set_config(..., true) lasts only until the transaction ends.
    isolation="repeatable_read" makes every statement in the transaction see the
    same snapshot of the data.
    """
    try:
        conn = await pool().acquire(timeout=settings.db_acquire_timeout_seconds)
    except asyncio.TimeoutError:
        raise HTTPException(503, "database busy, try again", headers={"Retry-After": "1"}) from None
    try:
        async with conn.transaction(isolation=isolation, readonly=isolation != "read_committed"):
            await conn.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant_id))
            yield conn
    finally:
        await pool().release(conn)
