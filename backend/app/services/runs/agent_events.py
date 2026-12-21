

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models.tables import AgentRun


def next_agent_event_sequence(db: Session, run_id: str) -> int:

    value = db.execute(
        update(AgentRun)
        .where(AgentRun.id == run_id)
        .values(next_event_sequence=AgentRun.next_event_sequence + 1)
        .returning(AgentRun.next_event_sequence)
        .execution_options(synchronize_session=False)
    ).scalar_one()
    return int(value) - 1
