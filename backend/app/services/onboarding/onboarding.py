"""Onboarding status: an AI provider, a resume, then a resume length.

Lite has no job discovery, so the steps that fed the ranking (ideal role,
target titles, location, first search) are gone. What is left is what
tailoring needs.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.models.tables import CareerProfile, User

logger = logging.getLogger(__name__)


def onboarding_status(db: Session, user: User) -> dict[str, Any]:

    profile = db.get(CareerProfile, user.id)
    has_resume = bool(profile and profile.resume_parsed_at)

    # KEYED ON HAVING BEEN ASKED. The resume shape has a perfectly good
    # default, so keying on "is a shape stored" would mark every account
    # complete and the wizard's `advance()` — which skips completed steps —
    # would walk straight past the screen. "Let the app decide" is a real
    # answer, and a user who has never been offered the choice has not given it.
    from app.services.resumes import resume_shape

    has_shape = resume_shape.is_chosen(resume_shape.load(db, user.id))

    from app.services.metering.pricing import ai_ready
    from app.services.runtime_config import ai_mode

    steps = [
        # FIRST, because reading the resume is itself a model call.
        {"id": "ai", "complete": ai_ready() or ai_mode() == "agent"},
        {"id": "resume", "complete": has_resume},
        {"id": "resume_shape", "complete": has_shape},
    ]
    remaining = [step["id"] for step in steps if not step["complete"]]
    return {
        "steps": steps,
        "complete": not remaining,
        # The first unfinished step, so a user who leaves halfway returns to
        # where they stopped instead of to the beginning.
        "next_step": remaining[0] if remaining else "",
        "completed_count": len(steps) - len(remaining),
        "total_steps": len(steps),
        "email_verified": bool(user.email_verified),
    }
