

from datetime import date, datetime
import uuid

from sqlalchemy import (
    Computed,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, query_expression, relationship
from sqlalchemy.types import TypeDecorator

from app.db import Base


from app.models.base import (
    FINAL_RESUME_ARTIFACT, JSONDocument, LIVE_RUN_STATUSES,
    SINGLETON_RUN_KINDS, _has_nul, _live_kinds_predicate,
    _strip_nul, json_document, )

# Separate vector space: never cast existing 3072-dimensional rows to this width.
















from app.models.users import AdminSetting, User, UserSettings





from app.models.runs import (AgentArtifact, AgentEvent, AgentRun, AgentRunCheckpoint, ExternalTailoringStep, SchedulerLease, TailoringPromptPreset)





#: Run kinds for which one live run per user is the correct invariant, enforced
#: by a partial unique index rather than by a SELECT-then-INSERT. Tailoring is
#: deliberately absent: batch tailoring creates several runs for one user on
#: purpose and executes them in order.

#: The statuses that mean "this run is still the fleet's problem".




from app.models.metering import LlmBudget, LlmBudgetCooldown, LlmProviderSlot, LlmUsageDaily













#: The one artifact name that is a DOCUMENT rather than a trace.
#:
#: Every other row in `agent_artifacts` records how a run reached its answer —
#: raw model text, intermediate plans — and is reproducible by re-running.
#: `final_resume` IS the answer: the structured resume the inline builder edits
#: and the only thing the PDF and DOCX renderers can draw from. Losing it does
#: not lose a trace, it takes away the file the whole product exists to produce.
#:
#: NAMED HERE, BESIDE THE TABLE, because the writers (`pipeline.complete_run_node`,
#: `revision._save_final_resume_artifact`), the readers (`_structured_draft`) and
#: the retention sweep that must NOT delete it all have to agree on one string.
#: They previously agreed by coincidence — four separate literals — and the
#: sweep was the one that did not know the name meant anything.




from app.models.jobs import CompanyBoard, JobIntentCache, JobPosting, JobRecord, _posting_property





from app.models.career_profile import CareerProfile, CareerResumeRisk

























from app.models.resumes import (
    InterviewPrep, ResumeDocument, ResumeEntry, ResumeEntryBullet,
    ResumeSkill,
)











from app.models.applications import Application






































































from app.models.integrations import AgentApiKey, AssistantClient, AssistantToken











