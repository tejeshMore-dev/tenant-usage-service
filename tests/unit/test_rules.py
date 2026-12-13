"""Unit tests for the rules in the service layer. No database or API needed:

    uv run pytest tests/unit
"""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from tenant_usage.core.errors import InvalidRequest
from tenant_usage.events import service as events
from tenant_usage.events.schemas import EventIn
from tenant_usage.usage import service as usage

NOW = datetime(2026, 12, 13, 10, 30, tzinfo=UTC)


# --------------------------------------------------------------------------- hours


def test_floor_and_ceil_hour():
    t = datetime(2026, 12, 13, 10, 15, 30, tzinfo=UTC)
    assert usage.floor_hour(t) == datetime(2026, 12, 13, 10, tzinfo=UTC)
    assert usage.ceil_hour(t) == datetime(2026, 12, 13, 11, tzinfo=UTC)
    on_the_hour = datetime(2026, 12, 13, 10, tzinfo=UTC)
    assert usage.ceil_hour(on_the_hour) == on_the_hour


def test_floor_hour_converts_to_utc():
    ist = timezone(timedelta(hours=5, minutes=30))  # India time, UTC+5:30
    t = datetime(2026, 12, 13, 16, 0, tzinfo=ist)   # = 10:30 UTC
    assert usage.floor_hour(t) == datetime(2026, 12, 13, 10, tzinfo=UTC)


# --------------------------------------------------------------------------- usage window


def test_usage_window_defaults_to_this_month():
    start, end = usage.resolve_window(None, None, NOW)
    assert start == datetime(2026, 12, 1, tzinfo=UTC)
    assert end == datetime(2026, 12, 13, 11, tzinfo=UTC)


@pytest.mark.parametrize(
    "from_, to, message",
    [
        (datetime(2026, 12, 1), NOW, "timezone"),
        (NOW, NOW - timedelta(hours=2), "after"),
        (NOW - timedelta(days=500), NOW, "at most"),
    ],
)
def test_usage_window_rejects(from_, to, message):
    with pytest.raises(InvalidRequest, match=message):
        usage.resolve_window(from_, to, NOW)


# --------------------------------------------------------------------------- events window


def test_events_window_defaults_to_last_24_hours():
    assert events.resolve_window(None, None, NOW) == (NOW - timedelta(hours=24), NOW)


@pytest.mark.parametrize(
    "from_, to, message",
    [
        (NOW, NOW, "after"),
        (NOW - timedelta(days=40), NOW, "at most"),
        (datetime(2026, 12, 1), NOW, "timezone"),
    ],
)
def test_events_window_rejects(from_, to, message):
    with pytest.raises(InvalidRequest, match=message):
        events.resolve_window(from_, to, NOW)


# --------------------------------------------------------------------------- event times


def _event(at: datetime) -> EventIn:
    return EventIn(idempotency_key="k", metric="llm_tokens", quantity=1, occurred_at=at)


def test_event_times_accepts_recent_and_slightly_future():
    events.check_event_times([_event(NOW - timedelta(days=29)), _event(NOW + timedelta(seconds=60))], NOW)


def test_event_times_names_the_bad_event():
    batch = [_event(NOW), _event(NOW - timedelta(days=31))]
    with pytest.raises(InvalidRequest, match=r"events\[1\]"):
        events.check_event_times(batch, NOW)
    with pytest.raises(InvalidRequest):
        events.check_event_times([_event(NOW + timedelta(hours=1))], NOW)


# --------------------------------------------------------------------------- cursor


def test_cursor_round_trip():
    at = datetime(2026, 12, 13, 10, 0, 0, 123456, tzinfo=UTC)
    cursor = events.encode_cursor(at, "key/with=odd chars")
    assert "=" not in cursor  # padding is stripped, so it is safe in a URL
    assert events.decode_cursor(cursor) == (at, "key/with=odd chars")


@pytest.mark.parametrize("bad", ["junk", "", events.encode_cursor(datetime(2026, 1, 1), "k")])
def test_bad_cursor_is_rejected(bad):
    # The last one has no timezone.
    with pytest.raises(InvalidRequest, match="invalid cursor"):
        events.decode_cursor(bad)
