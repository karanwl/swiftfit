

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from sqlalchemy import delete, select

from app.db import SessionLocal
from app.models.tables import AgentRun, AgentRunCheckpoint

logger = logging.getLogger(__name__)

#: Biggest single stage output worth keeping. A tailored resume is a few tens
#: of KB; anything an order of magnitude past that is a model that has run away
#: with itself, and storing it would cost more than repeating the call.
MAX_CHECKPOINT_BYTES = 512_000

#: Most passes one run may checkpoint. The graph has seven stages and a couple
#: of guarded retries; the cap is what stops a pathological loop from writing
#: rows forever rather than a number anything normal approaches.
MAX_CHECKPOINTS_PER_RUN = 24


def step_key(agent: str, provider: str, model: str, prompt: str) -> str:
    """The identity of one model pass.

    Provider and model are in the hash on purpose: a user who changes model
    between attempts is asking a different question, and handing them the old
    model's answer would make the setting look broken.

    The prompt is HASHED, never stored. Prompts carry the user's resume.
    """

    digest = hashlib.sha256()
    for part in (agent, provider, model, prompt):
        digest.update((part or "").encode("utf-8", "replace"))
        digest.update(b"\x00")
    return digest.hexdigest()


def load(run_id: str, key: str) -> dict[str, Any] | None:

    try:
        with SessionLocal() as session:
            row = session.scalar(
                select(AgentRunCheckpoint).where(
                    AgentRunCheckpoint.run_id == run_id, AgentRunCheckpoint.step_key == key
                )
            )
            if row is None or not isinstance(row.data, dict):
                return None
            return row.data.get("output")
    except Exception:
        # A checkpoint miss costs one repeated call. A checkpoint READ that
        # raises must never be what fails a run.
        logger.warning("run_checkpoint.load_failed run_id=%s", run_id, exc_info=True)
        return None


def save(run_id: str, key: str, agent: str, output: dict[str, Any]) -> None:

    try:
        encoded = json.dumps(output, default=str)
    except Exception:
        logger.warning("run_checkpoint.unserialisable run_id=%s agent=%s", run_id, agent)
        return
    if len(encoded) > MAX_CHECKPOINT_BYTES:
        logger.info(
            "run_checkpoint.too_large run_id=%s agent=%s bytes=%s", run_id, agent, len(encoded)
        )
        return

    try:
        with SessionLocal() as session:
            existing = session.scalar(
                select(AgentRunCheckpoint).where(
                    AgentRunCheckpoint.run_id == run_id, AgentRunCheckpoint.step_key == key
                )
            )
            if existing is not None:
                existing.data = {"output": output}
                session.commit()
                return
            count = len(
                session.scalars(
                    select(AgentRunCheckpoint.id).where(AgentRunCheckpoint.run_id == run_id)
                ).all()
            )
            if count >= MAX_CHECKPOINTS_PER_RUN:
                logger.warning("run_checkpoint.cap_reached run_id=%s count=%s", run_id, count)
                return
            session.add(
                AgentRunCheckpoint(
                    run_id=run_id, step_key=key, agent=agent, data={"output": output}
                )
            )
            session.commit()
    except Exception:
        # Same argument as `load`. The run has the answer in memory; failing to
        # write it down only means the next attempt pays for it again.
        logger.warning("run_checkpoint.save_failed run_id=%s agent=%s", run_id, agent, exc_info=True)


def discard(run_id: str, key: str) -> None:
    """Drop ONE pass's checkpoint because its answer was rejected downstream.

    A pass is checkpointed as soon as it parses, but a caller can still reject
    the parsed answer (an incomplete or wrong-shaped contract). Left in place,
    that rejected answer is what every later attempt resumes into, so the retry
    the rejection asked for can never produce a different result: run
    c6185637913841a2bbc6fbe2f96c80f9 (2026-10-05) replayed the same incomplete
    job intent on all three attempts and failed without a second model call.
    """

    try:
        with SessionLocal() as session:
            session.execute(
                delete(AgentRunCheckpoint).where(
                    AgentRunCheckpoint.run_id == run_id, AgentRunCheckpoint.step_key == key
                )
            )
            session.commit()
    except Exception:
        # Same argument as `load`: a failed discard must not be what fails a run.
        logger.warning("run_checkpoint.discard_failed run_id=%s", run_id, exc_info=True)


def clear(run_id: str) -> int:
    """Drop a finished run's checkpoints.

    Called when a run reaches a terminal state. These are a resumption buffer —
    keeping them past that point would store a copy of every intermediate draft
    of every resume the app has ever produced, for nothing.
    """

    try:
        with SessionLocal() as session:
            removed = session.execute(
                delete(AgentRunCheckpoint).where(AgentRunCheckpoint.run_id == run_id)
            ).rowcount
            session.commit()
            return int(removed or 0)
    except Exception:
        logger.warning("run_checkpoint.clear_failed run_id=%s", run_id, exc_info=True)
        return 0


def sweep_terminal(limit: int = 500) -> int:
    """Drop checkpoints belonging to runs that have finished.

    `clear` on the success path covers the common case. This covers every
    other one — a run cancelled while queued, a run failed by the reaper, a
    process killed between the last pass and the finish — and it is what makes
    "these rows never outlive their run" true rather than intended. Cheap
    enough to run on the reaper's tick: the predicate is a join against a
    status, and on a healthy fleet it matches nothing.
    """

    try:
        with SessionLocal() as session:
            stale = session.scalars(
                select(AgentRunCheckpoint.id)
                .join(AgentRun, AgentRun.id == AgentRunCheckpoint.run_id)
                .where(AgentRun.status.in_(("completed", "failed", "cancelled")))
                .limit(limit)
            ).all()
            if not stale:
                return 0
            removed = session.execute(
                delete(AgentRunCheckpoint).where(AgentRunCheckpoint.id.in_(stale))
            ).rowcount
            session.commit()
            logger.info("run_checkpoint.swept count=%s", removed)
            return int(removed or 0)
    except Exception:
        logger.warning("run_checkpoint.sweep_failed", exc_info=True)
        return 0
