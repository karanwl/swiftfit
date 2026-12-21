

from __future__ import annotations

from app.core.config import get_settings

ROLE_ALL = "all"
ROLE_WEB = "web"
ROLE_ADMIN = "admin"
ROLE_WORKER = "worker"

VALID_ROLES = frozenset({ROLE_ALL, ROLE_WEB, ROLE_ADMIN, ROLE_WORKER})


def app_role() -> str:

    return (get_settings().app_role or ROLE_ALL).strip().lower()


def is_admin_machine() -> bool:

    return app_role() == ROLE_ADMIN


def may_run_pipeline() -> bool:

    return app_role() in (ROLE_ALL, ROLE_ADMIN)


def pipeline_refusal_detail() -> str:

    return (
        "This is the user-facing machine (APP_ROLE=web), which does not run "
        "corpus work. Send admin requests to the admin app — check that "
        "AGENTIC_RESUME_ADMIN_API_BASE is set on the frontend deploy."
    )


def may_run_queued_work() -> bool:

    return app_role() in (ROLE_ALL, ROLE_WORKER)


def runs_housekeeping() -> bool:

    return app_role() in (ROLE_ALL, ROLE_WORKER)
