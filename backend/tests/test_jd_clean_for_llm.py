"""The JD a model reads: boilerplate removed before any length cap.

`app/services/jobs/jd_sections.py` is the same file as the Admin's (measured
there against 499 LLM-labelled postings; that labelled corpus has since been
removed from this repository). Keep them in step.
"""
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")
os.environ.setdefault("FRONTEND_ORIGINS", "http://localhost:3000")

from app.services.jobs.jd_sections import clean_for_llm  # noqa: E402
from app.services.matching.job_fit import extract_signal_text  # noqa: E402

BENEFITS = "\n".join(
    f"- Benefit {i}: medical, dental and vision insurance plus paid time off and a 401(k) match"
    for i in range(40)
)
JD = (
    "About Acme\nAcme builds payments software for regional banks.\n"
    "Benefits\n" + BENEFITS + "\n"
    "Requirements\n- 5+ years of experience with Python and SQL\n- Experience with Airflow\n"
    "We are an equal opportunity employer and do not discriminate on the basis of national origin.\n"
)


def test_eeo_and_benefits_are_removed_and_company_context_is_kept():
    out = clean_for_llm(JD)
    assert "Acme builds payments software" in out
    assert "5+ years of experience with Python" in out
    assert "dental and vision" not in out
    assert "equal opportunity" not in out


def test_requirements_survive_the_fit_cap_that_used_to_cut_them_off():
    # The old filter capped AFTER a keyword pass that let most of a long
    # benefits section through, so the requirements below it were truncated.
    assert len(JD) > 2000
    assert "5+ years of experience with Python" in extract_signal_text(JD, max_chars=2000)


def test_a_format_the_extractor_misreads_falls_back_to_the_posting_as_written():
    weird = "Benefits:\n" + "\n".join(f"- dental and vision plan option {i}" for i in range(30))
    out = clean_for_llm(weird)
    assert "dental and vision plan option 3" in out  # nothing role-like survived: posting as written


def test_blank_in_blank_out():
    assert clean_for_llm("") == "" and clean_for_llm("   ") == ""
