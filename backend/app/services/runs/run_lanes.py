

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.core.config import get_settings

#: A LANE IS A CLASS OF WORK, NOT A KIND. Kinds multiply — every new agent adds
#: one — but the scheduling question only ever has three answers: somebody is
#: staring at a spinner, somebody asked for a document and went to make coffee,
#: or nobody knows this is happening. Lanes are what the per-user budget and the
#: worker units are both expressed in, so the two cannot drift apart.
LANE_INTERACTIVE = "interactive"
LANE_GENERATION = "generation"
LANE_BACKGROUND = "background"

#: Ordered widest-latency-sensitivity first. `dict` order is the tie-break the
#: CASE expressions are built in, so it is part of the contract.
LANE_KINDS: dict[str, tuple[str, ...]] = {
    # Sub-minute, and a person is watching the reply arrive. Empty in lite:
    # the kinds that lived here were match builds and job searches.
    LANE_INTERACTIVE: (),
    # Minutes, model-bound, and the user is waiting for an artifact.
    LANE_GENERATION: ("tailoring", "tailoring_external", "interview_prep"),
    # Nobody asked for these directly and nobody is timing them. Empty in
    # lite: engagement learning, title refresh, scheduled tailoring and profile
    # embedding all fed job discovery.
    LANE_BACKGROUND: (),
}

ALL_LANES = tuple(LANE_KINDS)

_KIND_TO_LANE: dict[str, str] = {
    kind: lane for lane, kinds in LANE_KINDS.items() for kind in kinds
}


def lane_of(kind: str) -> str:
    """Which lane a run kind is scheduled in.

    An unknown kind lands in `background` deliberately. A kind nobody has
    classified is, by construction, one no user is waiting on — and the
    conservative failure is that it waits, not that it takes a slot from
    somebody's resume.
    """

    return _KIND_TO_LANE.get(kind, LANE_BACKGROUND)


def per_user_limit(lane: str) -> int:
    """How many runs ONE user may have running in this lane at once.

    This replaced a single fleet-wide mutex — `NOT EXISTS (a running run for
    this user)` — which was the wrong shape twice over. It made a reranker
    block that same user's resume tailoring, because the two are unrelated work
    that merely share an account; and it made a batch of six tailoring runs
    strictly sequential, so the user's own queue was the slowest thing about it.

    A budget per lane fixes both: lanes never block each other, and inside a
    lane the number is a capacity decision rather than a lock.
    """

    settings = get_settings()
    if lane == LANE_INTERACTIVE:
        return max(1, settings.user_max_concurrent_interactive)
    if lane == LANE_GENERATION:
        return max(1, settings.user_max_concurrent_generation)
    return max(1, settings.user_max_concurrent_background)


def kinds_for_lanes(lanes: list[str]) -> list[str]:

    return [kind for lane in lanes for kind in LANE_KINDS.get(lane, ())]


def deadline_for(lane: str) -> timedelta:
    """How long a run in this lane may exist before it is failed.

    A generation run is minutes of model and layout work plus provider
    deferrals, so it gets the longest window. Interactive work has somebody
    watching a spinner, so it is short. Background work is nobody's direct ask
    and can wait hours.
    """

    settings = get_settings()
    if lane == LANE_GENERATION:
        return timedelta(minutes=settings.run_deadline_generation_minutes)
    if lane == LANE_INTERACTIVE:
        return timedelta(minutes=settings.run_deadline_interactive_minutes)
    return timedelta(hours=settings.run_deadline_background_hours)


def deadline_at_for(kind: str, now: datetime | None = None) -> datetime:
    """The absolute deadline for a run of this kind, computed at enqueue."""
    return (now or datetime.now(timezone.utc)) + deadline_for(lane_of(kind))
