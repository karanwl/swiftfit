from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.services.career_tools import merged_llm_config
from app.services.resumes.normalized_storage import current_resume_text, save_resume_source
from app.core.secrets import encrypt_config_secrets, mask_config_secrets, unmask_config_secrets
from app.db import get_db
from app.models.tables import TailoringPromptPreset, User, UserSettings
from app.services.resumes import resume_shape
from app.services.resumes.tailoring.prompts import custom_prompt
from app.services.resumes.tailoring.prompts.prompt_preview import (
    FIXTURE_JOB_DESCRIPTION,
    FIXTURE_RESUME,
    preview_custom_prompt,
)
from app.schemas import (
    SettingsPayload,
    TailoringPromptPresetPayload,
    TailoringPromptPreviewPayload,
)

router = APIRouter(prefix="/api/settings", tags=["settings"])


def merge_llm_config(existing: dict | None, incoming: dict | None) -> dict:

    return {**(existing or {}), **(incoming or {})}


def _prompt_enabled(db: Session, user_id: int) -> bool:
    """Always, on a local install: the person IS the operator. Saving a prompt
    is what switches their runs to Extended (see `_follow_prompt`)."""
    return True


def _follow_prompt(db: Session, user: User, prompt: str) -> None:
    """A saved prompt means Extended mode; clearing it means Strict.

    Extended runs the prompt in one call with none of the built-in checks
    around it, which is exactly what a person writing their own rules asked
    for. The grant record is the one the pipeline already reads
    (`resume_shape.admin_tailoring_mode`)."""

    from app.services import runtime_config

    runtime_config.write_setting(
        db,
        resume_shape.tailoring_mode_setting_key(user.id),
        {"tailoring_mode": "extended" if prompt else "strict"},
        updated_by=user.email,
    )


def _require_prompt_enabled(db: Session, user_id: int) -> None:
    if not _prompt_enabled(db, user_id):
        raise HTTPException(
            status_code=403,
            detail="Custom tailoring prompts are available once an administrator enables Extended mode for your account.",
        )


def _prompt_fields(stored: str, enabled: bool) -> dict:
    """Everything the editor needs to render the prompt setting.

    THE DEFAULT RULEBOOK IS NOT SERVED, and that is a deliberate reversal. It
    used to be, so the editor could open pre-filled with our text; the product
    decision is now that the built-in instructions stay internal. Hiding them
    in the UI while still shipping 13KB of them to the browser would not be
    hiding them, so the field is gone from the response rather than merely
    unrendered — `is_custom` is answered here, on the server, which is the only
    thing the client actually needed it for.

    An empty `tailoring_prompt` therefore means "using the built-in
    instructions", and that is the only signal the editor gets.
    """

    return {
        "tailoring_prompt": stored,
        "tailoring_prompt_is_custom": custom_prompt.is_custom(stored),
        "tailoring_prompt_warnings": custom_prompt.lint(stored),
        "tailoring_prompt_max_chars": custom_prompt.MAX_PROMPT_CHARS,
        "tailoring_prompt_max_presets": custom_prompt.MAX_PRESETS,
        #: False on Strict accounts: the editor is read-only and the stored
        #: text, if any, is kept but never executed.
        "tailoring_prompt_enabled": enabled,
    }


def _preset_rows(db: Session, user_id: int) -> list[TailoringPromptPreset]:

    return list(
        db.scalars(
            select(TailoringPromptPreset)
            .where(TailoringPromptPreset.user_id == user_id)
            .order_by(TailoringPromptPreset.name)
        )
    )


def _presets_response(db: Session, user_id: int) -> dict:

    return {
        "presets": [
            {
                "id": row.id,
                "name": row.name,
                "body": row.body,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            }
            for row in _preset_rows(db, user_id)
        ],
        "max_presets": custom_prompt.MAX_PRESETS,
    }


@router.get("")
def get_settings(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    row = db.get(UserSettings, user.id)
    if not row:
        return {
            "base_resume": current_resume_text(db, user.id),
            "llm_config": {},
            **_prompt_fields("", _prompt_enabled(db, user.id)),
        }
    return {
        "base_resume": current_resume_text(db, user.id),
        "llm_config": mask_config_secrets(row.llm_config),
        **_prompt_fields(row.tailoring_prompt, _prompt_enabled(db, user.id)),
    }


@router.put("")
def put_settings(payload: SettingsPayload, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    row = db.get(UserSettings, user.id)
    if not row:
        row = UserSettings(user_id=user.id)
        db.add(row)
    save_resume_source(db, user.id, payload.base_resume)
    incoming = unmask_config_secrets(payload.llm_config, row.llm_config)
    row.llm_config = encrypt_config_secrets(merge_llm_config(row.llm_config, incoming))
    # NORMALIZED AT THE DOOR, not at read time. This string is concatenated into
    # every tailoring prompt this user ever runs, so a control character in it
    # would travel into a provider call and, downstream, into a JSON column.
    # Storing it clean means every reader gets the clean value for free.
    stored = custom_prompt.normalize(payload.tailoring_prompt)
    # RESET IS AN EMPTY FIELD, and it has to be, because the editor loads the
    # default text: a user who deletes nothing and saves would otherwise store a
    # verbatim copy of our prompt and stop tracking it when we improve it.
    requested = "" if not custom_prompt.is_custom(stored) else stored
    enabled = _prompt_enabled(db, user.id)
    if enabled:
        if "tailoring_prompt" in payload.model_fields_set and requested != (row.tailoring_prompt or ""):
            _follow_prompt(db, user, requested)
        row.tailoring_prompt = requested
    elif "tailoring_prompt" in payload.model_fields_set and requested != (row.tailoring_prompt or ""):
        # The same request saves the resume and model settings, so only an
        # actual prompt CHANGE is refused; an unchanged echo passes through.
        db.rollback()
        _require_prompt_enabled(db, user.id)
    db.commit()
    return {
        "base_resume": current_resume_text(db, user.id),
        "llm_config": mask_config_secrets(row.llm_config),
        **_prompt_fields(row.tailoring_prompt, enabled),
    }


@router.post("/tailoring-prompt/preview")
def preview_tailoring_prompt(
    payload: TailoringPromptPreviewPayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Run the prompt in the editor against a fixture and say whether it holds.

    UNSAVED ON PURPOSE. The prompt comes from the request body rather than from
    the row, so a person can test an edit before committing to it — which is the
    only ordering that makes the button useful.
    """

    _require_prompt_enabled(db, user.id)
    config = merged_llm_config(db, user.id, {})
    shape = resume_shape.load(db, user.id)
    db.close()
    result = preview_custom_prompt(payload.tailoring_prompt, config, shape)
    return {
        **result,
        "fixture": {"resume": FIXTURE_RESUME, "job_description": FIXTURE_JOB_DESCRIPTION},
    }


@router.get("/tailoring-prompt/presets")
def list_tailoring_prompt_presets(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> dict:
    """The user's saved rulebooks, bodies included.

    BODIES IN THE LIST, because switching between presets is the whole feature
    and a round trip per switch would make it feel like loading a document. The
    cost is bounded twice — `MAX_PRESETS` rows of at most `MAX_PROMPT_CHARS` —
    and this is its own route rather than part of `GET /api/settings` precisely
    so the ordinary settings load never pays it.
    """

    return _presets_response(db, user.id)


@router.put("/tailoring-prompt/presets")
def save_tailoring_prompt_preset(
    payload: TailoringPromptPresetPayload,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Save the prompt in the editor under a name, or overwrite that name."""

    _require_prompt_enabled(db, user.id)
    name = custom_prompt.normalize_preset_name(payload.name)
    body = custom_prompt.normalize(payload.body)
    if not name:
        raise HTTPException(status_code=400, detail="Give this prompt a name so you can find it again.")
    if not body:
        raise HTTPException(
            status_code=400,
            detail="There is nothing to save. Write your instructions before naming them.",
        )

    existing = db.scalar(
        select(TailoringPromptPreset).where(
            TailoringPromptPreset.user_id == user.id, TailoringPromptPreset.name == name
        )
    )
    if existing:
        existing.body = body
    else:
        # THE CAP IS CHECKED ONLY ON A NEW NAME. Re-saving one of twenty is not
        # a twenty-first, and refusing it would make the limit read as "you can
        # no longer edit what you already have".
        if len(_preset_rows(db, user.id)) >= custom_prompt.MAX_PRESETS:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"You have the maximum of {custom_prompt.MAX_PRESETS} saved prompts. "
                    "Delete one, or save over a name you already use."
                ),
            )
        db.add(TailoringPromptPreset(user_id=user.id, name=name, body=body))
    db.commit()
    return _presets_response(db, user.id)


@router.delete("/tailoring-prompt/presets/{preset_id}")
def delete_tailoring_prompt_preset(
    preset_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Remove a saved prompt. The active prompt is untouched either way.

    Scoped to the caller in the WHERE clause, not checked after loading: a
    by-id lookup that then compares `user_id` is the same query with a window
    in which the wrong row is already in memory.
    """

    row = db.scalar(
        select(TailoringPromptPreset).where(
            TailoringPromptPreset.id == preset_id, TailoringPromptPreset.user_id == user.id
        )
    )
    if not row:
        raise HTTPException(status_code=404, detail="That saved prompt no longer exists.")
    db.delete(row)
    db.commit()
    return _presets_response(db, user.id)
