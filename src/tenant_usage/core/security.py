"""API key authentication: works out which tenant is calling.

Every /v1 request sends `Authorization: Bearer <api key>`. We hash the key with
SHA-256 and look the hash up in `tenants`; the key itself is never stored.
The tenant always comes from the key, never from a request parameter.
"""

import hashlib
import time
from dataclasses import dataclass

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from tenant_usage.core import db
from tenant_usage.core.config import settings


@dataclass(frozen=True)
class Tenant:
    id: int
    name: str


# auto_error=False so we return our own 401 (FastAPI's default is 403).
_bearer = HTTPBearer(auto_error=False)

# key hash -> (tenant, expires at). Saves a database lookup on most requests.
# Each API process has its own cache. A changed or removed key keeps working
# for up to api_key_cache_seconds in a process that has it cached.
_cache: dict[bytes, tuple[Tenant, float]] = {}


def hash_key(api_key: str) -> bytes:
    return hashlib.sha256(api_key.encode()).digest()


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="missing or invalid API key",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def current_tenant(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> Tenant:
    """FastAPI dependency: the tenant that owns the request's API key, or 401."""
    if creds is None or not creds.credentials:
        raise _unauthorized()

    key_hash = hash_key(creds.credentials)
    now = time.monotonic()
    cached = _cache.get(key_hash)
    if cached is not None and cached[1] > now:
        return cached[0]

    row = await db.pool().fetchrow(
        "SELECT id, name FROM tenants WHERE api_key_hash = $1", key_hash
    )
    if row is None:
        # Unknown keys are not cached, so random keys can't fill up memory.
        _cache.pop(key_hash, None)
        raise _unauthorized()

    tenant = Tenant(id=row["id"], name=row["name"])
    _cache[key_hash] = (tenant, now + settings.api_key_cache_seconds)
    return tenant
