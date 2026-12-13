"""Builds the FastAPI app: opens the database pool, adds error handlers and routes.

Run with: uvicorn tenant_usage.main:app
Each feature (events, usage, health) keeps its own routes in its own folder.
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from tenant_usage.core import db
from tenant_usage.core.errors import register_error_handlers
from tenant_usage.events.router import router as events_router
from tenant_usage.health.router import router as health_router
from tenant_usage.usage.router import router as usage_router


@asynccontextmanager
async def lifespan(_: FastAPI):
    await db.open_pool()
    yield
    await db.close_pool()


app = FastAPI(title="Tenant usage service", lifespan=lifespan)
register_error_handlers(app)

app.include_router(health_router)
app.include_router(events_router, prefix="/v1")
app.include_router(usage_router, prefix="/v1")
