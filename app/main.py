from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from fastapi import Depends, FastAPI, HTTPException

from app import db
from app.auth import Tenant, current_tenant
from app.config import settings
from app.schemas import EventBatch, IngestResult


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


# --------------------------------------------------------------------------- write

# The whole batch is saved by one statement: the events travel as arrays and
# unnest() turns them back into rows. One round trip, however big the batch.
# ON CONFLICT DO NOTHING skips events whose (tenant, occurred_at, key) is already
# saved, which is what makes retries safe.
INSERT_EVENTS = """
INSERT INTO usage_events (tenant_id, occurred_at, idempotency_key, metric, quantity)
SELECT $1, e.occurred_at, e.key, e.metric, e.quantity
FROM unnest($2::timestamptz[], $3::text[], $4::text[], $5::bigint[])
     AS e(occurred_at, key, metric, quantity)
ON CONFLICT DO NOTHING
"""


@app.post("/v1/events")
async def record_events(
    batch: EventBatch, tenant: Tenant = Depends(current_tenant)
) -> IngestResult:
    """Record 1 to 1,000 usage events. If any event breaks a rule, nothing is saved."""
    now = datetime.now(UTC)
    oldest = now - timedelta(days=settings.max_event_age_days)
    newest = now + timedelta(seconds=settings.max_event_future_seconds)
    for i, event in enumerate(batch.events):
        if not oldest <= event.occurred_at <= newest:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"events[{i}].occurred_at must be within the last "
                    f"{settings.max_event_age_days} days and at most "
                    f"{settings.max_event_future_seconds} seconds in the future"
                ),
            )

    # Every request writes its rows in the same order. Two batches that share
    # events then never wait on each other in opposite orders (a deadlock).
    events = sorted(batch.events, key=lambda e: (e.occurred_at, e.idempotency_key))
    status = await db.pool().execute(
        INSERT_EVENTS,
        tenant.id,
        [e.occurred_at for e in events],
        [e.idempotency_key for e in events],
        [e.metric for e in events],
        [e.quantity for e in events],
    )
    accepted = int(status.rsplit(" ", 1)[1])  # Postgres replies "INSERT 0 <rows saved>"
    return IngestResult(accepted=accepted, duplicates=len(events) - accepted)
