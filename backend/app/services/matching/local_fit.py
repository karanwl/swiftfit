

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session, load_only

from app.models.tables import JobPosting

logger = logging.getLogger(__name__)

#: Ordered weakest -> strongest. Values are what jd_extract writes into
#: `job_postings.education` and what resume education titles are matched to.
_EDUCATION_LEVELS = ("high_school", "associate", "bachelor", "master", "phd")

_EDUCATION_MATCHERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("associate", re.compile(r"\b(associate|a\.?a\.?s?)\b", re.I)),
    ("bachelor", re.compile(r"\b(b\.?\s?(sc|eng|tech|a|s)|bs\b|ba\b|bachelor|undergrad)", re.I)),
    # THE PROFESSIONAL DEGREES WERE MISSING ENTIRELY, so a lawyer's JD, a
    # physician's MD and a pharmacist's PharmD read as no education at all —
    # and every posting asking for a bachelor's was reported as unanswered
    # against a resume holding a doctorate. Matched against the degree FIELD of
    # an education entry, which is why bare "md" and "jd" are safe here and
    # would not be in prose.
    ("master", re.compile(r"\b(m\.?\s?(sc|eng|a|s|ba)|ms\b|ma\b|mba|master|ll\.?m|"
                          r"m\.?p\.?h|m\.?p\.?a|m\.?s\.?w|m\.?f\.?a|m\.?ed)\b", re.I)),
    ("phd", re.compile(r"\b(ph\.?d|doctor|doctorate|j\.?d|m\.?d|d\.?d\.?s|d\.?v\.?m|"
                       r"pharm\.?d|ed\.?d|d\.?b\.?a|sc\.?d|psy\.?d)\b", re.I)),
)

_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")


class ResumeRole(NamedTuple):


    title: str
    organization: str
    dates: str
    #: How long this one role lasted. None when the entry names no year.
    years: float | None
    current: bool
    start_year: float | None
    end_year: float | None
    #: The role's first bullet, truncated. THE DOMAIN EVIDENCE.
    #:
    #: A title says the function and a date says the recency; neither says what
    #: industry the work was in, and operations in a warehouse is not operations
    #: in a bank. The employer name hints at it and a bullet states it —
    #: "Coordinated daily transportation, warehouse, and delivery operations" is
    #: unambiguous where "Operations Coordinator at Northgate Building" is not.
    summary: str = ""


@dataclass
class ResumeSnapshot:


    skills: set[str] = field(default_factory=set)
    education_level: str = ""
    experience_years: float | None = None
    #: One `ResumeRole` per role, most recent first.
    #:
    #: The same rows `experience_years` is computed from, kept instead of
    #: collapsed. That total is one number for a whole career, and the reranker
    #: was being asked to judge seniority and depth from it — "about 7 years"
    #: says nothing about whether those years are recent, whether they are in
    #: one field or four, or which of them are still going.
    roles: tuple["ResumeRole", ...] = ()


def _education_level_of(title: str) -> str:

    best_index = -1
    for level, pattern in _EDUCATION_MATCHERS:
        if pattern.search(title):
            index = _EDUCATION_LEVELS.index(level)
            if index > best_index:
                best_index = index
    return _EDUCATION_LEVELS[best_index] if best_index >= 0 else ""


def _years_from_dates(dates: str, now_year: int) -> float | None:

    years = [int(year) for year in _YEAR_RE.findall(dates)]
    if not years:
        return None
    return max(0.0, float(now_year - min(years)))


