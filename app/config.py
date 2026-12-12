from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Settings come from environment variables (DATABASE_URL, DB_POOL_MIN, ...).

    The defaults suit running the API on the laptop against the Compose database.
    """

    database_url: str = "postgresql://postgres:postgres@localhost:5432/usage"
    db_pool_min: int = 2
    db_pool_max: int = 10

    # How long a looked-up API key is remembered in memory.
    api_key_cache_seconds: float = 60.0

    # Rules for incoming events.
    max_batch_size: int = 1000
    # Older events are rejected, so totals for past billing periods don't change quietly.
    max_event_age_days: int = 30
    # Allows for small clock differences on the client.
    max_event_future_seconds: int = 300

    # Longest time range one GET /v1/usage request may cover.
    max_usage_range_days: int = 400
    # Longest time range one GET /v1/events request may cover.
    max_events_range_days: int = 31


settings = Settings()
