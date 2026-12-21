from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.db import SessionLocal
from app.models.tables import JobIntentCache

logger = logging.getLogger(__name__)

CACHE_TTL = timedelta(days=30)
MAX_CACHE_BYTES = 128_000


def key_for(
    provider: str,
    model: str,
    prompt: str,
    *,
    base_url: str = "",
    reasoning: bool = False,
) -> str:
    """Bind one candidate-blind analysis to its exact route and model input."""

    digest = hashlib.sha256()
    for part in (
        "job_intent_analyzer",
        provider,
        model,
        base_url,
        "reasoning:on" if reasoning else "reasoning:off",
        prompt,
    ):
        digest.update((part or "").encode("utf-8", "replace"))
        digest.update(b"\x00")
    return digest.hexdigest()


def load(cache_key: str) -> dict[str, Any] | None:
    """Return a live cached intent; cache failures remain ordinary misses."""

    try:
        with SessionLocal() as session:
            row = session.scalar(
                select(JobIntentCache).where(
                    JobIntentCache.cache_key == cache_key,
                    JobIntentCache.expires_at > datetime.now(timezone.utc),
                )
            )
            if row is None or not isinstance(row.data, dict):
                return None
            output = row.data.get("output")
            return output if isinstance(output, dict) else None
    except Exception:
        logger.warning("job_intent_cache.load_failed", exc_info=True)
        return None


def save(cache_key: str, output: dict[str, Any]) -> None:
    """Upsert one validated intent without ever making tailoring depend on it."""

    try:
        encoded = json.dumps(output, ensure_ascii=False, default=str)
    except Exception:
        logger.warning("job_intent_cache.unserialisable")
        return
    if len(encoded.encode("utf-8")) > MAX_CACHE_BYTES:
        logger.info("job_intent_cache.too_large bytes=%s", len(encoded.encode("utf-8")))
        return

    now = datetime.now(timezone.utc)
    values = {
        "cache_key": cache_key,
        "data": {"output": output},
        "expires_at": now + CACHE_TTL,
        "updated_at": now,
    }
    try:
        with SessionLocal() as session:
            insert_fn = sqlite_insert if session.get_bind().dialect.name == "sqlite" else postgresql_insert
            statement = insert_fn(JobIntentCache).values(**values)
            session.execute(
                statement.on_conflict_do_update(
                    index_elements=["cache_key"],
                    set_={
                        "data": statement.excluded.data,
                        "expires_at": statement.excluded.expires_at,
                        "updated_at": statement.excluded.updated_at,
                    },
                )
            )
            session.commit()
    except Exception:
        logger.warning("job_intent_cache.save_failed", exc_info=True)


def sweep_expired(limit: int = 500) -> int:
    """Delete a bounded batch of expired entries for operator maintenance."""

    try:
        with SessionLocal() as session:
            stale = session.scalars(
                select(JobIntentCache.cache_key)
                .where(JobIntentCache.expires_at <= datetime.now(timezone.utc))
                .limit(limit)
            ).all()
            if not stale:
                return 0
            removed = session.execute(
                delete(JobIntentCache).where(JobIntentCache.cache_key.in_(stale))
            ).rowcount
            session.commit()
            return int(removed or 0)
    except Exception:
        logger.warning("job_intent_cache.sweep_failed", exc_info=True)
        return 0
