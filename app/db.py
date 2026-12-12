import asyncpg

from app.config import settings

_pool: asyncpg.Pool | None = None


async def open_pool() -> None:
    """Open a pool: a few database connections kept open and reused across requests."""
    global _pool
    _pool = await asyncpg.create_pool(
        settings.database_url,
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
