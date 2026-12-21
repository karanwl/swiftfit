from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.services.applications.interview_prep import (
    _normalize_pack,
    build_interview_prep_prompt,
    interview_prep_application_ids,
)
from app.models.tables import InterviewPrep


def test_prompt_grounding_rules_and_split():
    stable, variable = build_interview_prep_prompt(
        "RESUME", "JD", "TelCo", "Analyst", fit_reason="fits", risk_notes="- gap: sabbatical"
    )
    for needle in ("GROUNDED", "GAPS ARE DEFENDED, NOT DENIED", "RESUME", "sabbatical"):
        assert needle in stable
    for needle in ("JD", "TelCo", "Analyst", "fits"):
        assert needle in variable
    assert "fit_assessment" in variable and "fit_assessment" not in stable


def test_normalize_drops_malformed_and_caps():
    pack = _normalize_pack({"prep": {
        "flash_cards": [{"front": "f", "back": "b"}, {"front": "", "back": "x"}, "junk"],
        "quiz": [
            {"question": "ok", "options": ["a", "b"], "answer_index": 0, "explanation": "e"},
            {"question": "bad", "options": ["a", "b"], "answer_index": 9},
            {"question": "thin", "options": ["only"], "answer_index": 0},
        ],
    }})

    assert pack is not None
    assert len(pack["flash_cards"]) == 1
    assert len(pack["quiz"]) == 1 and pack["quiz"][0]["question"] == "ok"


def test_normalize_rejects_unusable_output():
    assert _normalize_pack({"prep": {"summary": "words but no modules"}}) is None
    assert _normalize_pack(None) is None


def test_bulk_prep_flag_query():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    InterviewPrep.__table__.create(engine)
    db = sessionmaker(bind=engine, autocommit=False, autoflush=False)()
    db.add(InterviewPrep(user_id=1, application_id="a1", pack={"summary": "s"}))
    db.add(InterviewPrep(user_id=2, application_id="a9", pack={"summary": "s"}))
    db.commit()

    assert interview_prep_application_ids(db, 1, ["a1", "a2"]) == {"a1"}
    assert interview_prep_application_ids(db, 1, []) == set()


def _prep_db_with_pack():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    InterviewPrep.__table__.create(engine)
    db = sessionmaker(bind=engine, autocommit=False, autoflush=False)()
    db.add(InterviewPrep(user_id=1, application_id="a1", pack={
        "flash_cards": [{"front": "f1", "back": "b1"}, {"front": "f2", "back": "b2"}],
        "quiz": [{"question": "q", "options": ["a", "b", "c"], "answer_index": 1, "explanation": "e"}],
    }))
    db.commit()
    return db


def test_progress_persists_and_scores_against_the_stored_pack():
    from app.services.applications.interview_prep import save_prep_progress

    db = _prep_db_with_pack()
    user = SimpleNamespace(id=1)

    saved = save_prep_progress(db, user, "a1", {"quiz": {"0": {"picked": 1}}, "known_cards": [1]})

    assert saved["quiz"]["0"] == {"picked": 1, "correct": True}
    assert saved["known_cards"] == [1]
    row = db.query(InterviewPrep).filter_by(application_id="a1").one()
    assert row.pack["study_progress"]["quiz"]["0"]["correct"] is True


def test_progress_rejects_out_of_range_references():
    from app.services.applications.interview_prep import save_prep_progress

    db = _prep_db_with_pack()
    user = SimpleNamespace(id=1)

    saved = save_prep_progress(db, user, "a1", {
        "quiz": {"9": {"picked": 0}, "0": {"picked": 99}, "junk": {"picked": 0}},
        "known_cards": [0, 7, "x", -2],
    })

    assert saved["quiz"] == {}
    assert saved["known_cards"] == [0]


def test_progress_merges_quiz_answers_across_saves():
    from app.services.applications.interview_prep import save_prep_progress

    db = _prep_db_with_pack()
    user = SimpleNamespace(id=1)
    save_prep_progress(db, user, "a1", {"quiz": {"0": {"picked": 0}}})
    saved = save_prep_progress(db, user, "a1", {"known_cards": [0]})

    assert saved["quiz"]["0"]["picked"] == 0
    assert saved["known_cards"] == [0]


def _resume_lookup_db():
    from app.models.tables import AgentArtifact, AgentRun, Application, ResumeDocument, UserSettings

    engine = create_engine(
        "sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    for table in (
        AgentRun.__table__,
        AgentArtifact.__table__,
        Application.__table__,
        UserSettings.__table__,
        ResumeDocument.__table__,
    ):
        table.create(engine)
    db = sessionmaker(bind=engine, autocommit=False, autoflush=False)()
    db.add(UserSettings(user_id=1, llm_config={}))
    db.add(
        ResumeDocument(
            user_id=1,
            source_text="BASE " * 30,
        )
    )
    db.add(AgentRun(id="r1", user_id=1, status="completed", kind="tailoring", company="", role_title="",
                    job_url="", input={}, result={"resume": {"name": "FromResult"}, "latex": "L" * 100}))
    db.commit()
    return db


def test_prep_uses_the_final_resume_artifact_over_base():
    from app.services.applications.interview_prep import _resume_text_for_prep
    from app.models.tables import AgentArtifact, Application

    db = _resume_lookup_db()
    db.add(AgentArtifact(run_id="r1", name="final_resume", kind="json", data={"resume": {"name": "FromArtifact"}}))
    db.add(Application(id="a1", user_id=1, job_id=None, status="interview", tailored_run_id="r1"))
    db.commit()
    app = db.query(Application).one()

    text, source = _resume_text_for_prep(db, 1, app)

    assert source == "tailored" and "FromArtifact" in text and "BASE" not in text


def test_prep_prefers_manually_edited_latex_when_saved():
    from app.services.applications.interview_prep import _resume_text_for_prep
    from app.models.tables import AgentArtifact, Application

    db = _resume_lookup_db()
    db.add(AgentArtifact(run_id="r1", name="final_resume", kind="json", data={"resume": {"name": "FromArtifact"}}))
    db.add(AgentArtifact(run_id="r1", name="resume_latex", kind="text", data={"text": "EDITED-LATEX " * 20}))
    db.add(Application(
        id="a1",
        user_id=1,
        job_id=None,
        status="interview",
        tailored_run_id="r1",
        manual_latex_saved=True,
    ))
    db.commit()
    app = db.query(Application).one()

    text, source = _resume_text_for_prep(db, 1, app)

    assert source == "tailored_edited" and "EDITED-LATEX" in text


def test_prep_falls_back_to_run_result_then_base():
    from app.services.applications.interview_prep import _resume_text_for_prep
    from app.models.tables import Application

    db = _resume_lookup_db()
    db.add(Application(id="a1", user_id=1, job_id=None, status="interview", tailored_run_id="r1"))
    db.add(Application(id="a2", user_id=1, job_id=None, status="interview", tailored_run_id=None))
    db.commit()

    with_run = db.get(Application, "a1")
    text, source = _resume_text_for_prep(db, 1, with_run)
    assert source == "tailored" and "FromResult" in text

    without_run = db.get(Application, "a2")
    text, source = _resume_text_for_prep(db, 1, without_run)
    assert source == "base" and "BASE" in text


def test_pitch_and_card_kinds_normalize():
    pack = _normalize_pack({"prep": {
        "pitch": {"text": "Spoken pitch", "beats": ["a", "", "b"]},
        "flash_cards": [{"front": "f", "back": "b", "kind": "Behavioral"},
                        {"front": "f2", "back": "b2", "kind": "nonsense"}],
    }})

    assert pack["pitch"] == {"text": "Spoken pitch", "beats": ["a", "b"]}
    assert pack["flash_cards"][0]["kind"] == "behavioral"
    assert pack["flash_cards"][1]["kind"] == ""


def test_prompt_carries_format_and_number_probing_rules():
    stable, _ = build_interview_prep_prompt("R", "J")
    for needle in ("READ THE FORMAT FIRST", "EVERY NUMBER GETS PROBED", "pitch: the 60-90 second answer"):
        assert needle in stable
