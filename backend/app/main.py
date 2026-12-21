import logging
import time
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.requests import Request

from app.core.logging import setup_logging
from app.core.error_handlers import install as install_error_handlers
from app.core import static_ui  # noqa: E402
from app.core.static_ui import SecurityHeadersMiddleware  # noqa: E402
from app.core.local_guard import LocalOnlyMiddleware
from app.db import begin_request_query_metrics, end_request_query_metrics
from app.services.metering.usage import flush as flush_usage, reset_usage_owner
from app.core.config import get_settings, validate_runtime_settings

setup_logging()
validate_runtime_settings()

from app.api import admin_panel, agent, agent_api, ai_settings, app_info, assistant_mcp, auth, connect, settings, user_health, workspace  # noqa: E402
from app.services.runs.scheduler import reap_stale_agent_runs, start_scheduler  # noqa: E402

settings_obj = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """One process serves requests AND drains the run queue."""
    configure_request_concurrency()
    start_runtime()
    try:
        yield
    finally:
        from app.worker import stop_inprocess

        stop_inprocess()


app = FastAPI(title="SwiftFit", version=user_health.app_version(), lifespan=lifespan)
logger = logging.getLogger(__name__)


def configure_request_concurrency() -> None:

    try:
        import anyio.to_thread

        tokens = max(40, get_settings().threadpool_tokens)
        anyio.to_thread.current_default_thread_limiter().total_tokens = tokens
        logger.info("startup.threadpool tokens=%s", tokens)
    except Exception:
        logger.exception("startup.threadpool_failed")


def start_runtime() -> None:
    """Bring the schema up to date, make sure the local account exists, then
    start the scheduler (it sleeps until its next deadline), the startup reap
    and the in-process worker."""

    # NOT inside a try: a database that cannot be migrated must stop the start,
    # rather than serve an app whose every query fails.
    from app.migrate import main as migrate

    migrate()
    try:
        from app.auth import ensure_local_user
        from app.db import SessionLocal

        with SessionLocal() as db:
            ensure_local_user(db)
    except Exception:
        logger.exception("startup.local_user_failed")
    try:
        start_scheduler()
    except Exception:
        logger.exception("startup.start_scheduler_failed")
    try:
        reap_stale_agent_runs()
    except Exception:
        logger.exception("startup.reap_stale_runs_failed")
    from app.worker import start_inprocess

    start_inprocess()
    logger.info("startup.runtime scheduler=started worker=inprocess")


SLOW_REQUEST_MS = 1500


@app.middleware("http")
async def log_requests(request: Request, call_next):
    started = time.perf_counter()
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
    metrics_token = begin_request_query_metrics()
    reset_usage_owner()
    try:
        response = await call_next(request)
    except Exception:
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        metrics = end_request_query_metrics(metrics_token)
        # A request that failed still spent whatever it spent.
        flush_usage()
        logger.exception(
            "http.request_failed request_id=%s method=%s path=%s duration_ms=%s query_count=%s db_ms=%.2f",
            request_id, request.method, request.url.path, duration_ms, metrics.count, metrics.duration_ms,
        )
        raise
    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    metrics = end_request_query_metrics(metrics_token)
    # Model-usage accounting is buffered per call and written here, once the
    # request knows everything it spent.
    flush_usage()
    response.headers["X-Request-ID"] = request_id
    response.headers["Server-Timing"] = (
        f'app;dur={duration_ms:.2f}, db;dur={metrics.duration_ms:.2f};desc="{metrics.count} queries"'
    )
    if duration_ms >= SLOW_REQUEST_MS:
        logger.warning(
            "http.request_slow request_id=%s method=%s path=%s status=%s duration_ms=%s "
            "query_count=%s db_ms=%.2f",
            request_id, request.method, request.url.path, response.status_code,
            duration_ms, metrics.count, metrics.duration_ms,
        )
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings_obj.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Server-Timing", "X-Request-ID"],
)
app.add_middleware(SecurityHeadersMiddleware)
# Added last so it runs FIRST: a request from another website or a rebound DNS
# name is refused before anything else sees it. See app/core/local_guard.py.
app.add_middleware(LocalOnlyMiddleware)

install_error_handlers(app)

# `connect` and `assistant_mcp` are the assistant connector: SwiftFit as an MCP
# server that Claude and other hosts connect to. `admin_panel` is where the AI
# provider keys and model routing are configured. `agent_api` is the same
# tools over plain HTTP (`/api/v1`) for agents that do not speak MCP.
ROUTERS = (user_health, auth, settings, ai_settings, app_info, workspace, agent, connect, admin_panel, agent_api)

for _router_module in ROUTERS:
    app.include_router(_router_module.router)
app.include_router(agent_api.keys_router)

assistant_mcp.install(app)
# Last: the UI answers only the GETs no API route claimed.
static_ui.install(app)

logger.info("startup.routers mounted=%s", [m.__name__.rsplit(".", 1)[-1] for m in ROUTERS])
