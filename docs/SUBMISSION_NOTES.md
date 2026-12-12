# Submission notes (draft)

Text to paste into the "Notes" field on the Ashby submission page.
Fill in the [bracketed] parts once the load tests are done.

```
Repository: https://github.com/tejeshMore-dev/tenant-usage-service
Start everything: docker compose up --build   (seed 50M events: see README)

Summary
- FastAPI + asyncpg + PostgreSQL 17. Events are stored in a table split by month;
  one primary-key index (tenant, time, idempotency key) blocks duplicate events
  and serves per-tenant range reads.
- A background worker keeps hourly totals per tenant and metric. Reads combine those
  totals with the last few seconds of raw events, so results are exact and fast.
- Tenant isolation is enforced twice: the API key decides the tenant, and Postgres
  row-level security only returns rows for that tenant.
- Per-tenant rate limits, batch-size and query-range caps, and statement timeouts
  protect the service.

Measured (on a laptop, details in README)
- Seed: [N]M events, [T] min
- Mixed load: [X] requests/s, p95 [Y] ms reads / [Z] ms writes
- Usage query, biggest tenant: [A] ms with raw events only → [B] ms with hourly totals

First to break at 10×: [confirmed bottleneck]. Plan: [one line].

I used AI tools (Claude Code) and reviewed and approved each step; INTENT.md and
SPEC.md in docs/ record the design decisions.
```

## Checklist before submitting

- [ ] Final `main` pushed; README shows properly on GitHub
- [ ] `docker compose up --build` works on a clean checkout
- [ ] README states how long the 50M seed takes
- [ ] `prototype` branch not pushed
- [ ] Optional: upload a zip of the repo as a backup
- [ ] Submit today (deadline: 5 days from 7 Dec 2026)
