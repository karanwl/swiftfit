"""The admin console's panel routes, served by the lite Backend.

LITE ONLY. On the full stack these routes live in the separately deployed
Admin service (`Agentic_resume Admin`, app/api/admin.py), and the frontend
proxy sends /api/admin/* there via AGENTIC_RESUME_ADMIN_API_BASE. The lite
deployment has no Admin service, so the frontend leaves that variable unset
(the proxy then falls back to this backend) and this router answers instead.

Only the panels that still mean something without a corpus are here:

  * settings      — provider keys, base URLs, model routing per task
  * tailor-runs   — every stage of a tailoring run, for diagnosing output
  * leases        — scheduler leases, and releasing a stuck one

The crawl, discovery, corpus, SEO-census, schedule and queue routes are not
ported: their pipeline does not run here.

The bodies are copied verbatim from the Admin repo at 58c7afb so the frontend's
contract is unchanged. Differences, all deliberate:
  * `job_search` in GET /settings is always {} (Backend's runtime_config has
    no job-search key; the Job search API panel is removed in lite).
  * lease release is an inline UPDATE (Backend has no db_leases module).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import desc, select, update
from sqlalchemy.orm import Session

from app.auth import require_admin
from app.core.config import get_settings
from app.db import get_db
from app.models.tables import AgentArtifact, AgentEvent, AgentRun, SchedulerLease, User
from app.services import runtime_config
from app.services.metering import pricing
from app.services.runs.tailor_run_audit import build_tailor_run_audit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin", tags=["admin"])

PROVIDERS = ("anthropic", "openai", "groq", "openrouter", "deepseek", "deepinfra", "selfhost")

#: Cloudflare Workers AI: small-scale Qwen3-0.6B embeddings (queries, profile
#: texts, the odd posting) for the user service. NOT an LLM provider, so it is
#: a key slot without being routable. Its "endpoint" is the account-scoped API
#: base, which is how the account ID is supplied.
CLOUDFLARE_SLOT = "cloudflare"
CLOUDFLARE_BASE = "https://api.cloudflare.com/client/v4/accounts/"

KEY_SLOTS = PROVIDERS + (runtime_config.EMBEDDINGS_KEY_SLOT, CLOUDFLARE_SLOT)
ENDPOINT_SLOTS = tuple(pricing.BASE_URL_REQUIRED_PROVIDERS) + (CLOUDFLARE_SLOT,)

TASKS = (
    "_default",
    "chat",
    "job_fit",
    "query_expansion",
    "job_rerank",
    "resume_parsing",
    "resume_tailoring",
    "resume_revision",
    "career_suggestions",
    "interview_prep",
)

def _reasoning_capable(provider: str, model: str) -> bool:

    from app.services.llm import is_openai_reasoning_model

    if provider in ("deepseek", "deepinfra", "selfhost"):
        return True
    return provider == "openai" and is_openai_reasoning_model(model)

def _key_status() -> list[dict[str, Any]]:

    settings = get_settings()
    env_keys = {
        "anthropic": settings.anthropic_api_key,
        "openai": settings.openai_api_key,
        "groq": settings.groq_api_key,
        "openrouter": settings.openrouter_api_key,
        "deepseek": settings.deepseek_api_key,
        "deepinfra": settings.deepinfra_api_key,
        "selfhost": settings.selfhost_api_key,
    }
    rows = []
    for provider in PROVIDERS:
        stored = runtime_config.api_key_override(provider)
        from_env = bool(env_keys.get(provider))
        row = {
            "provider": provider,
            "configured": bool(stored) or from_env,
            "source": "admin" if stored else ("env" if from_env else "none"),
        }
        if provider in pricing.BASE_URL_REQUIRED_PROVIDERS:
            row["base_url"] = pricing.server_base_url_for(provider) or ""
            row["routable"] = pricing.server_route_usable(provider)
        rows.append(row)
    return rows


def _live_routes(stored: Any) -> dict[str, dict[str, dict[str, Any]]]:

    if not isinstance(stored, dict):
        return {}
    live: dict[str, dict[str, dict[str, Any]]] = {}
    for tier, tasks in stored.items():
        if tier not in pricing.TIERS or not isinstance(tasks, dict):
            continue
        kept = {
            task: entry
            for task, entry in tasks.items()
            if task in TASKS and isinstance(entry, dict)
        }
        if kept:
            live[tier] = kept
    return live

@router.get("/settings")
def get_admin_settings(
    admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> dict:

    stored = runtime_config.read_settings(db)
    return {
        "admin": admin.email,
        "tasks": list(TASKS),
        "providers": list(PROVIDERS),
        "tiers": list(pricing.TIERS),
        "key_slots": list(KEY_SLOTS),
        "routes": _live_routes(stored.get(runtime_config.ROUTES_KEY)),
        "default_route": stored.get(runtime_config.DEFAULT_ROUTE_KEY) or {},
        "job_search": {},
        "env_default": {
            "provider": get_settings().default_provider,
            "model": get_settings().default_model,
        },
        "defaults": {
            tier: {
                task: {"provider": route[0], "model": route[1]}
                for task, route in routes.items()
            }
            for tier, routes in pricing.TIER_ROUTES.items()
        },
        "effective": {
            tier: {
                task: dict(
                    zip(("provider", "model"), pricing.route_for(task, tier))
                ) | {"reasoning": pricing.reasoning_for(task, tier)}
                for task in TASKS
            }
            for tier in pricing.TIERS
        },
        "provider_keys": _key_status(),
    }

def _clean_routes(payload: Any) -> dict[str, dict[str, dict[str, Any]]]:

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="routes must be an object")
    cleaned: dict[str, dict[str, dict[str, Any]]] = {}
    for tier, tasks in payload.items():
        if tier not in pricing.TIERS:
            raise HTTPException(status_code=400, detail=f"Unknown tier: {tier}")
        if not isinstance(tasks, dict):
            raise HTTPException(status_code=400, detail=f"routes.{tier} must be an object")
        tier_out: dict[str, dict[str, Any]] = {}
        for task, entry in tasks.items():
            if task not in TASKS:
                raise HTTPException(status_code=400, detail=f"Unknown task: {task}")
            if not isinstance(entry, dict):
                raise HTTPException(status_code=400, detail=f"routes.{tier}.{task} must be an object")
            provider = str(entry.get("provider") or "").strip().lower()
            model = str(entry.get("model") or "").strip()
            reasoning = entry.get("reasoning")
            if provider and provider not in PROVIDERS:
                raise HTTPException(status_code=400, detail=f"Unknown provider: {provider}")
            if bool(provider) != bool(model):
                raise HTTPException(
                    status_code=400,
                    detail=f"{tier}/{task}: set both a provider and a model, or neither.",
                )
            out: dict[str, Any] = {}
            if provider:
                out["provider"] = provider
                out["model"] = model
            if reasoning is not None:
                out["reasoning"] = bool(reasoning)
            if out:
                tier_out[task] = out
        if tier_out:
            cleaned[tier] = tier_out
    return cleaned

@router.put("/settings/routes")
def put_routes(
    payload: dict, admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> dict:

    routes = _clean_routes(payload.get("routes"))
    runtime_config.write_setting(db, runtime_config.ROUTES_KEY, routes, updated_by=admin.email)
    db.commit()
    logger.info("admin.routes_updated by=%s tiers=%s", admin.email, sorted(routes))
    return get_admin_settings(admin=admin, db=db)

@router.put("/settings/default-route")
def put_default_route(
    payload: dict, admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> dict:

    entry = payload.get("default_route")
    if entry is None:
        entry = {}
    if not isinstance(entry, dict):
        raise HTTPException(status_code=400, detail="default_route must be an object")
    provider = str(entry.get("provider") or "").strip().lower()
    model = str(entry.get("model") or "").strip()
    reasoning = entry.get("reasoning")
    if provider and provider not in PROVIDERS:
        raise HTTPException(status_code=400, detail=f"Unknown provider: {provider}")
    if bool(provider) != bool(model):
        raise HTTPException(
            status_code=400,
            detail="Default model: set both a provider and a model, or neither.",
        )
    cleaned: dict[str, Any] = (
        {"provider": provider, "model": model} if provider else {}
    )
    if reasoning is not None:
        if not _reasoning_capable(provider, model):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Reasoning can only be set on a model that has it: any DeepSeek "
                    "model, or an OpenAI reasoning model such as gpt-5-nano."
                ),
            )
        cleaned["reasoning"] = bool(reasoning)
    runtime_config.write_setting(
        db, runtime_config.DEFAULT_ROUTE_KEY, cleaned, updated_by=admin.email
    )
    db.commit()
    logger.info(
        "admin.default_route_updated by=%s provider=%s model=%s reasoning=%s",
        admin.email,
        provider or "(cleared)",
        model or "(cleared)",
        cleaned.get("reasoning", "(provider default)"),
    )
    return get_admin_settings(admin=admin, db=db)

@router.put("/settings/provider-keys")
def put_provider_keys(
    payload: dict, admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> dict:

    incoming = payload.get("provider_keys")
    if not isinstance(incoming, dict):
        raise HTTPException(status_code=400, detail="provider_keys must be an object")
    unknown = set(incoming) - set(KEY_SLOTS)
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown provider(s): {', '.join(sorted(unknown))}")

    stored = dict(runtime_config.read_settings(db).get(runtime_config.PROVIDER_KEYS_KEY) or {})
    to_encrypt = {k: v for k, v in incoming.items() if str(v or "").strip()}
    cleared = [k for k, v in incoming.items() if not str(v or "").strip()]
    stored.update(runtime_config.encrypt_provider_keys(to_encrypt))
    for provider in cleared:
        stored.pop(provider, None)

    runtime_config.write_setting(
        db, runtime_config.PROVIDER_KEYS_KEY, stored, updated_by=admin.email
    )
    db.commit()
    logger.info(
        "admin.provider_keys_updated by=%s set=%s cleared=%s",
        admin.email, sorted(to_encrypt), sorted(cleared),
    )
    return get_admin_settings(admin=admin, db=db)


def _is_cloudflare_base(url: str) -> bool:

    if not url.startswith(CLOUDFLARE_BASE) or not url.endswith("/ai/v1"):
        return False
    account = url[len(CLOUDFLARE_BASE):-len("/ai/v1")]
    return bool(account) and account.isalnum()


@router.put("/settings/provider-base-urls")
def put_provider_base_urls(
    payload: dict, admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> dict:

    incoming = payload.get("provider_base_urls")
    if not isinstance(incoming, dict):
        raise HTTPException(status_code=400, detail="provider_base_urls must be an object")
    unknown = set(incoming) - set(ENDPOINT_SLOTS)
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"These providers do not take a base URL: {', '.join(sorted(unknown))}",
        )

    stored = dict(runtime_config.read_settings(db).get(runtime_config.PROVIDER_BASE_URLS_KEY) or {})
    to_set: dict[str, str] = {}
    cleared: list[str] = []
    for provider, value in incoming.items():
        url = str(value or "").strip().rstrip("/")
        if not url:
            cleared.append(provider)
            continue
        if not url.startswith(("http://", "https://")):
            raise HTTPException(
                status_code=400,
                detail=f"{provider}: base URL must start with http:// or https://",
            )
        if url.endswith("/chat/completions"):
            raise HTTPException(
                status_code=400,
                detail=f"{provider}: give the API base (…/v1), not the /chat/completions path",
            )
        if provider == CLOUDFLARE_SLOT and not _is_cloudflare_base(url):
            # Checked here rather than on the first failed query: a mistyped
            # endpoint would quietly push every query onto the CPU fallback.
            raise HTTPException(
                status_code=400,
                detail=(
                    "cloudflare: use https://api.cloudflare.com/client/v4/accounts/"
                    "<ACCOUNT_ID>/ai/v1"
                ),
            )
        to_set[provider] = url

    stored.update(to_set)
    for provider in cleared:
        stored.pop(provider, None)

    runtime_config.write_setting(
        db, runtime_config.PROVIDER_BASE_URLS_KEY, stored, updated_by=admin.email
    )
    db.commit()
    logger.info(
        "admin.provider_base_urls_updated by=%s set=%s cleared=%s",
        admin.email, sorted(to_set.items()), sorted(cleared),
    )
    return get_admin_settings(admin=admin, db=db)


@router.get("/leases")
def list_leases(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:


    now = datetime.now(timezone.utc)
    rows = db.execute(
        select(SchedulerLease).order_by(SchedulerLease.name)
    ).scalars().all()
    leases = []
    for row in rows:
        expires = row.lease_until
        if expires is not None and expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        held = bool(expires and expires > now)
        leases.append({
            "name": row.name,
            "held": held,
            "expires_at": expires.isoformat() if expires else None,
            "seconds_remaining": int((expires - now).total_seconds()) if held else 0,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        })
    return {"leases": leases, "held": sum(1 for row in leases if row["held"])}


@router.post("/leases/{name}/release")
def release_lease(
    name: str,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:

    key = str(name or "").strip()
    row = db.get(SchedulerLease, key)
    if row is None:
        raise HTTPException(status_code=404, detail=f"No lease named {key!r}.")
    db.execute(
        update(SchedulerLease)
        .where(SchedulerLease.name == key)
        .values(lease_until=datetime.now(timezone.utc))
    )
    db.commit()
    logger.warning("admin.lease_released by=%s name=%s", admin.email, key)
    return {"released": True, "name": key}


# ── Tailoring runs: every stage's output, for diagnosing sparse resumes ──────
#
# The web app (agentic-resume-backend) owns tailoring: the graph runs there and
# writes agent_runs / agent_artifacts into the SHARED database. This machine is
# the one the admin console talks to, so these read-only endpoints expose the
# same rows — the run, its event stream, and every stage artifact
# (draft_lint, post_polish_lint, fill_shortfall, fill_result, layout_fit,
# quality, final_resume) — so an operator can see WHY a resume shipped sparse:
# which pass cut it, whether the fill pass fired and why it was rejected, and
# what layout the fitter settled on.

TAILOR_RUNS_MAX = 100

#: `tailoring` runs on SwiftFit's own model API; `tailoring_external` is the
#: opt-in mode where a connected MCP assistant answers each model stage while
#: the same graph orders and validates them. Both are tailoring runs.
TAILOR_RUN_KINDS = ("tailoring", "tailoring_external")
EXTERNAL_KIND = "tailoring_external"

# READ-ONLY VIEW OF A USER-OWNED TABLE. The web app's migration 0128 creates
# `external_tailoring_steps`; the admin box must never own or create it, so it
# is declared on private metadata rather than `Base` (which tests create_all).
_handoff_metadata = sa.MetaData()
_handoff_steps = sa.Table(
    "external_tailoring_steps",
    _handoff_metadata,
    sa.Column("run_id", sa.String(64), primary_key=True),
    sa.Column("phase", sa.String(24)),
    sa.Column("version", sa.Integer),
    sa.Column("agent", sa.String(60)),
    sa.Column("request", sa.JSON),
    sa.Column("feedback", sa.Text),
    sa.Column("lease_until", sa.DateTime(timezone=True)),
    sa.Column("updated_at", sa.DateTime(timezone=True)),
)


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _handoff_rows(db: Session, run_ids: list[str], *, with_request: bool = False) -> dict[str, Any]:
    """The external handoff per run, or {} when unavailable.

    Missing (web app not yet migrated) or unreadable must not break the panel:
    the run itself is still worth showing, it just loses the handoff detail.
    """
    if not run_ids:
        return {}
    columns = [c for c in _handoff_steps.c if with_request or c.name != "request"]
    try:
        with db.begin_nested():
            rows = db.execute(select(*columns).where(_handoff_steps.c.run_id.in_(run_ids))).all()
    except Exception:  # noqa: BLE001 - observability must not break the panel
        logger.warning("admin.tailor_runs.handoff_unavailable", exc_info=True)
        return {}
    return {row.run_id: row for row in rows}


def _execution(run: AgentRun, handoff: Any) -> dict:
    """Who executes the model stages, and what this run is waiting on."""
    if run.kind != EXTERNAL_KIND:
        return {"executor": "swiftfit_api", "label": "SwiftFit model API"}
    info: dict[str, Any] = {"executor": "connected_agent", "label": "Connected assistant (MCP)"}
    if handoff is None:
        info["handoff"] = None
        return info
    phase = handoff.phase or ""
    waiting = run.status == "running" and phase == "waiting"
    info["handoff"] = {
        "phase": phase,
        "waiting_for_agent": waiting,
        "current_stage": handoff.agent or None,
        "version": handoff.version,
        "feedback": handoff.feedback or None,
        "last_activity_at": _iso(handoff.updated_at),
        "lease_until": _iso(handoff.lease_until),
    }
    if waiting:
        info["status_label"] = "Waiting for connected agent"
    elif run.status == "running" and phase == "advancing":
        info["status_label"] = "Validating agent answer"
    return info


def _tailor_run_summary(run: AgentRun, email: str, handoff: Any = None) -> dict:
    result = run.result or {}
    layout = result.get("layout") or {}
    return {
        "id": run.id,
        "kind": run.kind,
        "execution": _execution(run, handoff),
        "status": run.status,
        "created_at": _iso(run.created_at),
        "updated_at": _iso(run.updated_at),
        "email": email,
        "role_title": run.role_title,
        "company": run.company,
        "job_url": run.job_url or None,
        "error": run.error or None,
        "layout_source": layout.get("source"),
        "font_size_pt": layout.get("font_size_pt"),
        "margin_vertical_in": layout.get("margin_vertical_in"),
        "margin_horizontal_in": layout.get("margin_horizontal_in"),
        "line_spacing": layout.get("line_spacing"),
        "estimated_pages": result.get("estimated_pages"),
        "estimated_page_count": result.get("estimated_page_count"),
        "page_budget": result.get("page_budget"),
        "over_budget": bool(result.get("over_budget")),
        # SHORT IS A VERDICT TOO. The panel used to infer it from a page-fill
        # threshold of its own, which is a second opinion about a question the
        # fitter already answers — and answers differently now that the layout
        # opens margins and leading before giving up on a sparse page.
        "under_filled": result.get("under_filled") if isinstance(result.get("under_filled"), bool) else None,
    }


@router.get("/tailor-runs")
def list_tailor_runs(
    limit: int = 30,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:

    rows = db.execute(
        select(AgentRun, User.email)
        .join(User, AgentRun.user_id == User.id)
        .where(AgentRun.kind.in_(TAILOR_RUN_KINDS))
        .order_by(desc(AgentRun.created_at))
        .limit(min(max(int(limit), 1), TAILOR_RUNS_MAX))
    ).all()
    # The list never carries stage prompts: they embed the person's resume and
    # posting. Only the detail view, opened on purpose, includes them.
    handoffs = _handoff_rows(db, [run.id for run, _ in rows if run.kind == EXTERNAL_KIND])
    return {"runs": [_tailor_run_summary(run, email, handoffs.get(run.id)) for run, email in rows]}


@router.get("/tailor-runs/{run_id}")
def get_tailor_run(
    run_id: str,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:

    run = db.get(AgentRun, run_id)
    if run is None or run.kind not in TAILOR_RUN_KINDS:
        raise HTTPException(status_code=404, detail="tailoring run not found")
    email = db.scalar(select(User.email).where(User.id == run.user_id)) or ""
    handoff = (
        _handoff_rows(db, [run.id], with_request=True).get(run.id)
        if run.kind == EXTERNAL_KIND else None
    )
    events = db.execute(
        select(AgentEvent).where(AgentEvent.run_id == run_id).order_by(AgentEvent.sequence)
    ).scalars().all()
    artifacts = db.execute(
        select(AgentArtifact).where(AgentArtifact.run_id == run_id).order_by(AgentArtifact.name)
    ).scalars().all()
    artifact_data = {artifact.name: artifact.data for artifact in artifacts}
    # SELECTION & ALLOCATION, derived from the rows already loaded above — the
    # same two queries, no per-artifact fetches, no model call, no write. A
    # derivation defect must never stop the run itself from opening, so it is
    # reported in place of the audit rather than as a 500.
    try:
        audit = build_tailor_run_audit(
            run.input,
            run.result,
            artifact_data,
            [
                {"agent": e.agent, "status": e.status, "message": e.message, "data": e.data or {}}
                for e in events
            ],
        )
    except Exception as exc:  # noqa: BLE001 - observability must not break the panel
        logger.exception("admin.tailor_run_audit.failed run_id=%s", run_id)
        audit = {"available": False, "error": f"{type(exc).__name__}: {exc}"}
    summary = _tailor_run_summary(run, email, handoff)
    stage_handoff = summary["execution"].get("handoff")
    if stage_handoff is not None and stage_handoff["waiting_for_agent"]:
        # The exact prompt the connected assistant is being asked to answer.
        stage_handoff["current_request"] = handoff.request or {}
    return {
        "run": summary,
        "result": run.result or {},
        "events": [
            {
                "sequence": event.sequence,
                "agent": event.agent,
                "status": event.status,
                "message": event.message,
                "data": event.data or {},
                "created_at": _iso(event.created_at),
            }
            for event in events
        ],
        "artifacts": artifact_data,
        "audit": audit,
    }
