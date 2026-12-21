

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.tables import Application


class RunNotLinked(ValueError):
    """The application this run tailored for no longer points at it.

    `Application.tailored_run_id` is a single field, so a run stops being an
    application's resume the moment a newer run for the same job is started
    (`_start_or_reuse_tailoring_run` moves the pointer) or the application is
    set back to "interested" (`update_application_status` nulls it). The run
    row and its artifacts survive — `get_run` deliberately serves it — but its
    LaTeX lives on the application, so there is nowhere to write an edit to.

    Typed so the editing doors can answer 409 instead of 500: a user with the
    old run's page still open saved an edit, and the autosave retried a
    ValueError twice before they saw "Could not save." with no reason.
    """

    def __init__(self, run_id: str) -> None:
        super().__init__(f"Tailoring run {run_id} is not linked to an application")
        self.run_id = run_id


#: What the editing doors say. Names both ways the link is lost and the
#: page that has the current resume, since the run page cannot know which.
RUN_NOT_LINKED_DETAIL = (
    "This resume is no longer the current one for its application — a newer "
    "tailoring run replaced it, or the application was removed. Open the "
    "application from the Applications page to edit its current resume."
)


def application_for_run(db: Session, run_id: str) -> Application | None:
    return db.scalar(
        select(Application).where(Application.tailored_run_id == run_id).limit(1)
    )


def application_resume_latex(db: Session, run_id: str) -> str:
    application = application_for_run(db, run_id)
    return application.resume_latex if application else ""


def save_application_resume_latex(
    db: Session,
    run_id: str,
    latex: str,
    *,
    manually_edited: bool = False,
) -> Application:
    application = application_for_run(db, run_id)
    if application is None:
        raise RunNotLinked(run_id)
    now = datetime.now(timezone.utc)
    application.resume_latex = latex
    application.resume_updated_at = now
    if manually_edited:
        application.manual_latex_saved = True
        application.manual_latex_saved_at = now
    return application
