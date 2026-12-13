"""Integration tests. They run against the live stack:

    docker compose up -d --build
    uv run pytest tests/integration

Each test makes its own tenants straight in the database (there's no API for
that), so tests don't share data or rate-limit buckets.
"""

import asyncio
import hashlib
import os
import secrets
import time
from datetime import UTC, datetime, timedelta

import asyncpg
import httpx
import pytest

BASE = os.environ.get("API_URL", "http://localhost:8000")
OWNER_DSN = os.environ.get("OWNER_DSN", "postgresql://postgres:postgres@localhost:5432/usage")
APP_DSN = os.environ.get("APP_DSN", "postgresql://usage_app:usage_app@localhost:5432/usage")


@pytest.fixture(scope="session")
def client():
    with httpx.Client(base_url=BASE, timeout=10) as c:
        yield c


def run_sql(dsn: str, sql: str, *args):
    async def go():
        conn = await asyncpg.connect(dsn)
        try:
            return await conn.fetch(sql, *args)
        finally:
            await conn.close()
    return asyncio.run(go())


def new_tenant() -> tuple[int, dict]:
    """Adds a tenant with a fresh API key. Returns its id and auth headers."""
    key = "tk_test_" + secrets.token_urlsafe(16)
    rows = run_sql(
        OWNER_DSN,
        "INSERT INTO tenants (name, api_key_hash) VALUES ($1, $2) RETURNING id",
        "test-" + key[-6:], hashlib.sha256(key.encode()).digest(),
    )
    return rows[0]["id"], {"Authorization": f"Bearer {key}"}


def event(key: str, quantity: int, metric: str = "llm_tokens", at: datetime | None = None) -> dict:
    at = at or datetime.now(UTC) - timedelta(minutes=1)
    return {"idempotency_key": key, "metric": metric, "quantity": quantity, "occurred_at": at.isoformat()}


def usage(client, headers, **params) -> list[dict]:
    r = client.get("/v1/usage", params=params, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["rows"]


def totals(client, headers) -> dict[str, tuple[int, int]]:
    """{metric: (quantity, event_count)} over the last 30 days."""
    since = (datetime.now(UTC) - timedelta(days=30)).isoformat()
    rows = usage(client, headers, granularity="total", **{"from": since})
    return {r["metric"]: (r["quantity"], r["event_count"]) for r in rows}


def test_requires_api_key(client):
    assert client.get("/v1/usage").status_code == 401
    assert client.get("/v1/events", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.post("/v1/events", json={"events": [event("k", 1)]}).status_code == 401


def test_record_and_retry_counts_once(client):
    _, h = new_tenant()
    batch = {"events": [event("k1", 10), event("k2", 5), event("k2", 5)]}
    assert client.post("/v1/events", json=batch, headers=h).json() == {"accepted": 2, "duplicates": 1}
    # The client retries the same batch, e.g. after a network drop.
    assert client.post("/v1/events", json=batch, headers=h).json() == {"accepted": 0, "duplicates": 3}
    assert totals(client, h) == {"llm_tokens": (15, 2)}


def test_one_bad_event_rejects_whole_batch(client):
    _, h = new_tenant()
    too_old = datetime.now(UTC) - timedelta(days=31)
    for bad in (event("b", -1), event("b", 1, metric="Bad Metric"), event("b", 1, at=too_old)):
        r = client.post("/v1/events", json={"events": [event("good", 1), bad]}, headers=h)
        assert r.status_code == 422, r.text
    r = client.post("/v1/events", json={"events": [event("n", 1) | {"occurred_at": "2026-12-01T10:00:00"}]}, headers=h)
    assert r.status_code == 422  # no timezone
    assert totals(client, h) == {}


def test_tenants_cannot_see_each_other(client):
    _, a = new_tenant()
    _, b = new_tenant()
    at = datetime.now(UTC) - timedelta(minutes=5)
    client.post("/v1/events", json={"events": [event("same-key", 7, "api_requests", at)]}, headers=a)
    # The same key from another tenant is a different event.
    r = client.post("/v1/events", json={"events": [event("same-key", 100, "llm_tokens", at)]}, headers=b)
    assert r.json() == {"accepted": 1, "duplicates": 0}
    assert totals(client, a) == {"api_requests": (7, 1)}
    assert totals(client, b) == {"llm_tokens": (100, 1)}
    page = client.get("/v1/events", headers=b).json()
    assert [(e["metric"], e["quantity"]) for e in page["events"]] == [("llm_tokens", 100)]


def test_database_blocks_other_tenants_rows():
    """Row-level security, checked as the API's own database user, without the API."""
    a, _ = new_tenant()
    b, _ = new_tenant()
    run_sql(OWNER_DSN, "INSERT INTO usage_events (tenant_id, metric, quantity, occurred_at, idempotency_key) "
            "VALUES ($1, 'x', 1, now(), 'rls')", b)

    async def go():
        conn = await asyncpg.connect(APP_DSN)
        try:
            # No tenant set: nothing is visible.
            assert await conn.fetchval("SELECT count(*) FROM usage_events WHERE tenant_id = $1", b) == 0
            async with conn.transaction():
                await conn.execute("SELECT set_config('app.tenant_id', $1, true)", str(a))
                assert await conn.fetchval("SELECT count(*) FROM usage_events WHERE tenant_id = $1", b) == 0
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await conn.execute(
                        "INSERT INTO usage_events (tenant_id, metric, quantity, occurred_at, idempotency_key) "
                        "VALUES ($1, 'x', 1, now(), 'sneaky')", b)
        finally:
            await conn.close()
    asyncio.run(go())


def test_usage_buckets_and_metric_filter(client):
    _, h = new_tenant()
    hour = (datetime.now(UTC) - timedelta(days=2)).replace(minute=0, second=0, microsecond=0)
    events = [
        event("e1", 100, "llm_tokens", hour + timedelta(minutes=10)),
        event("e2", 200, "llm_tokens", hour + timedelta(minutes=50)),
        event("e3", 300, "llm_tokens", hour + timedelta(hours=1, minutes=5)),
        event("e4", 1, "api_requests", hour + timedelta(minutes=20)),
    ]
    assert client.post("/v1/events", json={"events": events}, headers=h).json()["accepted"] == 4
    window = {"from": hour.isoformat(), "to": (hour + timedelta(hours=2)).isoformat()}

    rows = usage(client, h, granularity="hour", metric="llm_tokens", **window)
    assert [(r["bucket"][11:16], r["quantity"], r["event_count"]) for r in rows] == [
        (hour.strftime("%H:%M"), 300, 2),
        ((hour + timedelta(hours=1)).strftime("%H:%M"), 300, 1),
    ]
    rows = usage(client, h, granularity="total", **window)
    assert {(r["bucket"], r["metric"], r["quantity"]) for r in rows} == {
        (None, "api_requests", 1), (None, "llm_tokens", 600),
    }
    # Day and month buckets add up to the same totals.
    for g in ("day", "month"):
        rows = usage(client, h, granularity=g, **window)
        assert sum(r["quantity"] for r in rows if r["metric"] == "llm_tokens") == 600


def test_events_paging_has_no_gaps_or_repeats(client):
    _, h = new_tenant()
    at = datetime.now(UTC) - timedelta(minutes=30)
    # Some events share a timestamp, so paging must also order by key.
    batch = [event(f"p{i:03}", i, "api_requests", at + timedelta(seconds=i // 3)) for i in range(25)]
    client.post("/v1/events", json={"events": batch}, headers=h)
    seen, cursor = [], None
    while True:
        params = {"limit": 10} | ({"cursor": cursor} if cursor else {})
        page = client.get("/v1/events", params=params, headers=h).json()
        seen += [e["idempotency_key"] for e in page["events"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == [f"p{i:03}" for i in range(25)]
    assert client.get("/v1/events", params={"cursor": "junk"}, headers=h).status_code == 422


def test_rate_limit_returns_429(client):
    _, h = new_tenant()
    codes = [client.get("/v1/usage", headers=h).status_code for _ in range(80)]
    assert codes[0] == 200
    assert 429 in codes, "80 back-to-back reads should pass the burst of 40"
    r = next(r for r in (client.get("/v1/usage", headers=h) for _ in range(20)) if r.status_code == 429)
    assert int(r.headers["Retry-After"]) >= 1


def test_totals_identical_before_and_after_worker_adds_them(client):
    """Fresh events are counted from raw rows, then from usage_hourly: same answer, no double count."""
    _, h = new_tenant()
    hour = (datetime.now(UTC) - timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
    events = [event(f"w{i}", 10 + i, "call_seconds", hour + timedelta(minutes=i)) for i in range(5)]
    client.post("/v1/events", json={"events": events}, headers=h)
    before = usage(client, h, granularity="hour", **{"from": hour.isoformat()})
    assert [(r["quantity"], r["event_count"]) for r in before] == [(60, 5)]

    # Wait until the worker's bookmark has passed these events (10 s lag + 2 s rounds).
    saved_at = run_sql(OWNER_DSN, "SELECT now() AS t")[0]["t"]
    for _ in range(60):
        if run_sql(OWNER_DSN, "SELECT watermark FROM rollup_state")[0]["watermark"] > saved_at:
            break
        time.sleep(0.5)
    else:
        pytest.fail("the worker didn't move its bookmark within 30 s; is it running?")
    assert usage(client, h, granularity="hour", **{"from": hour.isoformat()}) == before

    # A retry after the worker has added them still doesn't count twice.
    assert client.post("/v1/events", json={"events": events}, headers=h).json()["duplicates"] == 5
    assert usage(client, h, granularity="hour", **{"from": hour.isoformat()}) == before
