"""Request and response shapes for /v1/usage. Field rules follow docs/SPEC.md section 5."""

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class Granularity(str, Enum):
    hour = "hour"
    day = "day"
    month = "month"
    total = "total"


class UsageRow(BaseModel):
    bucket: datetime | None = Field(description="Start of the UTC hour, day or month. null for granularity=total.")
    metric: str
    quantity: int
    event_count: int


class UsageResponse(BaseModel):
    from_: datetime = Field(serialization_alias="from")
    to: datetime
    granularity: Granularity
    rows: list[UsageRow]
