"""HTTP endpoints for events: POST /v1/events and GET /v1/events."""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query

from tenant_usage.core.ratelimit import limit_reads, limit_writes
from tenant_usage.core.security import Tenant
from tenant_usage.events import service
from tenant_usage.events.schemas import EventBatch, EventPage, IngestResult

router = APIRouter()


@router.post("/events")
async def record_events(
    batch: EventBatch, tenant: Tenant = Depends(limit_writes)
) -> IngestResult:
    """Record 1 to 1,000 usage events. If any event breaks a rule, nothing is saved."""
    return await service.record_events(tenant.id, batch.events, datetime.now(UTC))


@router.get("/events")
async def list_events(
    tenant: Tenant = Depends(limit_reads),
    from_: datetime | None = Query(None, alias="from", description="Start (inclusive). Default: 24 hours ago."),
    to: datetime | None = Query(None, description="End (exclusive). Default: now."),
    metric: str | None = Query(None, description="Only this metric. Default: all metrics."),
    limit: int = Query(100, ge=1, le=1000),
    cursor: str | None = Query(None, description="next_cursor from the previous page."),
) -> EventPage:
    """Raw events, oldest first, one page at a time."""
    return await service.list_events(
        tenant.id, from_, to, metric, limit, cursor, datetime.now(UTC)
    )
