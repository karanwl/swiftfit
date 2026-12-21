

import logging
import time
from pathlib import Path
from collections.abc import Generator
from contextvars import ContextVar, Token
from dataclasses import dataclass

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings

logger = logging.getLogger(__name__)


@dataclass
class RequestQueryMetrics:
    count: int = 0
    duration_ms: float = 0.0
    slowest_ms: float = 0.0
    slowest_sql: str = ""


_request_query_metrics: ContextVar[RequestQueryMetrics | None] = ContextVar(
    "request_query_metrics", default=None
)


def begin_request_query_metrics() -> Token:

    return _request_query_metrics.set(RequestQueryMetrics())


def end_request_query_metrics(token: Token) -> RequestQueryMetrics:
    metrics = _request_query_metrics.get() or RequestQueryMetrics()
    _request_query_metrics.reset(token)
    return metrics


def database_url() -> str:
    url = get_settings().database_url
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


class Base(DeclarativeBase):
    pass


def _build_engine() -> Engine:

    settings = get_settings()
    url = database_url()
    try:
        backend = make_url(url).get_backend_name()
    except Exception as exc:
        head = url.split("://", 1)[0] if "://" in url else url
        raise RuntimeError(
            "DATABASE_URL is not a valid database URL. "
            f"Length {len(url)}; text before '://' is {head[:60]!r}. "
            "Expected 'sqlite' or 'postgresql'. Expected forms: "
            "sqlite:////absolute/path/swiftfit.db or postgresql://USER:PASSWORD@HOST/DBNAME"
        ) from exc

    kwargs: dict = {
        "pool_pre_ping": True,
        "echo": settings.sql_echo,
    }

    if backend == "postgresql":
        kwargs.update(
            pool_recycle=settings.db_pool_recycle_seconds,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            pool_use_lifo=True,
            pool_timeout=settings.db_pool_timeout_seconds,
            connect_args={
                "keepalives": 1,
                "keepalives_idle": 30,
                "keepalives_interval": 10,
                "keepalives_count": 5,
            },
        )
        if settings.lite_mode and settings.lite_idle_session_timeout_ms > 0:
            # AN OPEN CONNECTION KEEPS A NEON COMPUTE AWAKE, EVEN AN IDLE ONE.
            # Measured 2026-11-13: with one idle pooled connection held for
            # 6.5 minutes the compute never suspended; with none, it suspended
            # inside 8. A pool that keeps its connections forever therefore
            # defeats scale-to-zero entirely. The server closes any session
            # idle (outside a transaction) past this timeout; `pool_pre_ping`
            # notices on the next checkout and reconnects. A Session hands its
            # connection back to the pool at commit, so no request is holding
            # one when it is closed.
            kwargs["connect_args"]["options"] = (
                f"-c idle_session_timeout={int(settings.lite_idle_session_timeout_ms)}"
            )

    if backend == "sqlite":
        # The web threads and the in-process worker share one file. WAL lets
        # readers run while a writer commits; the busy timeout makes a second
        # writer wait its turn instead of failing with "database is locked".
        database = make_url(url).database
        if database and database != ":memory:":
            Path(database).expanduser().parent.mkdir(parents=True, exist_ok=True)
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": SQLITE_BUSY_SECONDS}

    return create_engine(url, **kwargs)


#: How long a write waits for another writer before giving up. A tailoring run's
#: writes are small and quick; this only has to cover the rare overlap.
SQLITE_BUSY_SECONDS = 30

engine = _build_engine()


@event.listens_for(Engine, "before_cursor_execute")
def _time_query(_connection, _cursor, _statement, _parameters, context, _many) -> None:
    context._agentic_query_started = time.perf_counter()


@event.listens_for(Engine, "after_cursor_execute")
def _record_query(_connection, _cursor, _statement, _parameters, context, _many) -> None:
    metrics = _request_query_metrics.get()
    started = getattr(context, "_agentic_query_started", None)
    if metrics is not None and started is not None:
        elapsed_ms = (time.perf_counter() - started) * 1000
        metrics.count += 1
        metrics.duration_ms += elapsed_ms
        if elapsed_ms > metrics.slowest_ms:
            metrics.slowest_ms = elapsed_ms
            metrics.slowest_sql = " ".join(str(_statement or "").split())[:400]


if engine.dialect.name == "sqlite":
    @event.listens_for(engine, "connect")
    def _configure_sqlite(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_SECONDS * 1000}")
        if engine.url.database not in (None, "", ":memory:"):
            cursor.execute("PRAGMA journal_mode=WAL")
            # Safe with WAL: a power cut can lose the last commit, never corrupt the file.
            cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()

SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)


def _safe_teardown(db: Session, action: str) -> None:

    try:
        getattr(db, action)()
    except Exception:
        logger.warning("db.get_db.%s_failed (stale/dead connection, discarding)", action)


def get_db() -> Generator[Session, None, None]:

    db = SessionLocal()
    try:
        yield db
    except Exception:
        _safe_teardown(db, "rollback")
        raise
    finally:
        _safe_teardown(db, "close")


def release_connection(db: Session) -> None:
    """End the current transaction and return the pooled connection.

    A sync route that is about to make a long non-database call — a model
    request, a job-page fetch — must not hold a pooled connection while it
    waits. On the web tier that is a connection out of twenty, held
    idle-in-transaction for up to 180s, per waiting request; a handful of those
    exhausts the pool and 503s every OTHER route. Rolling back discards the
    read-only transaction the route has open (its data is already in Python
    variables) and the next statement checks a connection back out.
    """

    _safe_teardown(db, "rollback")


def bound_query_time(db: Session, timeout_ms: int) -> None:

    try:
        db.execute(text(f"SET LOCAL statement_timeout = {int(timeout_ms)}"))
    except Exception:
        logger.debug("db.statement_timeout_unavailable", exc_info=True)


#: SQLSTATE `query_canceled`. Postgres raises it for BOTH a `statement_timeout`
#: and a manual cancel, and from the client's seat the two are indistinguishable.
QUERY_CANCELED_SQLSTATE = "57014"


def query_canceled(exc: BaseException) -> bool:

    orig = getattr(exc, "orig", None)
    state = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return state == QUERY_CANCELED_SQLSTATE
