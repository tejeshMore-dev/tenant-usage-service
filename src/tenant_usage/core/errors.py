"""Errors shared by every feature, and how each one becomes an HTTP response.

Services raise InvalidRequest instead of HTTPException, so they don't depend on
the web layer and can be tested without it. The handler below turns it into
the same 422 response HTTPException would give.
"""

import asyncpg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


class InvalidRequest(Exception):
    """The request breaks a rule (a bad time range, a broken cursor...). Becomes 422."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


async def invalid_request(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, InvalidRequest)
    return JSONResponse(status_code=422, content={"detail": exc.detail})


# Errors that mean "the database is overloaded right now", not "the request is wrong".
# The client gets 503 with Retry-After instead of a 500.
#   QueryCanceledError       a query hit statement_timeout (003_time_limits.sql)
#   TransactionTimeoutError  a transaction hit transaction_timeout; Postgres then
#   PostgresConnectionError  closes the connection, so the next call on it fails
#   InterfaceError           ... with one of these
#   InternalClientError
#   TimeoutError             the client-side command timeout ran out first
OVERLOAD_ERRORS = (
    asyncpg.QueryCanceledError,
    asyncpg.TransactionTimeoutError,
    asyncpg.PostgresConnectionError,
    asyncpg.InterfaceError,
    asyncpg.InternalClientError,
    TimeoutError,
)


async def database_overloaded(_: Request, __: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=503, content={"detail": "database busy, try again"},
        headers={"Retry-After": "1"},
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(InvalidRequest, invalid_request)
    for error in OVERLOAD_ERRORS:
        app.add_exception_handler(error, database_overloaded)
