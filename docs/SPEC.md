# Spec: Tenant usage service

The intent (why and what) is in [INTENT.md](INTENT.md). This document says exactly how.

## 1. Flow in one picture

```
customer app ──POST /v1/events──▶ API ──▶ usage_events (raw events)
                                                │
                                   worker, every 2 s, adds new events
                                                ▼
customer app ──GET /v1/usage────▶ API ──▶ usage_hourly (hourly totals)
                                          + newest few seconds of raw events
```

## 2. Data model

### `tenants`: one row per customer

| Column | Type | Notes |
|---|---|---|
| `id` | bigint, primary key | |
| `name` | text | |
| `api_key_hash` | bytea, unique | SHA-256 of the API key. The key itself is never stored. |
| `created_at` | timestamptz | |

### `usage_events`: one row per usage event (the big table)

| Column | Type | Notes |
|---|---|---|
| `tenant_id` | bigint | References `tenants` |
| `metric` | text | e.g. `llm_tokens` |
| `quantity` | bigint | 0 or more |
| `occurred_at` | timestamptz | When the usage happened (sent by the app) |
| `received_at` | timestamptz | When we saved it (set by the database) |
| `idempotency_key` | text | The app's unique id for the event |

- **Split by month** on `occurred_at` (partitioning). Each month is its own piece, so
  queries skip other months and old months can be dropped in one step.
  The worker creates partitions ahead of time.

### `usage_hourly`: running totals (added in build step 9)

| Column | Type | Notes |
|---|---|---|
| `tenant_id` | bigint | |
| `hour` | timestamptz | Start of the hour the usage happened in (UTC) |
| `metric` | text | |
| `quantity_sum` | bigint | Total quantity in that hour |
| `event_count` | bigint | Number of events in that hour |

### `rollup_state`: the worker's bookmark (added in build step 9)

One row, one value: `watermark`, meaning "every event received before this time is already in `usage_hourly`".

## 3. Indexes

| Table | Index | Used by |
|---|---|---|
| `tenants` | unique `(api_key_hash)` | Finding the customer from its API key |
| `usage_events` | primary key `(tenant_id, occurred_at, idempotency_key)` | Duplicate check, event list, usage sums before hourly totals |
| `usage_events` | `(tenant_id, received_at)` (step 9) | The "newest events not yet in the totals" part of a read |
| `usage_events` | `(received_at)` (step 9) | The worker finding newly arrived events. Planned as BRIN (far smaller); changed to a plain index because Postgres won't use BRIN on the seed's randomly ordered rows. See `004_hourly_totals.sql`. |
| `usage_hourly` | primary key `(tenant_id, hour, metric)` | Reads, and the worker updating a bucket |

There's no separate `tenant_id` index: the primary key starts with `tenant_id`, so it already covers that.

## 4. Authentication and isolation

- Every `/v1` request sends `Authorization: Bearer <api key>`.
- The API hashes the key and looks up the tenant. Lookups are cached in memory for 60 s.
- The tenant always comes from the key, **never** from a request parameter.
- Second wall, in the database: the API connects as a restricted database user with
  **row-level security**. Postgres itself only returns, and only accepts, rows for the
  tenant the request is running as. A bug in the API's queries still cannot leak data.

## 5. API

### `POST /v1/events`: record usage

Request (1 to 1,000 events):
```json
{"events": [
  {"idempotency_key": "evt-7f3a", "metric": "llm_tokens", "quantity": 1500,
   "occurred_at": "2026-12-12T10:15:00Z"}
]}
```
Response `200`:
```json
{"accepted": 1, "duplicates": 0}
```

Rules for each event:
- `idempotency_key`: 1–128 characters.
- `metric`: lowercase letters, digits, `_` and `.`; starts with a letter; at most 64 characters.
- `quantity`: whole number from 0 to 1,000,000,000,000.
- `occurred_at`: must include a timezone. No more than 30 days in the past, no more than 5 minutes in the future.
- If any event breaks a rule, the whole batch is rejected with `422`, and nothing is saved.

Retries: an event with the same `occurred_at` and `idempotency_key` as one already saved is skipped
and counted in `duplicates`. A retry must resend the exact same event.

### `GET /v1/usage`: usage totals

| Parameter | Default | Notes |
|---|---|---|
| `from` | Start of the current month (UTC) | Rounded down to the hour |
| `to` | Now | Rounded up to the hour. Range at most 400 days. |
| `granularity` | `day` | `hour`, `day`, `month` or `total` |
| `metric` | all metrics | Optional filter |

Response `200`:
```json
{"from": "2026-12-01T00:00:00Z", "to": "2026-12-12T11:00:00Z", "granularity": "day",
 "rows": [
   {"bucket": "2026-12-01T00:00:00Z", "metric": "llm_tokens", "quantity": 45000, "event_count": 30}
 ]}
```
For `total`, `bucket` is `null`. Buckets with no usage are left out. Buckets are in UTC.

### `GET /v1/events`: raw events, page by page

| Parameter | Default | Notes |
|---|---|---|
| `from`, `to` | Last 24 hours | Range at most 31 days |
| `metric` | all metrics | Optional filter |
| `limit` | 100 | 1–1,000 |
| `cursor` | none | `next_cursor` from the previous page |

Oldest first, ordered by `occurred_at` then `idempotency_key`. Response `200`:
```json
{"events": [{"idempotency_key": "evt-7f3a", "metric": "llm_tokens", "quantity": 1500,
             "occurred_at": "2026-12-12T10:15:00Z", "received_at": "2026-12-12T10:15:01Z"}],
 "next_cursor": "eyJ0IjoiMjAyNi0xMi0xMlQxMDoxNTowMFoiLCJrIjoiZXZ0LTdmM2EifQ"}
```
`next_cursor` is `null` on the last page.

### `GET /healthz`

`200 {"status": "ok"}` when the API can reach the database, otherwise `503`.

### Errors

| Code | When |
|---|---|
| `401` | Missing or unknown API key |
| `422` | Request breaks a rule above |
| `429` | Rate limit hit. Includes a `Retry-After` header (seconds). |
| `503` | Database unreachable or overloaded |

## 6. Protecting the system

| Guard | Setting |
|---|---|
| Rate limit, writes | 50 requests/s per tenant, burst 100 |
| Rate limit, reads (`/v1/usage` and `/v1/events` together) | 20 requests/s per tenant, burst 40 |
| Batch size | At most 1,000 events |
| Query ranges | Usage at most 400 days; events at most 31 days, 1,000 per page |
| Query time cap | 3 s per database statement, 5 s per transaction |
| Database connections | Fixed pool per API process |

- **How the rate limit works:** a token bucket per tenant, kept in each API process's
  memory. Each of the 4 processes gets ¼ of the limit. At larger scale this moves to Redis,
  so all servers share one count.
- All values are settings (environment variables), not hard-coded.

## 7. Hourly totals worker (build step 9)

Every 2 seconds, in one all-or-nothing transaction:
1. Read the bookmark. The window is from the bookmark to "now − 10 s".
   The 10 s gap lets requests that are still saving finish first.
2. Group events with `received_at` in the window by tenant, metric and hour of `occurred_at`.
3. Add the sums to `usage_hourly`, creating rows that don't exist yet.
4. Move the bookmark to the end of the window.

If the worker crashes, nothing is half-applied, and the next run redoes the same window.

A read then answers: **hourly totals + events received after the bookmark**. The result is
exact to the latest event, and the raw part is only a few seconds of data.

## 8. Scaling to 10×: plan, not built

Expected strain, most likely first:

1. **Database writes.** Add a queue (e.g. Kafka) in front of writes. Shard by `tenant_id`.
2. **Memory** (indexes stop fitting). Archive old months, add RAM.
3. **Connections.** Add PgBouncer.
4. **Worker.** Run several workers, each handling a range of tenants.
5. **Reads.** Add read replicas. Hourly totals keep each read's cost flat as data grows.

The load test confirms the real order. The README reports it.

## 9. Build plan (one commit each, each approved first)

1. Schema: `tenants`, `usage_events`, monthly partitions, primary key index
2. API key authentication
3. `POST /v1/events`
4. `GET /v1/usage`, adding up raw events
5. `GET /v1/events` with paging
6. Row-level security (database-level isolation)
7. Rate limiting and other guards
8. Tests, seed script with 50M events, load test, and a "before" measurement
9. Hourly totals and worker, with an "after" measurement
10. README: setup, decisions, measured numbers, what breaks at 10×, what we'd do with more time
