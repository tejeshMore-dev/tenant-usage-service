"""GET /healthz: used by Docker and load balancers to see if the API is up."""

from fastapi import APIRouter, HTTPException

from tenant_usage.core import db

router = APIRouter()


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """Says the API is up and can reach the database."""
    try:
        await db.pool().fetchval("SELECT 1")
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unreachable") from exc
    return {"status": "ok"}
