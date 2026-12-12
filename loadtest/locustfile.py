"""Mixed read/write load against the seeded dataset.

    RATE_LIMIT_ENABLED=false docker compose up -d api      # measure capacity, not the limiter
    docker compose run --rm loadtest                        # 200 users, 2 min, writes:reads 1:1
    USERS=400 WRITE_WEIGHT=3 READ_WEIGHT=1 RUN_NAME=writeheavy docker compose run --rm loadtest

Each simulated user is one tenant, picked with the same long-tail weights as the
seed, so big tenants get the most traffic and their queries touch the most data.
Users send requests back to back with no pause: this measures capacity.
"""

import math
import os
import random
import uuid
from datetime import UTC, datetime, timedelta

from locust import FastHttpUser, constant, task

TENANTS = int(os.environ.get("SEED_TENANTS", 2000))
WRITE_WEIGHT = int(os.environ.get("WRITE_WEIGHT", 1))
READ_WEIGHT = int(os.environ.get("READ_WEIGHT", 1))
BATCH_SIZE = int(os.environ.get("BATCH_SIZE", 100))
METRICS = ["api_requests", "llm_tokens", "call_seconds", "stt_seconds", "tts_characters"]


def pick_tenant() -> int:
    """Tenant k with chance ~1/k, like the seed."""
    return min(TENANTS, int(math.exp(random.random() * math.log(TENANTS + 1))))


def iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


class TenantUser(FastHttpUser):
    wait_time = constant(0)

    def on_start(self) -> None:
        self.tenant = pick_tenant()
        self.headers = {"Authorization": f"Bearer tk_seed_{self.tenant}"}
        self.last_batch: dict | None = None

    @task(WRITE_WEIGHT)
    def record(self) -> None:
        # 2% of batches are retries of the previous one (the reply was lost).
        if self.last_batch is not None and random.random() < 0.02:
            body = self.last_batch
            name = "POST /v1/events (retry)"
        else:
            now = datetime.now(UTC)
            body = {"events": [
                {
                    "idempotency_key": str(uuid.uuid4()),
                    "metric": random.choice(METRICS),
                    "quantity": random.randint(1, 500),
                    "occurred_at": iso(now - timedelta(seconds=random.random() * 60)),
                }
                for _ in range(BATCH_SIZE)
            ]}
            name = f"POST /v1/events ({BATCH_SIZE}/batch)"
        self.last_batch = body
        self.client.post("/v1/events", json=body, headers=self.headers, name=name)

    @task(READ_WEIGHT)
    def read(self) -> None:
        now = datetime.now(UTC)
        r = random.random()
        if r < 0.4:
            # Billing page: this month, by day (the default).
            self.client.get("/v1/usage", headers=self.headers, name="GET usage month/day")
        elif r < 0.7:
            # Live dashboard: last 24 hours, by hour.
            q = f"from={iso(now - timedelta(hours=24))}&granularity=hour"
            self.client.get(f"/v1/usage?{q}", headers=self.headers, name="GET usage 24h/hour")
        elif r < 0.9:
            # Quarter total for one metric.
            q = f"from={iso(now - timedelta(days=90))}&granularity=total&metric={random.choice(METRICS)}"
            self.client.get(f"/v1/usage?{q}", headers=self.headers, name="GET usage 90d/total")
        else:
            # Raw event list: first page of the last hour.
            q = f"from={iso(now - timedelta(hours=1))}&limit=100"
            self.client.get(f"/v1/events?{q}", headers=self.headers, name="GET events 1h page")
