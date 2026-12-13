"""Rules for usage totals. No HTTP and no SQL here."""

from datetime import UTC, datetime, timedelta

from tenant_usage.core import db
from tenant_usage.core.config import settings
from tenant_usage.core.errors import InvalidRequest
from tenant_usage.usage import repository
from tenant_usage.usage.schemas import Granularity, UsageResponse, UsageRow


def floor_hour(t: datetime) -> datetime:
    return t.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def ceil_hour(t: datetime) -> datetime:
    floor = floor_hour(t)
    return floor if floor == t else floor + timedelta(hours=1)


def resolve_window(
    from_: datetime | None, to: datetime | None, now: datetime
) -> tuple[datetime, datetime]:
    """Fills in the defaults (start of this month to now), widens to whole hours
    and checks the range."""
    if from_ is None:
        from_ = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if to is None:
        to = now
    if from_.tzinfo is None or to.tzinfo is None:
        raise InvalidRequest("from and to need a timezone, e.g. 2026-12-01T00:00:00Z")
    start, end = floor_hour(from_), ceil_hour(to)
    if end <= start:
        raise InvalidRequest("to must be after from")
    if end - start > timedelta(days=settings.max_usage_range_days):
        raise InvalidRequest(f"the range can be at most {settings.max_usage_range_days} days")
    return start, end


async def get_usage(
    tenant_id: int,
    from_: datetime | None,
    to: datetime | None,
    granularity: Granularity,
    metric: str | None,
    now: datetime,
) -> UsageResponse:
    start, end = resolve_window(from_, to, now)
    # Repeatable read: the bookmark and the totals come from the same moment.
    async with db.tenant_tx(tenant_id, isolation="repeatable_read") as conn:
        watermark = await repository.fetch_watermark(conn)
        rows = await repository.fetch_usage(
            conn, tenant_id, start, end, metric, watermark, granularity
        )
    return UsageResponse(
        from_=start, to=end, granularity=granularity,
        rows=[UsageRow(**dict(r)) for r in rows],
    )
