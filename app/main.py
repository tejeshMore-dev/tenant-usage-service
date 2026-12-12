from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

from app import db


@asynccontextmanager
async def lifespan(_: FastAPI):
    await db.open_pool()
    yield
    await db.close_pool()


app = FastAPI(title="Tenant usage service", lifespan=lifespan)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    """Says the API is up and can reach the database."""
    try:
        await db.pool().fetchval("SELECT 1")
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unreachable") from exc
    return {"status": "ok"}
