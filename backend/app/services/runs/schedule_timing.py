

from __future__ import annotations

import logging
import re
import threading
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.orm import Session
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.db import SessionLocal
from app.models.tables import SchedulerLease

logger = logging.getLogger(__name__)

SCHEDULER_LEASE_NAME = "background_scheduler_tick"


_scheduler_wakeup = threading.Event()


def resolve_timezone(tz_name: str) -> ZoneInfo | None:

    name = str(tz_name or "").strip()
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except Exception:
        return None


def wake_scheduler(db: Session | None = None) -> None:

    _scheduler_wakeup.set()
    owned = db is None
    db = db or SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        dialect = db.get_bind().dialect.name
        insert_fn = sqlite_insert if dialect == "sqlite" else postgresql_insert
        db.execute(
            insert_fn(SchedulerLease)
            .values(name=SCHEDULER_LEASE_NAME, lease_until=now)
            .on_conflict_do_update(
                index_elements=[SchedulerLease.name],
                set_={"lease_until": now, "updated_at": func.now()},
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("scheduler.wake_failed")
    finally:
        if owned:
            db.close()
