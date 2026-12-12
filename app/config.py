from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Settings come from environment variables (APP_DATABASE_URL, DB_POOL_MIN, ...).

    The defaults suit running the API on the laptop against the Compose database.
    """

    # Table owner: runs migrations (and later the worker and the seed).
    # Row-level security does not apply to it.
    owner_database_url: str = "postgresql://postgres:postgres@localhost:5432/usage"
    # Restricted user the API connects as. Row-level security applies to it.
    app_database_url: str = "postgresql://usage_app:usage_app@localhost:5432/usage"
    # Password the migration gives usage_app; must match app_database_url.
    app_db_password: str = "usage_app"
    db_pool_min: int = 2
    db_pool_max: int = 10
    # How long a request waits for a free database connection before giving up with 503.
    db_acquire_timeout_seconds: float = 2.0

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


    # Hourly totals worker (docs/SPEC.md section 7).
    # How far behind "now" the worker stays. Must be above the API's 5 s
    # transaction_timeout, so no event can still appear inside a finished window.
    rollup_lag_seconds: float = 10.0
    rollup_interval_seconds: float = 2.0
    # Most time one round may cover, when catching up after downtime.
    rollup_max_window_seconds: float = 300.0

    # Per-tenant rate limits (requests per second, and the short burst allowed).
    # Reads cover GET /v1/usage and GET /v1/events together.
    rate_limit_enabled: bool = True
    rate_limit_write_per_second: float = 50
    rate_limit_write_burst: float = 100
    rate_limit_read_per_second: float = 20
    rate_limit_read_burst: float = 40
    # Number of API processes; each one enforces 1/N of the limits above.
    rate_limit_processes: int = 4


settings = Settings()
