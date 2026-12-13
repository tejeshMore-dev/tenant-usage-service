"""HTTP endpoint for usage totals: GET /v1/usage."""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query

from tenant_usage.core.ratelimit import limit_reads
from tenant_usage.core.security import Tenant
from tenant_usage.usage import service
from tenant_usage.usage.schemas import Granularity, UsageResponse

router = APIRouter()


@router.get("/usage", response_model_by_alias=True)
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
    return await service.get_usage(
        tenant.id, from_, to, granularity, metric, datetime.now(UTC)
    )
