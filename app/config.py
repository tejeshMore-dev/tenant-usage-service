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


settings = Settings()
