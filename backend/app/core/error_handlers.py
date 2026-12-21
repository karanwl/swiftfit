

from __future__ import annotations

import logging

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.requests import Request

from app.db import query_canceled

logger = logging.getLogger(__name__)

#: What a caller is told to wait before retrying a capacity refusal. Short,
#: because these are queueing failures rather than outages.
BUSY_RETRY_AFTER_SECONDS = "3"

#: The body every unhandled exception still produces. Named so the tests that
#: assert a real defect is NOT reclassified can key off the same string.
INTERNAL_ERROR_DETAIL = "Internal server error. Please try again."


def _busy(request: Request, reason: str, detail: str) -> JSONResponse:

    logger.warning(
        "http.capacity_refused reason=%s method=%s path=%s",
        reason, request.method, request.url.path,
    )
    return JSONResponse(
        status_code=503,
        content={"detail": detail},
        headers={"Retry-After": BUSY_RETRY_AFTER_SECONDS},
    )


async def pool_timeout_handler(request: Request, exc: Exception) -> JSONResponse:

    return _busy(
        request,
        "db_pool_timeout",
        "Busy right now — no database connection was free. Please try again.",
    )


async def dbapi_error_handler(request: Request, exc: Exception) -> JSONResponse:

    if not query_canceled(exc):
        logger.exception(
            "http.database_error method=%s path=%s", request.method, request.url.path
        )
        return JSONResponse(status_code=500, content={"detail": INTERNAL_ERROR_DETAIL})
    return _busy(request, "statement_timeout", "That took too long to look up. Please try again.")


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:

    logger.exception("http.unhandled_exception method=%s path=%s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": INTERNAL_ERROR_DETAIL})


def install(app: FastAPI) -> None:

    app.add_exception_handler(PoolTimeoutError, pool_timeout_handler)
    app.add_exception_handler(DBAPIError, dbapi_error_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
