import logging
import os
import secrets as _secrets
from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

INSECURE_DEFAULT_AUTH_SECRET = "dev-insecure-change-me"

#: The APP_BASE_URL nobody sets. Kept as a named constant because the point of
#: it is being RECOGNISABLE later — see `Settings.public_base_url`.
DEV_BASE_URL = "http://localhost:3000"


def data_dir() -> Path:
    """Where a local install keeps everything it owns: the database and the
    generated secrets. Copying this folder is a complete backup."""

    return Path(os.environ.get("SWIFTFIT_DATA_DIR") or "./data").expanduser().resolve()


def _default_database_url() -> str:
    return f"sqlite:///{data_dir() / 'swiftfit.db'}"


def ensure_local_secrets() -> None:
    """Generate AUTH_SECRET and SECRETS_KEY once, into `<data>/secrets.env`.

    Nobody running this on a laptop should have to invent a signing key. An
    explicit environment value always wins; otherwise the saved file is read,
    and only when that is missing are fresh values written. SECRETS_KEY
    encrypts the AI provider keys saved in Settings, so losing this file makes
    them unreadable (they can simply be entered again).
    """

    if os.environ.get("AUTH_SECRET"):
        return
    path = data_dir() / "secrets.env"
    if not path.exists():
        from cryptography.fernet import Fernet

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "# Generated on first start. Keep it with swiftfit.db; do not share it.\n"
            f"AUTH_SECRET={_secrets.token_urlsafe(48)}\n"
            f"SECRETS_KEY={Fernet.generate_key().decode('ascii')}\n"
        )
        try:
            path.chmod(0o600)
        except OSError:
            pass
    for line in path.read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep and not key.startswith("#") and key.strip() and not os.environ.get(key.strip()):
            os.environ[key.strip()] = value.strip()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = Field(default_factory=_default_database_url, alias="DATABASE_URL")
    #: OFF: the API answers only to localhost names (see app/core/local_guard.py).
    #: Turn on only behind your own authenticating reverse proxy: there is no login.
    allow_remote: bool = Field(default=False, alias="SWIFTFIT_ALLOW_REMOTE")
    #: Extra Host names that count as local, comma separated (docker-compose
    #: sets `backend`, the service name the frontend reaches it by).
    allowed_hosts: str = Field(default="", alias="SWIFTFIT_ALLOWED_HOSTS")
    auth_secret: str = Field(default=INSECURE_DEFAULT_AUTH_SECRET, alias="AUTH_SECRET")
    auth_token_hours: int = Field(default=720, alias="AUTH_TOKEN_HOURS")
    auth_cookie_secure: bool = Field(default=True, alias="AUTH_COOKIE_SECURE")
    #: `lax`, NOT `none`, AND THE CHANGE IS THE WHOLE FIX FOR CSRF HERE.
    #:
    #: `none` means the cookie rides every cross-site request, and
    #: `get_current_user` accepts the cookie as a full session — so any page on
    #: the internet could POST to this API and act as a signed-in visitor. The
    #: app has roughly twenty state-changing POSTs that take no JSON body
    #: (`/api/workspace/matches/rebuild`, `/matches/{id}/reject`,
    #: `/resume/undo`, `/runs/{id}/cancel` …), and a plain cross-site form
    #: reaches all of them without a preflight to stop it.
    #:
    #: NOTHING BREAKS, because nothing in production authenticates with this
    #: cookie. The browser talks to `/api/*` on its own origin and the Next
    #: proxy forwards an ALLOWLIST of headers that does not include `cookie`
    #: (app/api/[...path]/route.ts), so the backend has never seen it from a
    #: real user; the credential that works is the bearer token in
    #: `localStorage`. `none` was left over from the era when the frontend was
    #: hosted separately and the browser did call a different origin directly.
    #:
    #: Kept as a cookie at all — rather than deleted — because a deployment that
    #: sets NEXT_PUBLIC_API_BASE puts the browser back on a cross-origin API,
    #: and `lax` is the setting that is correct in both topologies.
    auth_cookie_samesite: str = Field(default="lax", alias="AUTH_COOKIE_SAMESITE")
    frontend_origins: str = Field(default="http://localhost:3000,http://127.0.0.1:3000", alias="FRONTEND_ORIGINS")

    environment: str = Field(default="development", alias="ENVIRONMENT")

    app_role: str = Field(default="all", alias="APP_ROLE")

    secrets_key: Optional[str] = Field(default=None, alias="SECRETS_KEY")

    #: CONNECTION BUDGET. `DATABASE_URL` points at the PostgreSQL on this box,
    #: so these are real backends now rather than client connections into a
    #: pooler — each one costs the server a process and its work_mem, and the
    #: box-wide total is what has to stay under `max_connections`:
    #:
    #:     web_machines x WEB_CONCURRENCY x (pool_size + max_overflow)
    #:   + worker_machines x WORKER_CONCURRENCY-ish x (pool_size + max_overflow)
    #:
    #: At 6 web machines x 2 uvicorn workers x 20 plus 4 worker machines x 20
    #: that is 320. Write the arithmetic down when either count changes; the
    #: failure mode of getting it wrong is NOT a pool that silently queues —
    #: it is a pool that queues for `db_pool_timeout_seconds` and then RAISES,
    #: which reached users as "Internal server error". See
    #: `THREAD_TO_CONNECTION_RATIO` and the check in `validate_runtime_settings`.
    #:
    #: 20+20 rather than 10+10 so the DEFAULTS are a coherent pair with
    #: `threadpool_tokens` below. The old default was chosen against a fleet
    #: wide enough to spread the load; a deployment that sets no environment at
    #: all should not be born saturating its own pool.
    db_pool_size: int = Field(default=20, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(default=20, alias="DB_MAX_OVERFLOW")
    db_pool_recycle_seconds: int = Field(default=1800, alias="DB_POOL_RECYCLE_SECONDS")
    #: FIVE SECONDS, NOT THIRTY. A request that has waited five seconds for a
    #: connection should fail fast so the client can retry against another
    #: machine. Waiting thirty holds an anyio threadpool slot the whole time,
    #: which turns one saturated pool into a saturated process.
    db_pool_timeout_seconds: int = Field(default=5, alias="DB_POOL_TIMEOUT_SECONDS")

    #: Statement-level bound for SQL the public surface runs. The public path
    #: is the one place strangers choose both the URL and the moment, and a
    #: slow page holds a pooled connection for its whole duration — measured
    #: on `skills/microsoft-excel/chicago/jobs`, the live facet fallbacks took
    #: 48.3s + 4.0s on top of a 2.0s listing, so ~7 concurrent crawler hits
    #: exhausted the whole 10+10 pool and every other route started failing on
    #: the checkout timeout. `SET LOCAL` scopes the bound to the request's
    #: transaction, so the pooled connection comes back untouched; the facet
    #: queries that can exceed it degrade to an empty section instead of a 500.
    public_statement_timeout_ms: int = Field(default=5000, alias="PUBLIC_STATEMENT_TIMEOUT_MS")
    #: How many page renders ONE web process admits at once. The excess is
    #: refused with a 503 before it touches the pool, which is what keeps a
    #: crawler walking 100k pages from starving the signed-in routes that
    #: share the same 10+10 pool. Sits well below the pool size on purpose.
    public_max_concurrent_pages: int = Field(default=16, alias="PUBLIC_MAX_CONCURRENT_PAGES")

    #: How many sync operations one web process may run at once. FastAPI runs
    #: every `def` route on anyio's threadpool, whose default is 40 — and
    #: BackgroundTasks share the same limiter, so before the work queue existed
    #: forty concurrent tailoring runs could deadlock every route in the
    #: process. Raising it is only safe because nothing long-running runs here
    #: any more; see app/worker.py.
    #:
    #: BOUNDED BY THE CONNECTION BUDGET, WHICH IS WHAT 200 IGNORED. Nearly every
    #: one of these requests holds a pooled connection for most of its life, so
    #: tokens far above `db_pool_size + db_max_overflow` do not buy concurrency:
    #: the surplus waits `db_pool_timeout_seconds` for a connection that is not
    #: coming and then fails. The limiter WAITS and the pool RAISES, so the
    #: limiter is the one that should bind. Kept comfortably above the pool so
    #: the part of a request spent outside a connection still overlaps.
    threadpool_tokens: int = Field(default=60, alias="THREADPOOL_TOKENS")

    #: How many queued runs ONE worker process executes concurrently. These are
    #: overwhelmingly provider-bound (a match build is ~12s, nearly all of it
    #: waiting on the reranker), so the useful number is well above the vCPU
    #: count and well below anything that would exhaust the pool above.
    worker_concurrency: int = Field(default=4, alias="WORKER_CONCURRENCY")
    #: How long a claim survives without a heartbeat. Longer than the gap
    #: between heartbeats by a wide margin, shorter than a user's patience.
    #: Which LANES this worker process serves, comma-separated
    #: (`interactive`, `generation`, `background`). Empty means all of them,
    #: which is the single-unit deployment and the test default.
    #:
    #: Separates interactive match rebuilds from multi-minute resume generation.
    #: A lane cannot be starved by work it does not serve.
    worker_lanes: str = Field(default="", alias="WORKER_LANES")

    #: Whether THIS worker process owns the singleton housekeeping: the
    #: scheduler, the startup stale-run reap, and the vector-index warm loop.
    #:
    #: EXACTLY ONE PROCESS MUST HAVE IT. Splitting the worker into lane units
    #: multiplies the process count, and `start_scheduler` in three processes
    #: is three copies of every scheduled job — which is not a slow queue, it
    #: is duplicated work with nothing to tell you it is happening. Defaults to
    #: true so the single-unit deployment keeps working unchanged; the extra
    #: lane units set it to 0. `tests/test_vps_deploy_config.py` checks the
    #: shipped units agree on which one it is.
    worker_housekeeping: bool = Field(default=True, alias="WORKER_HOUSEKEEPING")

    #: THE LITE DEPLOYMENT: one machine, a Neon free-tier database, no corpus.
    #: See LITE.md. When on, the API process also runs the queue worker
    #: in-process, and nothing touches the database on a timer while nobody is
    #: using the app, so Neon's compute can scale to zero:
    #:
    #:   * the worker waits on a wake signal raised by any committed write to
    #:     `agent_runs` in this process, instead of polling every
    #:     WORKER_POLL_SECONDS (each empty poll is a query that keeps Neon awake);
    #:   * the corpus/vector warm loops do not start;
    #:   * the reaper runs only while this process has runs in flight.
    #:
    #: Requires APP_ROLE=all and a single uvicorn worker (WEB_CONCURRENCY=1):
    #: the wake signal is process-local.
    lite_mode: bool = Field(default=True, alias="LITE_MODE")
    #: The longest an idle lite worker waits before checking the queue anyway.
    #: A safety net for work that becomes claimable without a write in this
    #: process (a `available_at` retry deferral, a row inserted by hand). Each
    #: check wakes Neon for its 5-minute suspend window, so keep it long.
    lite_idle_wait_seconds: float = Field(default=3600.0, alias="LITE_IDLE_WAIT_SECONDS")
    #: Postgres `idle_session_timeout` for the lite app's connections. Neon
    #: will not suspend a compute while any connection is open, idle or not,
    #: so pooled connections must be closed soon after the last query. 0
    #: disables. See app/db.py.
    lite_idle_session_timeout_ms: int = Field(default=60_000, alias="LITE_IDLE_SESSION_TIMEOUT_MS")

    #: CROSS-PROCESS CONCURRENCY BUDGET FOR MODEL PROVIDERS, per account.
    #:
    #: Nothing bounded this before. Four worker slots, any of which can fan a
    #: rerank out to `RERANK_MAX_WORKERS` threads, put sixteen calls in flight
    #: against one provider account — and the answer was 429s, which the retry
    #: loop absorbed until a required tailoring stage gave up and requeued the
    #: whole run. The visible symptom was resumes getting worse when several
    #: were generated at once; the cause was concurrency nobody had chosen.
    #:
    #: The right number is a property of the ACCOUNT, not of this app, so the
    #: default is deliberately conservative and the per-provider override is
    #: where a real tier gets expressed.
    llm_gate_enabled: bool = Field(default=True, alias="LLM_GATE_ENABLED")
    llm_max_concurrent_calls: int = Field(default=8, alias="LLM_MAX_CONCURRENT_CALLS")
    #: `name=n,name=n`, e.g. `openrouter=12,anthropic=4`.
    llm_max_concurrent_calls_by_provider: str = Field(
        default="", alias="LLM_MAX_CONCURRENT_CALLS_BY_PROVIDER"
    )
    #: How long a call waits for a permit before going ahead without one.
    #: Waiting IS the product here — a call that starts a second late and
    #: succeeds beats one that starts now and is rate-limited into a whole-run
    #: retry — but an unbounded wait would just move the queue, so it is capped
    #: and the gate fails open past it.
    llm_gate_wait_seconds: float = Field(default=20.0, alias="LLM_GATE_WAIT_SECONDS")
    #: THE PROACTIVE TOKEN BUDGET, in tokens-per-minute per provider account.
    #: `name=n,name=n`, e.g. `openai=200000,openrouter=120000`. A budget names a
    #: call's estimated token cost (max_tokens) and reserves it before the call,
    #: so the fleet cannot collectively exceed the account's TPM — which is what
    #: the concurrency gate (8 calls) alone could do, since 8 calls of ~16k
    #: tokens each pass 200k TPM by themselves. Empty (the default) keeps the
    #: concurrency-only gate, which is correct until an operator states the
    #: account's real tier.
    llm_tokens_per_minute_by_provider: str = Field(
        default="", alias="LLM_TOKENS_PER_MINUTE_BY_PROVIDER"
    )
    #: THE PROACTIVE REQUEST BUDGET, in requests-per-minute per provider account.
    #: `name=n,name=n`, e.g. `openai=500`. The 10-resume live test (2026-09-28)
    #: showed the account 429'd with 1–11s retry-after — a REQUESTS-per-minute
    #: ceiling the token bucket alone never throttles. Reserving one request per
    #: call against this stops the fleet from exceeding the account's RPM. Empty
    #: (the default) leaves request admission inert, like the token bucket.
    llm_requests_per_minute_by_provider: str = Field(
        default="", alias="LLM_REQUESTS_PER_MINUTE_BY_PROVIDER"
    )

    #: PER-USER CONCURRENCY BUDGET, PER LANE. See `run_lanes.per_user_limit`
    #: for what this replaced and why a single number was the wrong shape.
    #:
    #: Interactive stays at 1 because the database already enforces it — one
    #: live run per user per singleton kind — so raising it buys nothing.
    user_max_concurrent_interactive: int = Field(
        default=1, alias="USER_MAX_CONCURRENT_INTERACTIVE"
    )
    #: THREE. A batch of tailoring runs is the case this exists for, and three
    #: is enough to make it feel parallel without one account taking every
    #: generation slot. This was briefly 1 after the 10-resume live test
    #: (2026-09-28) showed three-at-once thrashed the provider's rate limit and
    #: shipped under-filled resumes; the account tier has since been upgraded, so
    #: the ceiling is back at three. If quality under contention regresses again,
    #: drop this to 1 (or state the account's RPM via
    #: `LLM_REQUESTS_PER_MINUTE_BY_PROVIDER`) rather than re-racing the same
    #: 429 storm.
    user_max_concurrent_generation: int = Field(
        default=3, alias="USER_MAX_CONCURRENT_GENERATION"
    )
    user_max_concurrent_background: int = Field(
        default=1, alias="USER_MAX_CONCURRENT_BACKGROUND"
    )

    worker_lease_seconds: int = Field(default=180, alias="WORKER_LEASE_SECONDS")
    #: How often a running job extends its own lease.
    worker_heartbeat_seconds: int = Field(default=30, alias="WORKER_HEARTBEAT_SECONDS")
    #: How long an idle worker waits before asking for work again. Short enough
    #: that a queued build starts promptly, long enough that an idle fleet does
    #: not keep serverless Postgres awake on its own.
    worker_poll_seconds: float = Field(default=2.0, alias="WORKER_POLL_SECONDS")
    #: What that becomes inside the quiet window. Ten times longer, so an idle
    #: fleet issues a tenth of the write transactions overnight; the cost is
    #: that a run queued at 04:00 waits up to this long to start.
    worker_idle_poll_seconds: float = Field(
        default=20.0, alias="WORKER_IDLE_POLL_SECONDS"
    )

    #: The hours nobody is here, as "HH:MM" in `quiet_hours_tz`. Inside them the
    #: vector-index warm probe stops and the queue poll slows — see
    #: `app/services/runs/quiet_hours.py` for what that does and does not buy.
    #:
    #: Set both to the same value to disable. The default window is deliberately
    #: narrow and squarely overnight for the market this serves: the risk of
    #: getting it wrong is a slower first search for somebody awake at 3am, and
    #: widening it is an operator's call to make against their own traffic.
    quiet_hours_start: str = Field(default="01:00", alias="QUIET_HOURS_START")
    quiet_hours_end: str = Field(default="07:00", alias="QUIET_HOURS_END")
    quiet_hours_tz: str = Field(default="America/Toronto", alias="QUIET_HOURS_TZ")
    #: How many times a run may be reclaimed after its lease expires before it
    #: is failed for good. An OOM-killed worker should cost seconds, not a run;
    #: a run that reliably kills its worker should not do so forever.
    worker_max_attempts: int = Field(default=3, alias="WORKER_MAX_ATTEMPTS")
    #: Queue depth per kind past which the API stops accepting new work of that
    #: kind and says so. Without it, a burst enqueues an hour of work that
    #: nobody is still waiting for by the time a worker reaches it.
    queue_max_depth: int = Field(default=2000, alias="QUEUE_MAX_DEPTH")

    #: ABSOLUTE DEADLINES PER LANE. A run is failed when its `deadline_at`
    #: passes, never when it has merely waited in the queue. Generation is the
    #: longest: a tailoring run is minutes of model and layout work plus
    #: provider deferrals. Interactive is short — somebody is watching. See
    #: `run_lanes.deadline_for`.
    run_deadline_generation_minutes: int = Field(
        default=45, alias="RUN_DEADLINE_GENERATION_MINUTES"
    )
    run_deadline_interactive_minutes: int = Field(
        default=5, alias="RUN_DEADLINE_INTERACTIVE_MINUTES"
    )
    run_deadline_background_hours: int = Field(
        default=6, alias="RUN_DEADLINE_BACKGROUND_HOURS"
    )
    #: How many times a run may be deferred for a provider rate limit before it
    #: is failed. Rate-limit deferrals never count toward `worker_max_attempts`;
    #: this is the bound that stops a provider outage from deferring a run
    #: forever. With a 60s token window this is about twelve minutes of waiting.
    run_max_rate_limit_deferrals: int = Field(
        default=12, alias="RUN_MAX_RATE_LIMIT_DEFERRALS"
    )

    #: Where this app lives, for the absolute URLs we hand to somebody else to
    #: send a browser back to. Read through `public_base_url`, never directly —
    #: the default below is a dev value and shipping it is silent breakage, not
    #: a visible failure.
    app_base_url: str = Field(default=DEV_BASE_URL, alias="APP_BASE_URL")

    anthropic_api_key: Optional[str] = Field(default=None, alias="ANTHROPIC_API_KEY")
    openai_api_key: Optional[str] = Field(default=None, alias="OPENAI_API_KEY")
    groq_api_key: Optional[str] = Field(default=None, alias="GROQ_API_KEY")
    openrouter_api_key: Optional[str] = Field(default=None, alias="OPENROUTER_API_KEY")

    #: RESOLVING A LINK NOBODY IS ALLOWED TO OPEN.
    #:
    #: Indeed answers every automated client — measured 2026-09-12: a plain
    #: request gets 401/403, headless Chromium is sent to a sign-in wall, and
    #: a full browser gets "Additional Verification Required". So its pages
    #: cannot be read, by us or by anything else we could build.
    #:
    #: What CAN be read is a search engine's index OF that page, which carries
    #: the title — "Role - Employer - City, ST - Indeed.com" — and that is
    #: enough to find the posting on the employer's own board, where the real
    #: description is. `shared_posting.title_for_link` is the caller.
    #:
    #: Unset means the feature is simply off: a share still resolves from
    #: whatever text came with it, and the screenshot reader is untouched.
    search_api_url: str = Field(
        default="https://api.search.brave.com/res/v1/web/search",
        alias="SEARCH_API_URL",
    )
    search_api_key: Optional[str] = Field(default=None, alias="SEARCH_API_KEY")
    deepseek_api_key: Optional[str] = Field(default=None, alias="DEEPSEEK_API_KEY")
    deepinfra_api_key: Optional[str] = Field(default=None, alias="DEEPINFRA_API_KEY")
    selfhost_api_key: Optional[str] = Field(default=None, alias="SELFHOST_API_KEY")
    selfhost_base_url: Optional[str] = Field(default=None, alias="SELFHOST_BASE_URL")
    # Cloudflare Workers AI, for SMALL-SCALE Qwen3-0.6B embeddings (queries,
    # profile texts, the odd posting). Bulk document embedding stays on the
    # post-crawl GPU Pod. The Admin Console's `cloudflare` slot overrides both.
    cloudflare_api_token: Optional[str] = Field(default=None, alias="CLOUDFLARE_API_TOKEN")
    cloudflare_account_id: Optional[str] = Field(default=None, alias="CLOUDFLARE_ACCOUNT_ID")
    embeddings_api_key: Optional[str] = Field(default=None, alias="EMBEDDINGS_API_KEY")

    admin_emails: str = Field(default="", alias="ADMIN_EMAILS")

    #: Extra hosts a USER-SUPPLIED `llm_config["baseUrl"]` may name, comma
    #: separated. Empty by default, which is the safe posture: the allowlist in
    #: `app/services/llm.py` already carries every provider this app ships with,
    #: and there is no user-facing base-URL field in the product. Set this only
    #: for a deployment whose users genuinely bring their own endpoint — and
    #: note that anything added here becomes a host any signed-in account can
    #: make this service POST to.
    user_llm_base_url_hosts: str = Field(default="", alias="USER_LLM_BASE_URL_HOSTS")

    default_provider: str = Field(default="anthropic", alias="DEFAULT_LLM_PROVIDER")
    default_model: str = Field(default="claude-sonnet-5", alias="DEFAULT_LLM_MODEL")
    fallback_provider: Optional[str] = Field(default=None, alias="FALLBACK_LLM_PROVIDER")
    fallback_model: Optional[str] = Field(default=None, alias="FALLBACK_LLM_MODEL")

    #: The corpus document version THIS service reads. Written by the Admin
    #: repository's ingest pipeline; nothing here increments it.
    corpus_active_document_version: int = Field(
        default=0, alias="CORPUS_ACTIVE_DOCUMENT_VERSION"
    )
    embeddings_batch_size: int = Field(default=32, alias="EMBEDDINGS_BATCH_SIZE")
    embeddings_concurrency: int = Field(default=16, alias="EMBEDDINGS_CONCURRENCY")

    #: RATE LIMITING. Off by default so the test suite and local dev are
    #: unaffected, and turned on in production by environment. The limits
    #: themselves live in app/services/rate_limit.py as named policies — this
    #: is only the switch and the two escape hatches an incident needs.
    rate_limit_enabled: bool = Field(default=False, alias="RATE_LIMIT_ENABLED")
    #: Multiplies every policy's allowance. 2.0 doubles every limit without a
    #: deploy; 0 is not permitted (use RATE_LIMIT_ENABLED=false).
    rate_limit_scale: float = Field(default=1.0, alias="RATE_LIMIT_SCALE")
    #: Header carrying the caller's real IP. Traffic reaches the app either
    #: through Fly's proxy or through the Next.js proxy, and both prepend to
    #: X-Forwarded-For; the LEFTMOST entry is the only one worth reading and it
    #: is still client-controlled, which is why IP limits are always paired
    #: with an identity limit rather than trusted alone.
    rate_limit_ip_header: str = Field(default="x-forwarded-for", alias="RATE_LIMIT_IP_HEADER")
    #: PER-POLICY OVERRIDES, as "name=count" pairs ("auto_apply=200"). The
    #: blunt instrument is `rate_limit_scale`, which multiplies EVERY policy at
    #: once — wrong when one policy's number is the thing under test, because
    #: raising the queue allowance would also raise every guard around it. This
    #: raises exactly the named policies and leaves the rest of the posture
    #: where it was. Operator-only, like everything else in this block.
    rate_limit_policy_overrides: str = Field(default="", alias="RATE_LIMIT_POLICY_OVERRIDES")
    #: ACCOUNTS EXEMPT FROM RATE LIMITING, comma-separated. For a seeded demo or
    #: end-to-end account that has to drive far more runs than a person ever
    #: would — during a sweep of the ATS boards, one pass IS the whole hourly
    #: queue budget. Matched case-insensitively against the AUTHENTICATED user's
    #: email, which comes from the database rather than the request, so it
    #: cannot be claimed by a caller. Empty by default: with no value set,
    #: nothing is exempt and the posture is exactly what it was.
    rate_limit_exempt_emails: str = Field(default="", alias="RATE_LIMIT_EXEMPT_EMAILS")

    allow_user_stdio_mcp: bool = Field(default=False, alias="ALLOW_USER_STDIO_MCP")
    #: Whether a user's `llm_config` may name REMOTE MCP servers. False, like
    #: its stdio sibling above, and for a related reason: the URL is chosen by
    #: whoever wrote the config, so switching this on lets any signed-in account
    #: decide which host this service connects to and which tools reach the
    #: agent loop. See app/core/mcp_registry.py.
    allow_user_mcp_servers: bool = Field(default=False, alias="ALLOW_USER_MCP_SERVERS")
    #: Whether this deployment serves the ASSISTANT CONNECTOR: the MCP endpoint
    #: at `/mcp` and its OAuth server, through which Claude, ChatGPT or any MCP
    #: host drives the local account from a chat. On by default; it answers
    #: only to localhost like everything else.
    allow_assistant_connector: bool = Field(default=True, alias="ALLOW_ASSISTANT_CONNECTOR")
    #: This API's own public origin. The connector's OAuth issuer and resource
    #: identifiers are built from it, and a host checks them against the URL it
    #: connected to, so it must be the address a host reaches — not the
    #: frontend's (that is `APP_BASE_URL`), and not a loopback.
    public_api_url: str = Field(default="http://localhost:8000", alias="PUBLIC_API_URL")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    debug_agent_trace: bool = Field(default=False, alias="DEBUG_AGENT_TRACE")
    sql_echo: bool = Field(default=False, alias="SQL_ECHO")

    data_retention_enabled: bool = Field(default=True, alias="DATA_RETENTION_ENABLED")
    agent_trace_retention_days: int = Field(default=1, alias="AGENT_TRACE_RETENTION_DAYS")
    agent_event_retention_days: int = Field(default=1, alias="AGENT_EVENT_RETENTION_DAYS")
    agent_artifact_retention_days: int = Field(default=1, alias="AGENT_ARTIFACT_RETENTION_DAYS")
    #: The cross-section selection REPLAY artifacts survive on a longer clock than
    #: the ordinary trace artifacts, so a bad tailoring run can be frozen into a
    #: regression fixture before it ages out — but NOT indefinitely: this is
    #: benchmark retention, not permanent storage of resumes and job descriptions.
    #: `positioning_plan`, `draft_resume` and `post_polish_resume` are the set the
    #: replay harness needed, and are still held on this longer clock;
    #: `final_resume` keeps its own, separate policy in `data_retention`.
    agent_replay_artifact_retention_days: int = Field(
        default=30, alias="AGENT_REPLAY_ARTIFACT_RETENTION_DAYS"
    )
    automated_run_retention_days: int = Field(default=1, alias="AUTOMATED_RUN_RETENTION_DAYS")
    search_retention_days: int = Field(default=1, alias="SEARCH_RETENTION_DAYS")
    untracked_job_retention_days: int = Field(default=1, alias="UNTRACKED_JOB_RETENTION_DAYS")
    #: Raw behavioural events. Long enough to answer a question about last
    #: quarter, short enough that the log stays a log. The CONCLUSIONS drawn
    #: from these rows — `user_posting_signals`, and any rollup that follows —
    #: are not on this clock and are never deleted here. That asymmetry is the
    #: whole two-layer design: the evidence expires, the state does not.
    user_event_retention_days: int = Field(default=90, alias="USER_EVENT_RETENTION_DAYS")

    @property
    def allowed_host_names(self) -> set[str]:
        return {h.strip().lower() for h in self.allowed_hosts.split(",") if h.strip()}

    @property
    def cors_origins(self) -> list[str]:
        return [item.strip() for item in self.frontend_origins.split(",") if item.strip()]

    @property
    def public_base_url(self) -> str:

        explicit = (self.app_base_url or "").strip()
        if explicit and explicit != DEV_BASE_URL:
            return explicit
        origins = self.cors_origins
        return origins[0] if origins else explicit

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() in {"production", "prod"}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    ensure_local_secrets()
    return Settings()


#: How far `THREADPOOL_TOKENS` may exceed the connection budget before the
#: mismatch is worth saying out loud. Not 1.0: some of a request's life is spent
#: outside a connection — parsing, serialising, waiting on a provider — so a
#: modest surplus of threads is useful rather than wasted. An order of magnitude
#: is not a margin, it is a different plan.
THREAD_TO_CONNECTION_RATIO = 2.0


def validate_runtime_settings() -> None:

    settings = get_settings()

    from app.services.machine_role import VALID_ROLES

    role = (settings.app_role or "").strip().lower()
    if role not in VALID_ROLES:
        raise RuntimeError(
            f"APP_ROLE={settings.app_role!r} is not one of {sorted(VALID_ROLES)}."
        )

    # LITE RUNS THE WORKER INSIDE THE API PROCESS, so it needs the role that
    # permits both. Any other role would serve requests that enqueue runs while
    # nothing ever executes them — a spinner, not an error.
    if settings.lite_mode and role != "all":
        raise RuntimeError(
            f"LITE_MODE needs APP_ROLE=all (got {settings.app_role!r}): the lite "
            "deployment's single process serves requests AND executes queued runs."
        )

    if settings.auth_secret == INSECURE_DEFAULT_AUTH_SECRET:
        message = (
            "AUTH_SECRET is unset — using the shared insecure default. Session "
            "tokens can be forged for any account. Set a strong AUTH_SECRET."
        )
        if settings.is_production:
            raise RuntimeError(message)
        logger.warning("config.insecure_auth_secret %s", message)

    _warn_on_concurrency_budget(settings)


def _warn_on_concurrency_budget(settings) -> None:

    connection_budget = settings.db_pool_size + settings.db_max_overflow
    if settings.threadpool_tokens > connection_budget * THREAD_TO_CONNECTION_RATIO:
        logger.warning(
            "config.concurrency_budget_mismatch threadpool_tokens=%s "
            "db_connections=%s (pool=%s overflow=%s) — up to %s concurrent "
            "requests can only queue for a connection and then fail with a "
            "checkout timeout. Raise DB_POOL_SIZE/DB_MAX_OVERFLOW or lower "
            "THREADPOOL_TOKENS.",
            settings.threadpool_tokens,
            connection_budget,
            settings.db_pool_size,
            settings.db_max_overflow,
            settings.threadpool_tokens - connection_budget,
        )
