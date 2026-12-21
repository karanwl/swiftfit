"""Resume-history risk detection, note reconciliation, and storage adapter.

Detection functions are pure and never call a model or database. Only
``save_resume_risk_note`` updates an existing profile's stored notes.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from app.services.resumes.normalized_storage import load_resume_risks, replace_resume_risks
from app.models.tables import CareerProfile


_RISK_GAP_MIN_MONTHS = 6
_RISK_SHORT_STINT_MAX_MONTHS = 12
_RISK_SHORT_STINT_PATTERN_MIN = 2
_RESUME_MONTHS = {
    name: index
    for index, group in enumerate(
        (
            ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
            ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
            ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"), ("dec", "december"),
        ),
        start=1,
    )
    for name in group
}
_RESUME_PRESENT_WORDS = ("present", "current", "now", "ongoing", "today")
_RESUME_MONTH_RE = re.compile(r"[A-Za-z]+")
_RESUME_YEAR_RE = re.compile(r"(19|20)\d{2}")


def _parse_year_month(token: str, now: datetime) -> tuple[int, int] | None:

    text = str(token or "").strip().lower()
    if not text:
        return None
    if any(word in text for word in _RESUME_PRESENT_WORDS):
        return (now.year, now.month)
    year_match = _RESUME_YEAR_RE.search(text)
    if not year_match:
        return None
    year = int(year_match.group(0))
    month = 1
    for word in _RESUME_MONTH_RE.findall(text):
        if word in _RESUME_MONTHS:
            month = _RESUME_MONTHS[word]
            break
    return (year, month)


def _parse_date_range(text: str, now: datetime) -> tuple[tuple[int, int], tuple[int, int]] | None:

    raw = str(text or "").strip()
    if not raw:
        return None
    parts = re.split(r"\s*(?:[-–—]|\bto\b|→)\s*", raw, maxsplit=1, flags=re.IGNORECASE)
    start = _parse_year_month(parts[0], now)
    if start is None:
        return None
    end = _parse_year_month(parts[1], now) if len(parts) > 1 else start
    if end is None:
        end = start
    if (end[0], end[1]) < (start[0], start[1]):
        return None
    return (start, end)


def _months_between(a: tuple[int, int], b: tuple[int, int]) -> int:

    return (b[0] - a[0]) * 12 + (b[1] - a[1])


def _format_year_month(value: tuple[int, int]) -> str:

    names = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return f"{names[value[1]]} {value[0]}"


def detect_resume_risks(parsed_resume: dict[str, Any] | None, now: datetime | None = None) -> list[dict[str, Any]]:

    now = now or datetime.now(timezone.utc)
    experience = (parsed_resume or {}).get("experience") if isinstance(parsed_resume, dict) else None
    if not isinstance(experience, list):
        return []
    spans: list[tuple[tuple[int, int], tuple[int, int], dict[str, Any]]] = []
    for role in experience:
        if not isinstance(role, dict):
            continue
        parsed = _parse_date_range(role.get("dates", ""), now)
        if parsed:
            spans.append((parsed[0], parsed[1], role))
    if not spans:
        return []
    spans.sort(key=lambda item: item[0])

    risks: list[dict[str, Any]] = []
    latest_end = spans[0][1]
    for start, end, _role in spans[1:]:
        gap = max(0, _months_between(latest_end, start) - 1)
        if gap >= _RISK_GAP_MIN_MONTHS:
            risks.append(
                {
                    "key": f"gap:{latest_end[0]}-{latest_end[1]:02d}:{start[0]}-{start[1]:02d}",
                    "kind": "gap",
                    "label": f"{gap}-month gap between {_format_year_month(latest_end)} and {_format_year_month(start)}",
                    "period": f"{_format_year_month(latest_end)} to {_format_year_month(start)}",
                }
            )
        if end > latest_end:
            latest_end = end

    short = [
        (start, end, role)
        for start, end, role in spans
        if 0 < (_months_between(start, end) + 1) < _RISK_SHORT_STINT_MAX_MONTHS
    ]
    if len(short) >= _RISK_SHORT_STINT_PATTERN_MIN:
        companies = [str((role.get("company") or role.get("title") or "a role")).strip() for _s, _e, role in short]
        risks.append(
            {
                "key": "short_stints:" + ":".join(sorted(f"{s[0]}-{s[1]:02d}" for s, _e, _r in short)),
                "kind": "short_stints",
                "label": f"{len(short)} roles under a year ({', '.join(companies[:4])})",
                "period": ", ".join(f"{_format_year_month(s)}-{_format_year_month(e)}" for s, e, _r in short[:4]),
            }
        )
    return risks


def merge_resume_risks(existing: Any, detected: list[dict[str, Any]]) -> list[dict[str, Any]]:

    prior_by_key = {
        item["key"]: item
        for item in (existing if isinstance(existing, list) else [])
        if isinstance(item, dict) and item.get("key")
    }
    merged: list[dict[str, Any]] = []
    for risk in detected:
        prior = prior_by_key.get(risk["key"], {})
        merged.append(
            {**risk, "note": str(prior.get("note") or ""), "dismissed": bool(prior.get("dismissed"))}
        )
    return merged


def unexplained_resume_risks(risks: Any) -> list[dict[str, Any]]:

    return [
        risk
        for risk in (risks if isinstance(risks, list) else [])
        if isinstance(risk, dict) and not str(risk.get("note") or "").strip() and not risk.get("dismissed")
    ]


def resume_risk_notes_text(risks: Any) -> str:

    lines = [
        f"- {str(risk.get('label') or 'History note')}: {str(risk.get('note')).strip()}"
        for risk in (risks if isinstance(risks, list) else [])
        if isinstance(risk, dict) and str(risk.get("note") or "").strip()
    ]
    return "\n".join(lines)


def save_resume_risk_note(
    profile: CareerProfile, risk_key: str, explanation: str = "", dismiss: bool = False
) -> dict[str, Any] | None:

    risks = [dict(risk) for risk in load_resume_risks(profile) if isinstance(risk, dict)]
    matched = None
    for risk in risks:
        if risk.get("key") != risk_key:
            continue
        risk["note"] = "" if dismiss else str(explanation or "").strip()[:1000]
        risk["dismissed"] = bool(dismiss)
        matched = risk
        break
    if matched:
        replace_resume_risks(profile, risks)
    return matched


