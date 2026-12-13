"""Per-tenant rate limits (docs/SPEC.md section 6).

A token bucket per tenant and per kind of request (writes, reads). The bucket
holds up to `burst` tokens and refills at `rate` tokens per second. Each request
takes one token; when the bucket is empty the request gets 429 with a
Retry-After header saying how long until a token is back.

Buckets live in each API process's memory, so each of the N processes enforces
1/N of the limit (rate_limit_processes). With many servers this would move to a
shared store such as Redis.
"""

import math
import time

from fastapi import Depends, HTTPException, status

from tenant_usage.core.config import settings
from tenant_usage.core.security import Tenant, current_tenant

# (kind, tenant id) -> [tokens left, last refill time]
_buckets: dict[tuple[str, int], list[float]] = {}


def _take(kind: str, tenant_id: int, rate: float, burst: float) -> float | None:
    """Take one token. Returns None if allowed, otherwise seconds to wait."""
    rate = rate / settings.rate_limit_processes
    burst = max(1.0, burst / settings.rate_limit_processes)
    now = time.monotonic()
    bucket = _buckets.get((kind, tenant_id))
    if bucket is None:
        bucket = _buckets[(kind, tenant_id)] = [burst, now]
    tokens = min(burst, bucket[0] + (now - bucket[1]) * rate)
    bucket[1] = now
    if tokens >= 1:
        bucket[0] = tokens - 1
        return None
    bucket[0] = tokens
    return (1 - tokens) / rate


def _check(kind: str, tenant: Tenant, rate: float, burst: float) -> Tenant:
    if not settings.rate_limit_enabled:
        return tenant
    wait = _take(kind, tenant.id, rate, burst)
    if wait is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"rate limit for {kind} exceeded",
            headers={"Retry-After": str(math.ceil(wait))},
        )
    return tenant


async def limit_writes(tenant: Tenant = Depends(current_tenant)) -> Tenant:
    """FastAPI dependency: the calling tenant, if it is within its write limit."""
    return _check("writes", tenant, settings.rate_limit_write_per_second, settings.rate_limit_write_burst)


async def limit_reads(tenant: Tenant = Depends(current_tenant)) -> Tenant:
    """FastAPI dependency: the calling tenant, if it is within its read limit."""
    return _check("reads", tenant, settings.rate_limit_read_per_second, settings.rate_limit_read_burst)
