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
It took 28.5 minutes on the laptop below (see [Measured numbers](#measured-numbers)).
For a quick try, use `SEED_EVENTS=1000000 docker compose run --rm seed`.
Each seeded tenant's API key is `tk_seed_<id>`, e.g. `tk_seed_1`. These are development keys only.

**3. Run the tests** (needs [uv](https://docs.astral.sh/uv/)). Unit tests need no
database; integration tests run against the running stack:

```
uv run pytest tests/unit          # seconds, no Docker needed
uv run pytest                     # everything, stack must be up
```

**4. Run the load test:**

```
export RATE_LIMIT_ENABLED=false        # PowerShell: $env:RATE_LIMIT_ENABLED="false"
docker compose up -d api
USERS=50 RUN_NAME=my_run docker compose run --rm loadtest
```

Setting `RATE_LIMIT_ENABLED=false` for both commands turns rate limits off, so the
test measures capacity rather than the limiter. Results go to `results/`. Settings: `USERS`, `DURATION`,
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
customer app ──POST /v1/events──▶ API ──▶ usage_events   (one row per event, split by month)
                                                │
                                   worker, every 2 s, adds new events
                                                ▼
customer app ──GET  /v1/usage───▶ API ──▶ usage_hourly    (totals per tenant, hour, metric)
                                          + the few seconds of events not added yet
```

There are four tables:

- **`tenants`**: one row per customer, with a scrambled copy (SHA-256 hash) of its API key.
- **`usage_events`**: one row per event, holding tenant, metric, quantity, when it
  happened (`occurred_at`), when we got it (`received_at`), and the app's unique id
  for it (`idempotency_key`).
- **`usage_hourly`**: running totals per tenant, hour and metric, kept up to date by
  a background worker, like a shop's daily till summary: nobody re-counts every receipt.
- **`rollup_state`**: the worker's bookmark, "every event received before this time
  is already in `usage_hourly`".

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

**8. Hourly totals, so reads don't grow with the data.**
A background worker (`src/tenant_usage/worker/`) wakes every 2 seconds and, in one
all-or-nothing transaction:
1. takes the events received between its bookmark and "now − 10 s"
2. adds their sums to `usage_hourly`
3. moves the bookmark

A usage read then adds `usage_hourly` to the raw events received after the bookmark.
Both reads happen in one snapshot, so the answer is exact to the latest event, and
the raw part is only a few seconds of data. A month is at most 744 hourly rows per
metric however many events are behind it, and the totals are stored inside the
index (a covering index), so a read touches a few adjacent pages.
- **Why 10 s behind:** an event's `received_at` is the start of the transaction that
  saved it, which may commit a moment later. API transactions are capped at 5 s,
  so after 10 s nothing new can appear inside a finished window.

**9. Settings found by measuring, not guessed.** Each came from a failure in the load
test on 50M events; each has its own commit and a comment in its migration:
- **Plan every query with its real values** (`plan_cache_mode = force_custom_plan`).
  The driver's prepared statements switched to a generic plan that read all of the
  biggest tenant's month (1.1M rows, 148 s) instead of the last few seconds.
- **No JIT** compilation for the API's queries: it spent ~0.5 s compiling a 15 ms query.
- **No parallel query** for the API: parallel workers failed with shared-memory
  errors right before Postgres restarted, on a 3.9 GB VM.
- **A plain index on `received_at`, not BRIN.** BRIN stores only the min/max time
  per block of rows: tiny and cheap, and right for live data, which lands on disk in
  arrival order. The seed writes 90 days in random order, so Postgres wouldn't use it.

**10. Kept out of scope on purpose:** creating tenants through the API (they're added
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

**Machine:** Windows laptop, Docker Desktop VM with 12 CPUs and **3.9 GB RAM**. The
load generator runs on the same VM, sharing its CPU with the API and the database.
All raw outputs are in [`results/`](results/).

**Dataset:** 50,000,000 events, 2,000 tenants, 90 days. The biggest tenant has
4,561,241 events. The database is 9.3 GB.

| Seed step | Time |
|---|---|
| Load 50M rows (4 loaders) | 15.5 min (53,600 rows/s) |
| Build the primary key | 11.9 min |
| Vacuum and statistics | 1.1 min |
| **Total** | **28.5 min** |

**Queries for the biggest tenant** ([before](results/before_explain.txt),
[after](results/after_explain.txt)), run as the API's database user:

| Query | Before: adding up raw events | After: hourly totals |
|---|---|---|
| This month, by day (1.07M events) | **104 s** | **5 ms** |
| 90 days, one metric | **198 s** | **23 ms** |
| Event list, last hour, 100 rows | 0.5 s | (unchanged) |

Before, the tenant's events were scattered over 168,000 disk blocks, so each read
mostly waited on the disk.

**Load test, 2 minutes, mixed writes and reads.** Tenants are picked by the seed's
long-tail weights. Each write is a batch of 100 events, and 2% of batches are retries.
Users send requests back to back. "p95" means 95% of requests finished within that time.

| Run | Requests/s (all) | Events saved/s | Errors | p50 | p95 | p99 |
|---|---|---|---|---|---|---|
| [Before](results/before_200users.log), 200 users | 60 | 800 | **84%** (503/500) | 2.6 s | 6.9 s | 12 s |
| [After](results/after_200users.log), 200 users (overload) | 150 | 5,200 | 29% (503) | 1.1 s | 2.4 s | 5.3 s |
| [After](results/after_50users.log), **50 users** | **278** | **13,600** | **0.04%** | **130 ms** | **390 ms** | **970 ms** |

At 50 users, by request type:

| Request | Requests/s | p50 | p95 | p99 |
|---|---|---|---|---|
| `POST /v1/events` (100 events) | 136 | 180 ms | 530 ms | 1.4 s |
| `GET /v1/usage` month by day | 55 | 110 ms | 280 ms | 470 ms |
| `GET /v1/usage` 24 h by hour | 42 | 110 ms | 270 ms | 410 ms |
| `GET /v1/usage` 90-day total | 28 | 85 ms | 210 ms | 350 ms |
| `GET /v1/events` page | 14 | 64 ms | 170 ms | 420 ms |

**What the numbers say:**
- **Without hourly totals,** one big tenant's monthly read takes minutes and holds a
  database connection the whole time. The time caps turn that into fast `503`s, but
  the connection pool fills up and even writes fail.
- **With them,** reads cost the same whether a tenant has 4.5M events or 4,000.
- **At 200 users** this 3.9 GB laptop is overloaded. Requests queue for the 40
  database connections, and those waiting over 2 s get `503`. That's the guard
  working as intended. Postgres also restarted itself once during that run. Its log
  shows only "server process exited with exit code 2", and I haven't found the cause
  yet. It didn't happen at 50 users.
- The 200-user "before" and "after" runs used the same code apart from hourly totals
  and the fixes listed in decision 9. In the "before" run, 40 overload errors showed
  as `500`; they now return `503`.

## What breaks first at 10× traffic and data

At 10× there would be **500M events** and **10× more requests per second**. This is
the order the measurements point to:

1. **Database memory, then the disk.** Even at 50M events the busy indexes didn't fit
   in this laptop's RAM. Cold reads took 100–550 ms instead of 10–30 ms, and that's
   what filled the connection pool at 200 users. At 500M events, every
   month's indexes are 10× bigger.
   - **Next:**
     - more RAM for the database
     - archive months older than the billing window
     - keep hot indexes small: the covering index already did this for usage reads
2. **Database writes.** At 50 users, writes (13,600 events/s) were the slowest request,
   at p95 530 ms. Each event updates three indexes on one server. 10× traffic means
   about 136,000 events/s.
   - **Next:** put a queue (e.g. Kafka) in front of writes, so spikes wait in line
     instead of overloading the database. Then shard (split customers across several
     database servers) by `tenant_id`. Idempotency keys already make the queue's
     retries safe.
3. **Database connections.** 4 API processes × 10 connections is already the limit
   at 200 users. More API servers means more connections; Postgres handles a few
   hundred well, not thousands.
   - **Next:** PgBouncer, a connection sharer, like a phone operator connecting
     thousands of callers through a few lines.
4. **The worker.** It adds 2 s of events in 8–60 ms today. At 10× it's still well
   inside its 2 s budget, but it's a single process.
   - **Next:** several workers, each owning a range of tenants.
5. **Rate limits across servers.** Each API process keeps its own counts.
   - **Next:** keep the counts in Redis so all servers share one count.

**What doesn't break:** read cost per request. Hourly totals keep it flat as events
grow, and the API servers keep no state of their own, so adding more is easy.

## What I'd do with more time

- **Find why Postgres restarted** under the 200-user overload (exit code 2, no error logged).
- **Test on a machine with enough RAM** for the working set, and with the load
  generator on a separate machine, to get the real capacity ceiling.
- **Store seed rows in arrival order**, as live traffic is, and switch the worker's
  index back to BRIN.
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
- **Adding hourly totals to an existing 50M-event database** (migration 004) took
  17 minutes and blocks writes while it runs.
- **Under overload on a 3.9 GB VM, Postgres restarted itself** a few times (see
  [Measured numbers](#measured-numbers)). The API answers `503` until it's back.

## Project layout

Code is grouped by feature. Each feature folder has the same four parts, and each
part only calls the one below it: `router` (HTTP) → `service` (rules) →
`repository` (SQL).

```
src/tenant_usage/
  main.py             builds the app: pool, error handlers, routes
  core/               shared by every feature
    config.py           settings from environment variables
    db.py               connection pool, per-tenant transactions
    security.py         API key → tenant
    ratelimit.py        per-tenant rate limits
    errors.py           errors → HTTP responses (422, 503)
  events/             POST and GET /v1/events
    router.py  schemas.py  service.py  repository.py
  usage/              GET /v1/usage
    router.py  schemas.py  service.py  repository.py
  health/router.py    GET /healthz
  worker/             keeps usage_hourly up to date (python -m tenant_usage.worker)
    main.py  rollup.py  partitions.py
scripts/
  migrate.py          applies db/migrations/*.sql once each
  seed.py             50M-event seed
db/migrations/        tables, indexes, row-level security, time caps, tuning
tests/unit/           rules and helpers, no database needed
tests/integration/    run against the live stack
loadtest/             Locust load test and query-plan script
results/              raw measurement outputs
docs/                 intent and spec
```
