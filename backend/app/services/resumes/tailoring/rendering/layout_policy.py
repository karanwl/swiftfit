

from __future__ import annotations

import math
from typing import Any

from app.services.resumes.tailoring.rendering.layout_fit import fit_layout, layout_at
from app.services.resumes.tailoring.rendering.rendering import (
    MAX_FONT_SIZE_PT,
    MAX_LINE_SPACING,
    MAX_MARGIN_IN,
    MIN_FONT_SIZE_PT,
    MIN_LINE_SPACING,
    MIN_MARGIN_IN,
)

#: Bump when the fitter's POLICY changes — `_NORMAL`, `_TIGHT`, `_STAGES`,
#: `FIT_MAX_PAGE_FILL`, `DEAD_ZONE_TOP`. Nothing caches a resolved layout
#: today (it costs ~10ms, against a PDF render that costs far more), so this
#: is currently a label on served payloads rather than an invalidation key.
#: It exists because the moment anything DOES cache one, the version has to be
#: part of the key: a fingerprint that omits it keeps a layout chosen by a
#: retired policy alive forever, which is the exact defect this module was
#: written to end.
LAYOUT_POLICY_VERSION = 3

#: The four numbers a reader can pin, and the only keys `pins` may contain.
PINNABLE = (
    "margin_vertical_in",
    "margin_horizontal_in",
    "font_size_pt",
    "line_spacing",
)

_BOUNDS = {
    "margin_vertical_in": (MIN_MARGIN_IN, MAX_MARGIN_IN),
    "margin_horizontal_in": (MIN_MARGIN_IN, MAX_MARGIN_IN),
    "font_size_pt": (MIN_FONT_SIZE_PT, MAX_FONT_SIZE_PT),
    "line_spacing": (MIN_LINE_SPACING, MAX_LINE_SPACING),
}

#: Slider steps are 0.05in / 0.25pt and the fitter rounds to 2dp, so equality
#: here is exact arithmetic with room for float representation, not a fuzzy
#: "close enough" that would swallow a real quarter-point change.
_SAME = 1e-6


def _number(value: Any, key: str) -> float | None:

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(float(value)):
        return None
    low, high = _BOUNDS[key]
    return max(low, min(high, float(value)))


def _strings(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(key) for key in value if str(key or "").strip()]


def preferences(stored: dict[str, Any] | None) -> dict[str, Any]:

    stored = stored if isinstance(stored, dict) else {}
    raw = stored.get("pins")
    if isinstance(raw, dict):
        source: dict[str, Any] = raw
    elif stored.get("source") == "manual":
        source = stored
    else:
        source = {}

    pins: dict[str, float] = {}
    for key in PINNABLE:
        value = _number(source.get(key), key)
        if value is not None:
            pins[key] = value

    return {
        "section_order": _strings(stored.get("section_order")),
        "hidden_sections": _strings(stored.get("hidden_sections")),
        "pins": pins,
    }


def stored_layout(prefs: dict[str, Any]) -> dict[str, Any]:

    return {
        "section_order": _strings(prefs.get("section_order")),
        "hidden_sections": _strings(prefs.get("hidden_sections")),
        "pins": {
            key: value
            for key, value in (prefs.get("pins") or {}).items()
            if key in PINNABLE and _number(value, key) is not None
        },
    }


def resolve(
    resume: dict[str, Any] | None,
    prefs: dict[str, Any],
    *,
    max_pages: int = 1,
) -> dict[str, Any]:

    section_order = _strings(prefs.get("section_order"))
    hidden_sections = _strings(prefs.get("hidden_sections"))
    pins = {
        key: value
        for key, value in ((k, _number(v, k)) for k, v in (prefs.get("pins") or {}).items() if k in PINNABLE)
        if value is not None
    }

    if resume is None:
        anchor = layout_at(0.5)
        fitted = {
            **{key: anchor[key] for key in PINNABLE},
            "estimated_pages": None,
            "fits": None,
            "reason": "no structured document to measure — the anchor layout stands",
        }
        chosen = {key: anchor[key] for key in PINNABLE}
    else:
        # THE ONLY CALLER THAT RELAXES. Everything reached from here is a
        # finished document on its way to a reader, so the roomy half is in
        # scope; the measurement paths call `fit_layout` directly and do not
        # pass this. See the docstring on `fit_layout`.
        fit = fit_layout(
            resume,
            section_order=section_order or None,
            hidden_sections=hidden_sections or None,
            max_pages=max_pages,
            relax=True,
        )
        fitted = {
            **{key: fit[key] for key in PINNABLE},
            "estimated_pages": fit["estimated_pages"],
            "fits": fit["fits"],
            "reason": fit["reason"],
        }
        # THE NUMBERS THE READER DID NOT PIN ARE FITTED AROUND THE ONES THEY
        # DID. `fitted` above stays the unpinned answer, because that is what
        # the panel's "reset" gives back and what it has to display beside a
        # pin. What ships is a SECOND fit that holds the pins still: without
        # it, pinning one slider handed back three numbers chosen for a
        # document at different numbers, and a one-page resume became two on a
        # gesture the fitter could have absorbed. With no pins the two fits are
        # the same search and the same answer.
        around = fit if not pins else fit_layout(
            resume,
            section_order=section_order or None,
            hidden_sections=hidden_sections or None,
            max_pages=max_pages,
            relax=True,
            hold=pins,
        )
        chosen = {key: around[key] for key in PINNABLE}

    return {
        "section_order": section_order,
        "hidden_sections": hidden_sections,
        **{key: pins.get(key, chosen[key]) for key in PINNABLE},
        "pins": pins,
        # `fitted` is the unpinned reset suggestion. Acceptance must instead
        # use the fit measured around the user's pins (the layout we render).
        "fits": None if resume is None else around["fits"],
        "fitted": fitted,
        "policy_version": LAYOUT_POLICY_VERSION,
    }


def for_document(
    resume: dict[str, Any] | None,
    stored: dict[str, Any] | None,
    *,
    max_pages: int = 1,
) -> dict[str, Any]:

    return resolve(resume, preferences(stored), max_pages=max_pages)


def render_args(resolved: dict[str, Any]) -> dict[str, Any]:

    return {
        "section_order": resolved.get("section_order") or None,
        "hidden_sections": resolved.get("hidden_sections") or None,
        **{key: resolved[key] for key in PINNABLE},
    }


def pins_from_request(
    resolved: dict[str, Any],
    requested: dict[str, Any],
) -> dict[str, float]:

    held = resolved.get("pins") or {}
    pins: dict[str, float] = {}
    for key in PINNABLE:
        value = _number(requested.get(key), key)
        if value is None:
            continue
        if abs(value - float(resolved[key])) > _SAME:
            pins[key] = value            # moved: a pin, at the new value
        elif key in held:
            pins[key] = float(held[key])  # unchanged, and already theirs
    return pins
