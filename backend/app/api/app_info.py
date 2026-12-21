"""Settings → Updates: which version is running, and whether a newer one is out."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.user_health import app_version
from app.auth import get_current_user
from app.db import get_db
from app.models.tables import User
from app.services import runtime_config, updates

router = APIRouter(prefix="/api/app", tags=["settings"])


class UpdateCheckPayload(BaseModel):
    enabled: bool


def _enabled(db: Session) -> bool:
    value = runtime_config.read_settings(db).get(updates.SETTING_KEY)
    return not (isinstance(value, dict) and value.get("enabled") is False)


@router.get("/version")
def get_version(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    return updates.status(app_version(), enabled=_enabled(db))


@router.put("/update-check")
def put_update_check(payload: UpdateCheckPayload, user: User = Depends(get_current_user),
                     db: Session = Depends(get_db)) -> dict:
    runtime_config.write_setting(db, updates.SETTING_KEY, {"enabled": payload.enabled}, updated_by=user.email)
    db.commit()
    runtime_config.reset_cache()
    return updates.status(app_version(), enabled=payload.enabled)
