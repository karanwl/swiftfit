from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from app.services.career_tools import (
    _job_description_source,
    _job_fit_fp,
    _job_fit_verdict,
    _job_semantic_match,
    _job_source_info,
    _score_sort_key,
    serialize_job,
)

def _row(**overrides) -> SimpleNamespace:
    base = dict(
        id="j1", posting_id="p1", title="Analyst", company="Co", location="Toronto",
        url="https://x/1",
        description="d" * 120, sort_order=0, status="found", source="linkedin",
        semantic_match=None, fit=None, fit_reason="", fit_fp="",
        ats_provider="", source_site="", provider_job_id="",
        jd_fetch_wave=0, jd_fetch_attempts=0, jd_fetch_attempted=False, jd_fetch_next_at=None,
        description_source="", auto_filtered_reason="", created_at=None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)

def test_serializer_field_names_are_stable_and_column_backed():
    job = _row(semantic_match=87.0, fit=True, fit_reason="Strong match.", fit_fp="abc",
               description_source="fetched", auto_filtered_reason="")
    out = serialize_job(job)

    assert out["semantic_match"] == 87.0
    assert out["fit_analysis"] == {"fit": True, "reason": "Strong match."}
    assert out["auto_filtered"] == {}
    assert out["jd_status"] == "fetched"

def test_serializer_reports_a_posting_the_crawl_no_longer_finds():
    # THE ONE FACT ON A SAVED JOB THAT CHANGES AFTER IT IS SAVED. The Jobs page
    # never shows a retired posting (`_hydrate_match_page` filters it out), so
    # the register is the only surface where a filled role can sit for weeks —
    # and it could not say so, because these two columns were the only ones
    # `_job_list_load` never loaded.
    job = _row(is_active=False, last_seen_at=datetime(2026, 8, 30, 14, 53, tzinfo=timezone.utc))
    out = serialize_job(job)

    assert out["is_active"] is False
    assert out["last_seen_at"].startswith("2026-08-30")

def test_serializer_treats_an_unknown_listing_state_as_still_listed():
    # NOT SAID IS NOT "EXPIRED". A job with no posting behind it, or a row from
    # before these columns were carried, must not be marked filled on the
    # strength of a missing attribute — the frontend keys its warning off an
    # explicit false for the same reason.
    out = serialize_job(_row())

    assert out["is_active"] is True
    assert out["last_seen_at"] == ""

def test_serializer_does_not_read_removed_legacy_payloads():
    job = _row()
    out = serialize_job(job)

    assert out["semantic_match"] is None
    assert out["fit_analysis"] == {}
    assert out["auto_filtered"] == {}
    assert out["jd_status"] == "has_jd"

def test_columns_shadow_stale_raw_copies():
    job = _row(semantic_match=90.0, fit=True, fit_reason="new", fit_fp="new")

    assert _job_semantic_match(job) == 90.0
    assert _job_fit_verdict(job) == {"fit": True, "reason": "new"}
    assert _job_fit_fp(job) == "new"
    assert _score_sort_key(job) == 90.0

def test_description_source_precedence():
    assert _job_description_source(_row(description_source="manual")) == "manual"
    assert _job_description_source(_row(description_source="fetched")) == "fetched"
    assert _job_description_source(_row()) == ""

def test_job_source_info_names_ats_provider_without_exposing_board_token():
    info = _job_source_info(_row(source="ats", ats_provider="workday"))

    assert info == {"kind": "ats", "provider": "workday", "label": "Workday"}
    assert "token" not in info

def test_job_source_info_labels_custom_company_page():
    info = _job_source_info(_row(source="ats", ats_provider="custom"))

    assert info == {"kind": "ats", "provider": "custom", "label": "Company careers page"}

def test_job_source_info_names_original_jobspy_board():
    info = _job_source_info(_row(source="jobspy-api", source_site="indeed"))

    assert info == {"kind": "jobspy", "provider": "indeed", "label": "Indeed via JobSpy"}

def test_serializer_includes_source_info_for_frontend_cards():
    out = serialize_job(_row(source="ats", ats_provider="greenhouse"))

    assert out["source_info"] == {"kind": "ats", "provider": "greenhouse", "label": "Greenhouse"}
