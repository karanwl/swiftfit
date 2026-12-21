

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.core.error_handlers import INTERNAL_ERROR_DETAIL, install


class _Canceled(Exception):


    sqlstate = "57014"


class _UndefinedColumn(Exception):


    sqlstate = "42703"


@pytest.fixture
def probe() -> TestClient:
    app = FastAPI()
    install(app)

    @app.get("/pool")
    def _pool() -> dict:
        raise PoolTimeoutError(
            "QueuePool limit of size 10 overflow 10 reached, connection timed out"
        )

    @app.get("/canceled")
    def _canceled() -> dict:
        raise OperationalError("SELECT 1", {}, _Canceled("canceling statement"))

    @app.get("/broken")
    def _broken() -> dict:
        raise OperationalError(
            "SELECT nope", {}, _UndefinedColumn('column "nope" does not exist')
        )

    @app.get("/boom")
    def _boom() -> dict:
        raise ValueError("something genuinely unexpected")

    # raise_server_exceptions=False so the handlers run instead of the test
    # client re-raising — which is what a real client sees.
    return TestClient(app, raise_server_exceptions=False)


def test_pool_checkout_timeout_is_a_503_with_retry_after(probe):
    response = probe.get("/pool")

    # 503 is what `lib/upstream.FAILOVER_STATUSES` retries the standby on and
    # what Fly's proxy reads as "stop sending here". 500 is neither.
    assert response.status_code == 503
    assert response.headers["Retry-After"]
    body = response.json()
    # Still JSON: the frontend's api() helper parses every body it receives.
    assert body["detail"] != INTERNAL_ERROR_DETAIL


def test_a_canceled_statement_is_a_503(probe):
    response = probe.get("/canceled")

    assert response.status_code == 503
    assert response.headers["Retry-After"]
    assert response.json()["detail"] != INTERNAL_ERROR_DETAIL


def test_a_real_database_error_is_still_a_500(probe):

    response = probe.get("/broken")

    assert response.status_code == 500
    assert response.json()["detail"] == INTERNAL_ERROR_DETAIL


def test_an_unrelated_exception_is_still_a_json_500(probe):

    response = probe.get("/boom")

    assert response.status_code == 500
    assert response.json()["detail"] == INTERNAL_ERROR_DETAIL


class _Budget:


    def __init__(self, tokens: int, pool: int, overflow: int) -> None:
        self.threadpool_tokens = tokens
        self.db_pool_size = pool
        self.db_max_overflow = overflow


def _mismatch_warning(caplog, tokens: int, pool: int, overflow: int) -> bool:

    import logging

    from app.core import config

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=config.logger.name):
        config._warn_on_concurrency_budget(_Budget(tokens, pool, overflow))
    return any("concurrency_budget_mismatch" in record.message for record in caplog.records)


def test_the_shipped_production_pair_would_have_been_caught(caplog):

    assert _mismatch_warning(caplog, tokens=200, pool=10, overflow=10)


def test_the_current_defaults_are_a_coherent_pair(caplog):

    from app.core.config import Settings

    defaults = Settings()
    assert not _mismatch_warning(
        caplog,
        tokens=defaults.threadpool_tokens,
        pool=defaults.db_pool_size,
        overflow=defaults.db_max_overflow,
    )


def test_a_modest_surplus_of_threads_is_not_flagged(caplog):

    assert not _mismatch_warning(caplog, tokens=60, pool=20, overflow=20)
