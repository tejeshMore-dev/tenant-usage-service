FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.31 /uv /usr/local/bin/uv

WORKDIR /srv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1

# Install libraries first, so a code change doesn't reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY scripts ./scripts
COPY db ./db
# Install our own package (tenant_usage) into the environment.
RUN uv sync --frozen --no-dev --no-editable

EXPOSE 8000
CMD ["uvicorn", "tenant_usage.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "4"]
