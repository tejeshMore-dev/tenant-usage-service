# Tenant usage service

A backend service that records usage events for a multi-tenant SaaS product
and lets each tenant (customer) query only its own usage.

## Tech stack

- **Python 3.12** with **FastAPI**: the web API.
- **PostgreSQL 17**: the database.
- **asyncpg**: the database driver. It lets one server process handle many requests at once.
- **uvicorn**: runs the API, with 4 worker processes so all CPU cores are used.
- **uv**: installs Python libraries at the exact versions pinned in `uv.lock`.
- **Docker Compose**: starts the database and the API with one command.
- **pytest** and **httpx**: tests.

## Setup

You need Docker. Start the database and the API with:

```
docker compose up --build
```

Check that it's running:

```
curl http://localhost:8000/healthz
# {"status":"ok"}
```

To run the API outside Docker (for development), start only the database and use uv:

```
docker compose up -d db
uv run uvicorn app.main:app --reload
```
