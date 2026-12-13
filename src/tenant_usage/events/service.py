"""Rules for recording and listing events. No HTTP and no SQL here."""

import base64
import json
from datetime import datetime, timedelta

from tenant_usage.core import db
from tenant_usage.core.config import settings
from tenant_usage.core.errors import InvalidRequest
from tenant_usage.events import repository
from tenant_usage.events.schemas import EventIn, EventOut, EventPage, IngestResult


def check_event_times(events: list[EventIn], now: datetime) -> None:
    """Every event must be recent: not older than max_event_age_days, not in the future."""
    oldest = now - timedelta(days=settings.max_event_age_days)
    newest = now + timedelta(seconds=settings.max_event_future_seconds)
    for i, event in enumerate(events):
        if not oldest <= event.occurred_at <= newest:
            raise InvalidRequest(
                f"events[{i}].occurred_at must be within the last "
                f"{settings.max_event_age_days} days and at most "
                f"{settings.max_event_future_seconds} seconds in the future"
            )


async def record_events(tenant_id: int, events: list[EventIn], now: datetime) -> IngestResult:
    """Saves a batch. If any event breaks a rule, nothing is saved."""
    check_event_times(events, now)
    # Every request writes its rows in the same order. Two batches that share
    # events then never wait on each other in opposite orders (a deadlock).
    ordered = sorted(events, key=lambda e: (e.occurred_at, e.idempotency_key))
    async with db.tenant_tx(tenant_id) as conn:
        accepted = await repository.insert_events(conn, tenant_id, ordered)
    return IngestResult(accepted=accepted, duplicates=len(ordered) - accepted)


def resolve_window(
    from_: datetime | None, to: datetime | None, now: datetime
) -> tuple[datetime, datetime]:
    """Fills in the defaults (the last 24 hours) and checks the range."""
    if to is None:
        to = now
    if from_ is None:
        from_ = to - timedelta(hours=24)
    if from_.tzinfo is None or to.tzinfo is None:
        raise InvalidRequest("from and to need a timezone, e.g. 2026-12-01T00:00:00Z")
    if to <= from_:
        raise InvalidRequest("to must be after from")
    if to - from_ > timedelta(days=settings.max_events_range_days):
        raise InvalidRequest(f"the range can be at most {settings.max_events_range_days} days")
    return from_, to


def encode_cursor(occurred_at: datetime, key: str) -> str:
    raw = json.dumps({"t": occurred_at.isoformat(), "k": key}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        data = json.loads(raw)
        occurred_at = datetime.fromisoformat(data["t"])
        if occurred_at.tzinfo is None or not isinstance(data["k"], str):
            raise ValueError
        return occurred_at, data["k"]
    except Exception:
        raise InvalidRequest("invalid cursor") from None


async def list_events(
    tenant_id: int,
    from_: datetime | None,
    to: datetime | None,
    metric: str | None,
    limit: int,
    cursor: str | None,
    now: datetime,
) -> EventPage:
    """One page of raw events, oldest first."""
    start, end = resolve_window(from_, to, now)
    # No cursor: start before the first event at start (keys are never empty).
    after_time, after_key = decode_cursor(cursor) if cursor else (start, "")
    # Ask for one extra row: if it comes back, there is another page.
    async with db.tenant_tx(tenant_id) as conn:
        rows = await repository.list_events(
            conn, tenant_id, start, end, after_time, after_key, metric, limit + 1
        )
    page = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        last = page[-1]
        next_cursor = encode_cursor(last["occurred_at"], last["idempotency_key"])
    return EventPage(events=[EventOut(**dict(r)) for r in page], next_cursor=next_cursor)
