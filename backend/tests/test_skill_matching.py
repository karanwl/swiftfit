

from __future__ import annotations

import json
import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("AUTH_SECRET", "test-secret-not-a-real-one-1234567890")

from app.services.matching import skill_matching


def test_extracts_canonical_skills_from_a_jd():
    skills = skill_matching.extract_skills(
        "Data Analyst",
        "You will use Python and SQL every day. Experience with Microsoft "
        "Excel and Power BI is required. Tableau is a plus.",
    )

    assert "Python" in skills
    assert "Microsoft Excel" in skills
    assert "Microsoft Power BI" in skills
    assert "Tableau" in skills


def test_aliases_collapse_onto_one_canonical_name():

    skills = skill_matching.extract_skills(
        "",
        "Must know Power BI and be an expert in Microsoft Power BI.",
    )

    assert skills.count("Microsoft Power BI") == 1
    assert skills[0] == "Microsoft Power BI"


def test_multi_word_matches_rank_above_single_word_matches():

    skills = skill_matching.extract_skills(
        "",
        "SAP APO is required.",
    )

    assert "SAP" in skills
    assert "SAP APO" in skills
    assert skills.index("SAP APO") < skills.index("SAP")


def test_unknown_text_yields_nothing():
    assert skill_matching.extract_skills("", "flibbertigibbet wibble wozzle") == []


def test_the_apply_instruction_is_not_a_skill():

    skills = skill_matching.extract_skills(
        "Registered Nurse (RN) - ICU",
        "Provide direct patient care on a 32-bed unit. If you are a current "
        "employee, please click here to log in to Workday to use the internal "
        "application process. Work Shift Workday Night (United States of America)",
    )

    assert "Workday" not in skills


def test_a_role_that_is_actually_about_workday_still_yields_it():

    skills = skill_matching.extract_skills(
        "Workday HCM Analyst",
        "You will own our Workday HCM configuration and Workday Payroll "
        "integrations. Existing employees should log in to Workday to apply.",
    )

    assert "Workday" in skills


def test_the_social_footer_is_not_a_skill():

    skills = skill_matching.extract_skills(
        "Warehouse Associate",
        "Pick and pack orders in a fast-paced environment. Follow us on "
        "Instagram and Facebook, and join our community on LinkedIn.",
    )

    assert "Instagram" not in skills
    assert "Facebook" not in skills
    assert "LinkedIn" not in skills


def test_a_role_that_is_actually_about_instagram_still_yields_it():
    skills = skill_matching.extract_skills(
        "Social Media Manager",
        "Own the content calendar across Instagram and TikTok. You will plan, "
        "shoot and schedule Instagram Reels weekly.",
    )

    assert "Instagram" in skills


def test_extraction_refuses_to_know_who_posted_the_job():

    import inspect

    parameters = inspect.signature(skill_matching.extract_skills).parameters
    assert "ats_provider" not in parameters
    assert "company" not in parameters


def test_the_bare_ambiguous_aliases_are_gone_from_the_shipped_gazetteer():

    index = skill_matching._alias_index()

    assert "workstation" not in index
    assert "workday" not in index
    assert index.get("vmware workstation") == "VMWare Workstation", "the product name stays"
    assert index.get("workday hcm") == "Workday", "the qualified form replaces the bare one"


def test_the_hint_covers_every_pattern_literal():

    import re as _re

    literals = set()
    for pattern in (skill_matching._APPLY_CHROME_RE, skill_matching._SOCIAL_CHROME_RE):
        # Words of 4+ letters in the source, minus regex keywords and the verbs
        # that only ever appear next to a hint word rather than instead of one.
        for word in _re.findall(r"[a-z][a-z ]{3,}", pattern.pattern):
            literals.add(word.strip())

    vendors = {
        "workday", "icims", "taleo", "greenhouse", "smartrecruiters",
        "lever", "ashby", "workable", "instagram", "facebook", "linkedin",
        "youtube", "tiktok", "twitter", "social media",
    }
    covered = set(skill_matching._CHROME_HINTS)
    assert vendors <= covered, f"not gated for: {sorted(vendors - covered)}"
    # And every vendor the patterns actually name is in that set.
    named = {word for word in literals if word in vendors}
    assert named <= covered


def test_a_posting_with_no_chrome_word_is_returned_unchanged():

    text = "Provide direct patient care on a 32-bed unit. Requires BLS and ACLS."
    assert skill_matching._strip_boilerplate(text) == text


def test_the_short_circuit_does_not_change_what_is_stripped():

    chrome = (
        "Provide patient care. Please log in to Workday to apply. "
        "Follow us on Instagram for updates."
    )
    stripped = skill_matching._strip_boilerplate(chrome)
    assert "patient care" in stripped
    assert "Workday" not in stripped
    assert "Instagram" not in stripped


# ── What the free tools ask of it, which the corpus pipeline never does ──────


def test_a_skill_ending_a_sentence_is_still_a_skill():

    found = skill_matching.extract_skills(
        "Data Analyst", "Five years of experience in Python. Also Kubernetes."
    )
    assert "Python" in found
    assert "Kubernetes" in found


def test_the_exact_phrase_still_wins_over_the_stripped_one():

    aliases = skill_matching._alias_index()
    period_aliases = [
        alias
        for alias in aliases
        if alias.endswith(".")
        # Longer than the window the extractor slides, so it could never have
        # matched — a pre-existing limit, not this rule's business.
        and len(skill_matching._tokens(alias)) <= skill_matching.MAX_PHRASE_WORDS
    ]
    assert period_aliases, "the guard below is pointless if none exist"
    for alias in period_aliases:
        assert skill_matching.extract_skills("", f"We run {alias} here every day"), alias


def test_it_reads_a_resume_as_well_as_a_posting():

    resume = "Built dashboards in Tableau, wrote transformations in dbt, deployed on AWS."
    found = skill_matching.extract_skills("", resume, limit=50)
    assert {"Tableau", "dbt"} <= set(found)


def test_context_matching_cannot_restore_skills_from_application_chrome():
    found = skill_matching.extract_skills(
        "Analyst", "Please apply using Python, Workday and Excel."
    )
    assert "Workday" not in found
    assert "Microsoft Excel" not in found


def test_a_tool_list_in_the_title_is_evidence_too():
    found = skill_matching.extract_skills("Go, Python Developer", "Build services.")
    assert {"Go", "Python"} <= set(found)
