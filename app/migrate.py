"""Applies db/migrations/*.sql in name order, each once, inside a transaction.

Run with: python -m app.migrate  (Docker Compose runs it before the API starts).
"""

import asyncio
import pathlib
import time

import asyncpg

from app.config import settings

MIGRATIONS = pathlib.Path(__file__).resolve().parent.parent / "db" / "migrations"


async def connect_with_retry(dsn: str, attempts: int = 30) -> asyncpg.Connection:
    """The database may still be starting up, so try for up to ~30 seconds."""
    for i in range(attempts):
        try:
            return await asyncpg.connect(dsn)
        except (OSError, asyncpg.CannotConnectNowError):
            if i == attempts - 1:
                raise
            await asyncio.sleep(1)
    raise RuntimeError("unreachable")


async def main() -> None:
    conn = await connect_with_retry(settings.owner_database_url)
    try:
        # Only one migrator at a time, even if several containers start together.
        await conn.execute("SELECT pg_advisory_lock(7001)")

        # The restricted user the API connects as (see 002_app_role_and_rls.sql).
        # CREATE/ALTER ROLE can't take a bind parameter, so quote the password safely.
        password = await conn.fetchval("SELECT quote_literal($1)", settings.app_db_password)
        if await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname = 'usage_app'"):
            await conn.execute(f"ALTER ROLE usage_app PASSWORD {password}")
        else:
            await conn.execute(f"CREATE ROLE usage_app LOGIN PASSWORD {password}")
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {r["name"] for r in await conn.fetch("SELECT name FROM schema_migrations")}
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name in done:
                continue
            started = time.perf_counter()
            # All or nothing: a failed migration leaves no half-made tables behind.
            async with conn.transaction():
                await conn.execute(path.read_text(encoding="utf-8"))
                await conn.execute("INSERT INTO schema_migrations (name) VALUES ($1)", path.name)
            print(f"applied {path.name} in {time.perf_counter() - started:.2f}s", flush=True)
        print("migrations up to date", flush=True)
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
