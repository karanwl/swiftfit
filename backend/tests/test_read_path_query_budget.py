
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
import re

from sqlalchemy import Engine, event
from app.services.profile import career_profile
from app.services.resumes.tailoring.stages import layout

class Counter:

    def __init__(self) -> None:
        self.statements: list[str] = []

    def __enter__(self) -> "Counter":
        @event.listens_for(Engine, "after_cursor_execute")
        def _capture(_conn, _cursor, statement, _params, _context, _many) -> None:
            self.statements.append(" ".join(str(statement).split()))

        self._handler = _capture
        return self

    def __exit__(self, *_exc) -> None:
        event.remove(Engine, "after_cursor_execute", self._handler)

    def __len__(self) -> int:
        return len(self.statements)

    def hitting(self, table: str) -> int:

        pattern = re.compile(
            rf"\b(?:from|join|insert\s+into|update|delete\s+from)\s+{table}\b"
        )
        return sum(1 for statement in self.statements if pattern.search(statement.lower()))

    def writing(self, table: str) -> int:

        pattern = re.compile(
            rf"\b(?:insert\s+into|update|delete\s+from)\s+{table}\b"
        )
        return sum(1 for statement in self.statements if pattern.search(statement.lower()))

def _seed(db_sessions, register, email: str, *, jobs: int):
    from app.models.tables import (
        Application, CareerProfile,
        JobPosting, JobRecord, ResumeDocument, ResumeEntry, ResumeEntryBullet,
        ResumeSkill, UserSettings,
    )

    headers, user_id = register(email)
    now = datetime.now(timezone.utc)
    session = db_sessions()
    session.add(UserSettings(user_id=user_id))
    session.add(CareerProfile(user_id=user_id))
    document = ResumeDocument(user_id=user_id, candidate_name="Ada L", source_text="x" * 200)
    session.add(document)
    session.flush()
    session.add(ResumeSkill(document_id=document.id, name="sql", sort_order=0))
    entry = ResumeEntry(
        document_id=document.id, entry_type="experience", title="Analyst",
        organization="Org", dates="2020-2023", sort_order=0,
    )
    session.add(entry)
    session.flush()
    session.add(ResumeEntryBullet(entry_id=entry.id, text="Did a thing", sort_order=0))

    total = max(jobs * 2, 40)
    for index in range(total):
        session.add(
            JobPosting(
                id=f"{email[:3]}p{index:04d}", identity_key=f"url:{email[:3]}{index}",
                title=f"Data Analyst {index}", company=f"Co {index}",
                location="Toronto, ON",
                location_city="Toronto", location_region="ON", location_country="CA",
                # Long enough to matter if anything loads it by accident.
                description="A real description with substance. " * 200,
                url=f"https://example.com/{index}", url_hash=f"{email[:3]}{index}",
                is_active=True, posted_at=now - timedelta(days=1), last_seen_at=now,
            )
        )
    session.commit()

    # The saved jobs, which is what the counts below are measured against.
    for index in range(jobs):
        posting_id = f"{email[:3]}p{index + total // 2:04d}"
        session.add(
            JobRecord(id=f"{email[:3]}j{index}", user_id=user_id, posting_id=posting_id,
                      sort_order=index, status="new")
        )
        session.flush()
        session.add(
            Application(id=f"{email[:3]}a{index}", user_id=user_id,
                        job_id=f"{email[:3]}j{index}", status="interested")
        )
    session.commit()
    session.close()
    return headers

@pytest.mark.parametrize(
    "path",
    ["/api/workspace/applications"],
)
def test_a_list_costs_the_same_whether_it_holds_two_rows_or_forty(
    client, db_sessions, register, path
):

    small = _seed(db_sessions, register, "small@example.com", jobs=2)
    large = _seed(db_sessions, register, "large@example.com", jobs=40)

    with Counter() as small_count:
        assert client.get(path, headers=small).status_code == 200
    with Counter() as large_count:
        assert client.get(path, headers=large).status_code == 200

    assert len(large_count) == len(small_count), (
        f"{path} issues {len(large_count) - len(small_count)} extra statements for "
        f"38 more jobs — it is querying per row.\n"
        + "\n".join(sorted(set(large_count.statements) - set(small_count.statements))[:5])
    )


def _seed_editable_resume(db_sessions, register, email: str):

    from app.models.tables import (
        CareerProfile, ResumeDocument, ResumeEntry, ResumeEntryBullet, ResumeSkill,
    )

    headers, user_id = register(email)
    session = db_sessions()
    session.add(CareerProfile(user_id=user_id))
    document = ResumeDocument(user_id=user_id, candidate_name="Ada L", source_text="x" * 200)
    session.add(document)
    session.flush()
    for index, name in enumerate(["sql", "python", "dbt", "tableau", "spark"]):
        session.add(ResumeSkill(document_id=document.id, name=name, sort_order=index))
    for entry_type in ("experience", "education"):
        for index in range(4):
            entry = ResumeEntry(
                document_id=document.id, entry_type=entry_type,
                title=f"{entry_type} {index}", organization=f"Org {index}",
                dates="2020-2023", sort_order=index,
            )
            session.add(entry)
            session.flush()
            for order in range(5):
                session.add(
                    ResumeEntryBullet(
                        entry_id=entry.id, text=f"Did {order}, cut cost 42%",
                        sort_order=order,
                    )
                )
    session.commit()
    session.close()
    return headers

def test_a_save_that_cannot_move_a_row_does_not_rewrite_the_rows(
    client, db_sessions, register
):

    headers = _seed_editable_resume(db_sessions, register, "autosave@example.com")
    document = client.get("/api/workspace/resume", headers=headers).json()

    with Counter() as unchanged:
        assert client.put(
            "/api/workspace/resume", headers=headers,
            json={"resume": document["resume"], "layout": document.get("layout")},
        ).status_code == 200

    layout = dict(document.get("layout") or {})
    layout["hidden_sections"] = ["projects"]
    with Counter() as layout_only:
        assert client.put(
            "/api/workspace/resume", headers=headers,
            json={"resume": document["resume"], "layout": layout},
        ).status_code == 200

    # WRITES, not reads. The first save of a document whose `structured` column
    # has never been set still READS the rows — that is where `before` comes
    # from — and reading them is how it knows not to rewrite them.
    for counter, what in ((unchanged, "an identical save"), (layout_only, "a layout-only save")):
        assert counter.writing("resume_entry_bullets") == 0, f"{what} rewrote the bullets"
        assert counter.writing("resume_entries") == 0, f"{what} rewrote the entries"
        assert counter.writing("resume_skills") == 0, f"{what} rewrote the skills"

def test_an_edit_that_does_move_a_row_still_writes_it(client, db_sessions, register):

    from sqlalchemy import select

    from app.models.tables import ResumeEntry, ResumeEntryBullet

    headers = _seed_editable_resume(db_sessions, register, "realedit@example.com")
    document = client.get("/api/workspace/resume", headers=headers).json()

    edited = dict(document["resume"])
    experience = [dict(item) for item in (edited.get("experience") or [])]
    experience[0] = {**experience[0], "title": "Staff Analyst", "bullets": ["Rebuilt reporting"]}
    edited["experience"] = experience
    assert client.put(
        "/api/workspace/resume", headers=headers,
        json={"resume": edited, "layout": document.get("layout")},
    ).status_code == 200

    session = db_sessions()
    stored = session.scalars(
        select(ResumeEntry)
        .where(ResumeEntry.entry_type == "experience")
        .order_by(ResumeEntry.sort_order)
    ).all()
    assert stored[0].title == "Staff Analyst"
    bullets = session.scalars(
        select(ResumeEntryBullet.text)
        .where(ResumeEntryBullet.entry_id == stored[0].id)
        .order_by(ResumeEntryBullet.sort_order)
    ).all()
    assert list(bullets) == ["Rebuilt reporting"]
    session.close()

def test_changing_a_stage_does_not_re_read_the_user_row(client, db_sessions, register):

    from app.models.tables import Application, JobPosting, JobRecord, UserSettings

    headers, user_id = register("stage@example.com")
    session = db_sessions()
    session.add(UserSettings(user_id=user_id))
    session.add(JobPosting(id="sp1", identity_key="url:sp1", title="Analyst", url_hash="sp1"))
    session.flush()
    session.add(JobRecord(id="sj1", user_id=user_id, posting_id="sp1", sort_order=0, status="new"))
    session.flush()
    session.add(Application(id="sa1", user_id=user_id, job_id="sj1", status="interested"))
    session.commit()
    session.close()

    with Counter() as counter:
        assert client.post(
            "/api/workspace/jobs/sj1/select", headers=headers, json={"status": "applied"}
        ).status_code == 200

    # One for the session dependency, and no more.
    assert counter.hitting("users") == 1
    # `select_job` never calls a model, so it must not resolve an LLM config —
    # that is a `user_settings` read plus a decrypt of the stored secrets.
    assert counter.hitting("user_settings") == 0
