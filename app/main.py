import base64
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import asyncpg
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app import db
from app.auth import Tenant
from app.config import settings
from app.ratelimit import limit_reads, limit_writes
from app.schemas import (
    EventBatch,
    EventOut,
    EventPage,
    Granularity,
    IngestResult,
    UsageResponse,
    UsageRow,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await db.open_pool()
    yield
    await db.close_pool()


app = FastAPI(title="Tenant usage service", lifespan=lifespan)


# Errors that mean "the database is overloaded right now", not "the request is wrong".
# The client gets 503 with Retry-After instead of a 500.
#   QueryCanceledError       a query hit statement_timeout (003_time_limits.sql)
#   TransactionTimeoutError  a transaction hit transaction_timeout; Postgres then
#   PostgresConnectionError  closes the connection, so the next call on it fails
#   InterfaceError           ... with one of these
#   InternalClientError
#   TimeoutError             the client-side command timeout ran out first
OVERLOAD_ERRORS = (
    asyncpg.QueryCanceledError,
    asyncpg.TransactionTimeoutError,
    asyncpg.PostgresConnectionError,
    asyncpg.InterfaceError,
    asyncpg.InternalClientError,
    TimeoutError,
)


async def database_overloaded(_: Request, __: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=503, content={"detail": "database busy, try again"},
        headers={"Retry-After": "1"},
    )


for _error in OVERLOAD_ERRORS:
    app.add_exception_handler(_error, database_overloaded)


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
    batch: EventBatch, tenant: Tenant = Depends(limit_writes)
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
    async with db.tenant_tx(tenant.id) as conn:
        status = await conn.execute(
            INSERT_EVENTS,
            tenant.id,
            [e.occurred_at for e in events],
            [e.idempotency_key for e in events],
            [e.metric for e in events],
            [e.quantity for e in events],
        )
    accepted = int(status.rsplit(" ", 1)[1])  # Postgres replies "INSERT 0 <rows saved>"
    return IngestResult(accepted=accepted, duplicates=len(events) - accepted)


# --------------------------------------------------------------------------- usage totals


def _floor_hour(t: datetime) -> datetime:
    return t.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def _ceil_hour(t: datetime) -> datetime:
    floor = _floor_hour(t)
    return floor if floor == t else floor + timedelta(hours=1)


def _usage_sql(granularity: Granularity) -> str:
    """Usage totals = hourly totals + events the worker hasn't added yet.

    usage_hourly holds every event received before the bookmark
    (rollup_state.watermark, passed in as $5); the raw part adds only events
    received since, a few seconds' worth. The bookmark is read first, in the same
    repeatable-read transaction, so both reads see the same moment: the worker
    moves events and the bookmark in one transaction, so each event is counted
    exactly once. Passing the bookmark as a value (rather than a subquery) lets
    Postgres see it's recent and use the (tenant_id, received_at) index.

    granularity comes from a fixed list (the Granularity enum), so putting it in
    the SQL text is safe. Everything the client sends goes in as a parameter.
    """
    if granularity is Granularity.total:
        bucket = "NULL::timestamptz"
    else:
        bucket = f"date_trunc('{granularity.value}', ts, 'UTC')"
    return f"""
    WITH parts AS (
        SELECT metric, hour AS ts, quantity_sum AS quantity, event_count
        FROM usage_hourly
        WHERE tenant_id = $1 AND hour >= $2 AND hour < $3
          AND ($4::text IS NULL OR metric = $4)
        UNION ALL
        SELECT metric, occurred_at, quantity, 1
        FROM usage_events
        WHERE tenant_id = $1
          AND received_at >= $5
          AND occurred_at >= $2 AND occurred_at < $3
          AND ($4::text IS NULL OR metric = $4)
    )
    SELECT {bucket} AS bucket, metric, sum(quantity)::bigint AS quantity,
           sum(event_count)::bigint AS event_count
    FROM parts
    GROUP BY 1, 2
    ORDER BY 1 NULLS FIRST, 2
    """


@app.get("/v1/usage", response_model_by_alias=True)
async def usage(
    tenant: Tenant = Depends(limit_reads),
    from_: datetime | None = Query(
        None, alias="from",
        description="Start (inclusive), rounded down to the hour. Default: start of this month (UTC).",
    ),
    to: datetime | None = Query(
        None, description="End (exclusive), rounded up to the hour. Default: now."
    ),
    granularity: Granularity = Granularity.day,
    metric: str | None = Query(None, description="Only this metric. Default: all metrics."),
) -> UsageResponse:
    """Usage totals per metric, by hour, day or month, or one total."""
    now = datetime.now(UTC)
    if from_ is None:
        from_ = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if to is None:
        to = now
    if from_.tzinfo is None or to.tzinfo is None:
        raise HTTPException(422, "from and to need a timezone, e.g. 2026-12-01T00:00:00Z")
    start, end = _floor_hour(from_), _ceil_hour(to)
    if end <= start:
        raise HTTPException(422, "to must be after from")
    if end - start > timedelta(days=settings.max_usage_range_days):
        raise HTTPException(422, f"the range can be at most {settings.max_usage_range_days} days")

    async with db.tenant_tx(tenant.id, isolation="repeatable_read") as conn:
        watermark = await conn.fetchval("SELECT watermark FROM rollup_state")
        rows = await conn.fetch(
            _usage_sql(granularity), tenant.id, start, end, metric, watermark
        )
    return UsageResponse(
        from_=start, to=end, granularity=granularity,
        rows=[UsageRow(**dict(r)) for r in rows],
    )


# --------------------------------------------------------------------------- raw events

# Keyset paging: each page continues right after the last (occurred_at, key) of the
# previous one. That is one jump in the primary key index, however deep the page,
# unlike OFFSET, which would re-read every earlier row.
LIST_EVENTS = """
SELECT idempotency_key, metric, quantity, occurred_at, received_at
FROM usage_events
WHERE tenant_id = $1 AND occurred_at >= $2 AND occurred_at < $3
  AND (occurred_at, idempotency_key) > ($4, $5)
  AND ($6::text IS NULL OR metric = $6)
ORDER BY occurred_at, idempotency_key
LIMIT $7
"""


def _encode_cursor(occurred_at: datetime, key: str) -> str:
    raw = json.dumps({"t": occurred_at.isoformat(), "k": key}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        data = json.loads(raw)
        occurred_at = datetime.fromisoformat(data["t"])
        if occurred_at.tzinfo is None or not isinstance(data["k"], str):
            raise ValueError
        return occurred_at, data["k"]
    except Exception:
        raise HTTPException(422, "invalid cursor") from None


@app.get("/v1/events")
async def list_events(
    tenant: Tenant = Depends(limit_reads),
    from_: datetime | None = Query(None, alias="from", description="Start (inclusive). Default: 24 hours ago."),
    to: datetime | None = Query(None, description="End (exclusive). Default: now."),
    metric: str | None = Query(None, description="Only this metric. Default: all metrics."),
    limit: int = Query(100, ge=1, le=1000),
    cursor: str | None = Query(None, description="next_cursor from the previous page."),
) -> EventPage:
    """Raw events, oldest first, one page at a time."""
    now = datetime.now(UTC)
    if to is None:
        to = now
    if from_ is None:
        from_ = to - timedelta(hours=24)
    if from_.tzinfo is None or to.tzinfo is None:
        raise HTTPException(422, "from and to need a timezone, e.g. 2026-12-01T00:00:00Z")
    if to <= from_:
        raise HTTPException(422, "to must be after from")
    if to - from_ > timedelta(days=settings.max_events_range_days):
        raise HTTPException(422, f"the range can be at most {settings.max_events_range_days} days")

    # No cursor: start before the first event at from_ (keys are never empty).
    after_time, after_key = _decode_cursor(cursor) if cursor else (from_, "")
    # Ask for one extra row: if it comes back, there is another page.
    async with db.tenant_tx(tenant.id) as conn:
        rows = await conn.fetch(
            LIST_EVENTS, tenant.id, from_, to, after_time, after_key, metric, limit + 1
        )
    page = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        last = page[-1]
        next_cursor = _encode_cursor(last["occurred_at"], last["idempotency_key"])
    return EventPage(events=[EventOut(**dict(r)) for r in page], next_cursor=next_cursor)
