# Tenant usage service

A backend service that records usage events for a multi-tenant SaaS product. A
**tenant** is one customer company. Each tenant can see and query only its own usage.

Think of it as an electricity meter for every customer: their apps report each
unit of usage as it happens (an API call, 1,500 AI tokens, 90 seconds of a call),
and the service answers "how much have I used this month, day by day?" quickly,
even with tens of millions of events stored.

- **Why it exists, its goals and what's out of scope:** [docs/INTENT.md](docs/INTENT.md)
- **Exact design (tables, indexes, API, limits):** [docs/SPEC.md](docs/SPEC.md)

## Setup

You need Docker (Docker Desktop on a laptop is fine).

**1. Start the database and the API:**

```
docker compose up --build
```

This starts PostgreSQL 17, creates the tables (the `migrate` service), and starts the
API on http://localhost:8000. Check it with `curl http://localhost:8000/healthz`,
which answers `{"status":"ok"}`. Interactive API docs are at http://localhost:8000/docs.

**2. Load 50 million realistic events:**

```
docker compose run --rm seed
```

This replaces all data with 2,000 tenants and 50M events over the last 90 days.
It takes about 20–25 minutes on a laptop (see [Measured numbers](#measured-numbers)).
For a quick try, use `SEED_EVENTS=1000000 docker compose run --rm seed`.
Each seeded tenant's API key is `tk_seed_<id>`, e.g. `tk_seed_1`. These are development keys only.

**3. Run the tests** against the running stack (needs [uv](https://docs.astral.sh/uv/)):

```
uv run pytest
```

**4. Run the load test:**

```
RATE_LIMIT_ENABLED=false docker compose up -d api
docker compose run --rm loadtest
```

The first command turns rate limits off, so the test measures capacity rather than
the limiter. Results go to `results/`. Settings: `USERS`, `DURATION`,
`WRITE_WEIGHT`, `READ_WEIGHT`, `BATCH_SIZE`, `RUN_NAME`.

## API

Every `/v1` request needs `Authorization: Bearer <api key>`. The tenant always comes
from the key, never from a parameter, so no one can ask for another tenant's data.

| Method and path | What it does |
|---|---|
| `POST /v1/events` | Record 1 to 1,000 events. Safe to retry. |
| `GET /v1/usage` | Totals per metric, by `hour`, `day`, `month` or `total`, over a time range |
| `GET /v1/events` | The raw events, oldest first, page by page |
| `GET /healthz` | Is the API up and able to reach the database? |

```bash
# Record usage
curl -X POST localhost:8000/v1/events -H 'Authorization: Bearer tk_seed_1' \
  -H 'Content-Type: application/json' -d '{"events": [
    {"idempotency_key": "evt-7f3a", "metric": "llm_tokens", "quantity": 1500,
     "occurred_at": "2026-12-12T10:15:00Z"}]}'
# → {"accepted": 1, "duplicates": 0}   (sending it again → {"accepted": 0, "duplicates": 1})

# This month, by day
curl 'localhost:8000/v1/usage?granularity=day' -H 'Authorization: Bearer tk_seed_1'

# Raw events of the last hour, 100 per page (pass next_cursor back as cursor)
curl 'localhost:8000/v1/events?limit=100' -H 'Authorization: Bearer tk_seed_1'
```

Full request and response rules are in [docs/SPEC.md](docs/SPEC.md#5-api).

## How it works

```
customer app ──POST /v1/events──▶ API ──▶ usage_events  (one row per event, split by month)
customer app ──GET  /v1/usage───▶ API ──▶ sums the tenant's events for the range
```

There are two tables:

- **`tenants`**: one row per customer, with a scrambled copy (SHA-256 hash) of its API key.
- **`usage_events`**: one row per event, holding tenant, metric, quantity, when it
  happened (`occurred_at`), when we got it (`received_at`), and the app's unique id
  for it (`idempotency_key`).

## Key decisions

**1. One index on the big table, doing three jobs.**
The primary key is `(tenant_id, occurred_at, idempotency_key)`. An index is a sorted
list that points to rows, like the contacts on your phone sorted by name. Sorting by
tenant, then time, puts "tenant 7's events in March" in one continuous stretch. So
this one index:
- finds a tenant's events for any time range
- serves the event list's paging
- blocks duplicate events

Every extra index slows down every insert, so there is no separate `tenant_id` index;
this one already starts with `tenant_id`.

**2. Retries never count twice (idempotency).**
Each event carries an id chosen by the app, like an order number. If the network
drops and the app resends, the insert skips rows that already exist
(`ON CONFLICT DO NOTHING`) and replies `{"accepted": 0, "duplicates": N}`.
- **Trade-off:** Postgres requires the month column to be part of any unique rule on
  a table split by month, so the rule is (tenant, `occurred_at`, key). A retry must
  resend the exact same event; the same key with a different time counts as a new event.

**3. The events table is split by month (partitioning).**
Each month is its own physical table, like a shop keeping a separate ledger per
month. A query about December never opens November. Each month's index is small
enough to stay in memory. Old months can be archived or dropped in one step,
instead of deleting millions of rows.

**4. One statement per batch.**
A batch of up to 1,000 events is saved with a single `INSERT … SELECT FROM unnest(arrays)`:
one round trip to the database, however big the batch. Each batch is sorted first,
so two requests that share events always lock rows in the same order and can't get
stuck waiting on each other (a deadlock).

**5. Two walls between tenants.**
- **In the API:** the tenant comes only from the API key.
- **In the database (row-level security):** the API connects as a restricted
  database user, `usage_app`. Postgres only shows it, and only lets it write, rows of
  the tenant set for the current transaction. With no tenant set, it sees nothing.
  So even a buggy query without `WHERE tenant_id = …` can't leak data. The tests
  check this directly against the database.

**6. Protecting the system from any one tenant.**
- **Rate limits per tenant:** writes 50 requests/s (burst 100); reads 20/s (burst 40).
  Over the limit, the API replies `429` with a `Retry-After` header. Writes and reads
  have separate limits, so heavy reading can't block a tenant from recording usage.
- **Size limits:** batches up to 1,000 events; usage ranges up to 400 days; event
  lists up to 31 days and 1,000 per page.
- **Time caps on the API's database user:** 3 s per query, 5 s per transaction. A
  slow query can't hold connections for everyone; it gets `503`, as does waiting
  more than 2 s for a free connection.

**7. A realistic seed, generated inside Postgres.**
- **Long-tail tenants:** tenant *k* gets about 1/*k* of the traffic. Tenant 1 has ~9%
  of all events (~4.5M) and most tenants have a few thousand, as in real customer bases.
- **Five metrics**, each with its own quantity shape.
- **90 days of history,** busier towards today.
- **UUID idempotency keys,** like real clients send.
- **Generated server-side** with `generate_series` by 4 parallel loaders. The primary
  key is built once at the end, several times faster than updating it row by row.

**8. Kept out of scope on purpose:** creating tenants through the API (they're added
straight into the database), free-form event properties, and per-minute totals.
See [docs/INTENT.md](docs/INTENT.md#out-of-scope).

## How we know it's fast

Two kinds of evidence, both reproducible with the commands above:

1. **Query plans for the biggest tenant** (`loadtest/explain.sql`). Postgres shows
   which index each API query uses, how many rows it reads and how long it takes,
   run as the API's own database user with row-level security on.
2. **A load test** (`loadtest/locustfile.py`) with simulated tenants sending writes
   and reads back to back. Tenants are picked with the same long-tail weights as the
   seed, so the biggest tenants, whose queries touch the most data, get the most
   traffic. 2% of write batches are retries.

### Measured numbers

> Being measured on the 50M-event dataset. This section will be filled in with the
> seed time, query plans and load-test results (requests per second, p50/p95/p99
> response times, error rate).

Machine: Windows laptop, Docker Desktop VM with 12 CPUs and ~3.9 GB RAM. The load
generator runs on the same laptop, sharing its CPU with the API and the database, so
these numbers are a lower bound.

## What breaks first at 10× traffic and data

At 10× there would be **500M events** and **10× more requests per second**. In the
order I expect it to break (the load test confirms which one comes first):

1. **Database writes.** Every event costs a row, an index entry and a write-ahead-log
   entry (Postgres's crash-recovery journal), all on one database server. It already
   helps that events arrive in batches of up to 1,000.
   - **Next:** put a queue (e.g. Kafka) in front of writes, so spikes wait in line
     instead of overloading the database. Then shard (split customers across several
     database servers) by `tenant_id`.
   - **Already prepared:** idempotency keys make the queue's own retries safe.
2. **Memory.** At 500M rows the indexes of the busy months no longer fit in RAM, and
   reads go to disk. Monthly partitions keep the working set to recent months.
   - **Next:** archive old months to cheap storage; give the database more RAM.
3. **Reads of big tenants.** Today a usage query adds up raw events, so its cost grows
   with the tenant's event count. That's fine for millions of rows; at 10× it isn't.
   - **Next:** pre-computed hourly totals (`usage_hourly`), so a month is at most 744
     rows per metric however many events are behind them. This is the step being
     built now (see [docs/SPEC.md §7](docs/SPEC.md#7-hourly-totals-worker-build-step-9)).
4. **Database connections.** More API servers means more connections; Postgres handles
   a few hundred well, not thousands.
   - **Next:** PgBouncer, a connection sharer, like a phone operator connecting
     thousands of callers through a few lines.
5. **Rate limits across servers.** Each API process keeps its own counts and enforces
   1/4 of the limit.
   - **Next:** with many servers, keep the counts in Redis so all servers share one count.

The API servers keep no state of their own (apart from short caches), so adding more
of them is easy. The database is the part that needs the work above.

## What I'd do with more time

- **Hourly totals** (in progress) with a background worker, then measure again to show the speed-up.
- **A queue in front of writes**, and **sharding by tenant**, as above.
- **Per-minute totals** for live dashboards, kept for 7 days only.
- **Event properties** (e.g. AI model, region) with breakdowns by them; this may
  suit an analytics database such as ClickHouse better than Postgres.
- **Metrics and alerts:** request rates, response times, rate-limit hits and worker lag.
- **Tenant management API** with key rotation, and rate limits for unknown keys (today
  each wrong key costs one database lookup).
- **Partition upkeep:** automatic archiving of old months.

## Known limitations

- **Retries must resend the same `occurred_at`** with the same key (see decision 2).
- **Changed or removed API keys** keep working for up to 60 s in an API process that has them cached.
- **Events older than 30 days** are rejected, so past billing periods don't change quietly.
- **The seed replaces all data,** and API writes fail while it rebuilds the primary key.

## Project layout

```
app/main.py         API endpoints
app/auth.py         API key → tenant
app/ratelimit.py    per-tenant rate limits
app/db.py           connection pool, per-tenant transactions
app/migrate.py      applies db/migrations/*.sql once each
app/seed.py         50M-event seed
db/migrations/      tables, indexes, row-level security, time caps
tests/              integration tests (run against the live stack)
loadtest/           Locust load test and query-plan script
docs/               intent and spec
```
