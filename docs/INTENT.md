# Intent: Tenant usage service

## Why this exists

A SaaS product bills its customers (tenants) by what they use: API calls, AI tokens,
call minutes. It needs one place that **records every unit of usage exactly once** and
lets each customer **see their own usage, fast**, even with tens of millions of events.

Think of it as the electricity meter for each customer: it records every reading and
shows the customer their bill-to-date at any moment.

## What it does

1. **Records usage events** sent by a customer's app, one at a time or in batches.
2. **Never counts an event twice**, even when the app retries after a network failure.
3. **Shows usage totals** per metric, by hour, day or month, or as one total.
4. **Lists the raw events** behind a total, page by page.
5. **Keeps customers apart**: a customer can only ever see its own data.
6. **Protects itself** from any one customer sending too much traffic (rate limits).

## Goals (how we judge success)

- **Correct:** totals are exact. No event is lost or counted twice.
- **Isolated:** no request can read or write another customer's data.
- **Fast at scale:** reads stay fast with 50M+ events, under heavy concurrent writes and reads.
  The numbers are measured with a load test and reported in the README.
- **Simple to run:** one command starts the service and the database.
- **Honest about limits:** the README says what breaks first at 10× traffic and data, and the plan for it.

## Out of scope

- Creating or managing tenants through the API. Tenants are added straight into the
  database (by the seed script and the tests).
- Extra details on events (the `properties` field), and breakdowns by them (e.g. "tokens per model").
- Per-minute totals.
- Billing, pricing and invoices: this service only counts usage.
- A queue in front of writes, sharding and Redis: designed for, described in the README, not built.

## Constraints

- Python, FastAPI, PostgreSQL 15+ (we use 17).
- At least 50M realistic events across many tenants.
- Time box: 6–8 hours.
- Built in small steps, each approved before it is written and committed.
