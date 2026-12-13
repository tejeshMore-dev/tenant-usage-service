"""Request and response shapes for /v1/events. Field rules follow docs/SPEC.md section 5."""

from datetime import datetime

from pydantic import AwareDatetime, BaseModel, Field

from tenant_usage.core.config import settings

# Lowercase letters, digits, "_" and "."; starts with a letter; at most 64 characters.
METRIC_PATTERN = r"^[a-z][a-z0-9_.]{0,63}$"


class EventIn(BaseModel):
    idempotency_key: str = Field(
        min_length=1, max_length=128,
        description="The app's unique id for the event. A retry must resend the same key and occurred_at.",
    )
    metric: str = Field(pattern=METRIC_PATTERN, examples=["llm_tokens"])
    quantity: int = Field(ge=0, le=10**12)
    # AwareDatetime: the timestamp must include a timezone, e.g. 2026-12-12T10:15:00Z.
    occurred_at: AwareDatetime


class EventBatch(BaseModel):
    events: list[EventIn] = Field(min_length=1, max_length=settings.max_batch_size)


class IngestResult(BaseModel):
    accepted: int = Field(description="Events saved by this request.")
    duplicates: int = Field(description="Events skipped because they were already saved.")


class EventOut(BaseModel):
    idempotency_key: str
    metric: str
    quantity: int
    occurred_at: datetime
    received_at: datetime


class EventPage(BaseModel):
    events: list[EventOut]
    next_cursor: str | None = Field(description="Pass as cursor to get the next page. null on the last page.")
