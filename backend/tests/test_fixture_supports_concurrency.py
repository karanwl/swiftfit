

from __future__ import annotations

import threading

from app.models.tables import JobPosting


def test_sessions_get_independent_connections(db_sessions):
    first, second = db_sessions(), db_sessions()
    try:
        assert (
            first.connection().connection.dbapi_connection
            is not second.connection().connection.dbapi_connection
        ), "sessions share one connection — concurrent stages cannot be tested"
    finally:
        first.close()
        second.close()


def test_a_committed_row_is_visible_to_another_thread(db_sessions):

    writer = db_sessions()
    writer.add(
        JobPosting(
            id="concurrency-1",
            identity_key="url:concurrency-1",
            title="Analyst",
            company="Acme",
            description="x" * 500,
            is_active=True,
        )
    )
    writer.commit()
    writer.close()

    seen: list[str | None] = []

    def _read() -> None:
        reader = db_sessions()
        try:
            row = reader.get(JobPosting, "concurrency-1")
            seen.append(row.title if row else None)
        finally:
            reader.close()

    thread = threading.Thread(target=_read)
    thread.start()
    thread.join(timeout=10)

    assert seen == ["Analyst"], seen


def test_concurrent_writers_serialise_instead_of_failing(db_sessions):

    errors: list[Exception] = []
    barrier = threading.Barrier(4)

    def _write(index: int) -> None:
        barrier.wait()
        session = db_sessions()
        try:
            session.add(
                JobPosting(
                    id=f"writer-{index}",
                    identity_key=f"url:writer-{index}",
                    title=f"Role {index}",
                    company="Acme",
                    description="y" * 500,
                    is_active=True,
                )
            )
            session.commit()
        except Exception as exc:  # noqa: BLE001 - the point is to report it
            errors.append(exc)
            session.rollback()
        finally:
            session.close()

    threads = [threading.Thread(target=_write, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert errors == [], f"concurrent writers failed instead of waiting: {errors}"

    check = db_sessions()
    try:
        written = [
            check.get(JobPosting, f"writer-{i}") for i in range(4)
        ]
        assert all(row is not None for row in written), written
    finally:
        check.close()
