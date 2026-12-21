from datetime import date, datetime
from typing import Literal, Any

from pydantic import BaseModel, ConfigDict, Field


class GoogleSignInPayload(BaseModel):
    credential: str = ""


class DeleteAccountPayload(BaseModel):


    credential: str = ""
    confirm: str = ""


class SettingsPayload(BaseModel):
    base_resume: str = ""
    llm_config: dict[str, Any] = Field(default_factory=dict)
    tailoring_prompt: str = ""


class TailoringPromptPreviewPayload(BaseModel):
    #: The prompt as it stands in the editor, saved or not.
    tailoring_prompt: str = ""


class TailoringPromptPresetPayload(BaseModel):
    name: str = ""
    body: str = ""


class AgentRunCreate(BaseModel):
    company: str = ""
    role_title: str = ""
    job_url: str = ""
    job_description: str = ""
    base_resume: str | None = None
    llm_config: dict[str, Any] = Field(default_factory=dict)
    #: Immutable account-level tailoring choices captured when this run is queued.
    resume_shape: dict[str, Any] = Field(default_factory=dict)


class ResumeRevisionRequest(BaseModel):
    feedback: str
    llm_config: dict[str, Any] = Field(default_factory=dict)


class ResumeShapeSection(BaseModel):
    key: str
    enabled: bool = True
    depth: str = "standard"
    #: The user's explicit cap on entries in this section (skill groups, work
    #: roles, projects); absent/null means dynamic. Typed `Any` ON PURPOSE: the
    #: server's rule is that a non-integer is IGNORED, and a typed `int | None`
    #: would have pydantic coerce "3" and 4.0 into 3 and 4 before
    #: `resume_shape.normalize` can decide — turning "ignore the junk" into
    #: "quietly accept a value the client did not mean". `layout` is untyped for
    #: the same reason. `normalize` is the one place these values are judged.
    max_entries: Any = None


class BaseResumePayload(BaseModel):


    resume: dict = Field(default_factory=dict)
    layout: dict = Field(default_factory=dict)


class ResumeEvidenceAnswer(BaseModel):
    """One answered question from the evidence interview: the bullet it was
    about (by ref, as `quality.review` addresses it), the question shown, and
    what the person typed. Bounded because the answer goes into a prompt."""

    ref: list[str | int] = Field(default_factory=list, max_length=12)
    question: str = Field(default="", max_length=300)
    answer: str = Field(default="", max_length=600)


class ResumeEvidenceAnswersPayload(BaseModel):

    answers: list[ResumeEvidenceAnswer] = Field(default_factory=list, max_length=12)
    #: Where the interview was answered from; the same component runs in both.
    surface: Literal["welcome", "settings"] = "settings"


class ResumeShapePayload(BaseModel):


    mode: str = ""
    max_pages: int = 1
    sections: list[ResumeShapeSection] = Field(default_factory=list)
    layout: dict[str, Any] = Field(default_factory=dict)
    headline_mode: Literal["written", "job_title", "skills_only", "custom", "none"] = "written"
    tailoring_mode: Literal["strict", "extended"] = "strict"
    exact_bullets: dict[str, int | None] = Field(default_factory=dict)
    custom_headline: str = Field(default="", max_length=80)
    entry_headlines: dict[str, bool] = Field(default_factory=dict)


class ResumeLayoutRequest(BaseModel):
    section_order: list[str] | None = None
    hidden_sections: list[str] = Field(default_factory=list)
    margin_vertical_in: float | None = None
    margin_horizontal_in: float | None = None
    #: 9.5 matches MIN_FONT_SIZE_PT (rendering.py) — a hand-set slider must not
    #: reach a size the fitter itself is no longer allowed to choose.
    font_size_pt: float | None = Field(default=None, ge=9.5, le=14.0)
    line_spacing: float | None = Field(default=None, ge=0.8, le=1.15)
    preserve_latex: bool = True
    #: Put the page metrics back under the fitter, ignoring the four numbers
    #: above. The way OUT of a hand-set layout that no longer fits — without it
    #: the only route back to a fitting page is guessing at four sliders, which
    #: is how a reader ends up with a two-page resume they did not ask for and
    #: cannot undo. Section order and hidden sections are still the reader's.
    fit: bool = False


class ResumeLatexSaveRequest(BaseModel):
    latex: str
    autosave: bool = False


class ResumeContentSaveRequest(BaseModel):

    resume: dict[str, Any] = Field(default_factory=dict)


class ResumeTextReplaceRequest(BaseModel):
    old_text: str
    new_text: str


class JobDescriptionPayload(BaseModel):
    description: str = ""


class JobLinkPayload(BaseModel):


    url: str = ""
    description: str = ""
    title: str = ""
    company: str = ""
    #: WHAT A READER FOUND, not a field the form asks for. The bookmarklet has
    #: always extracted a place off the job page and nothing carried it past the
    #: browser, so a posting we had otherwise identified was filed with a blank
    #: location. Like `title` and `company` it only ever fills a gap — see
    #: `start_tailoring_for_link`, where what the user typed outranks it.
    location: str = ""
    #: How the text arrived, for telemetry only: "link" (we read the page),
    #: "paste" (typed or copied in), "clip" (the bookmarklet read the page in
    #: the user's browser). Never trusted for anything but the event prop.
    via: str = ""


class SaveJobLinkPayload(JobLinkPayload):
    """Optional posting facts supplied with a saved external job; no page fetch."""

    salary_text: str = ""
    work_arrangement: Literal["", "remote", "hybrid", "onsite"] = ""
    employment_type: Literal["", "full_time", "part_time", "contract", "internship"] = ""


class SharedPostingPayload(BaseModel):


    #: What a phone's share sheet handed us, verbatim. A share from the Indeed
    #: APP is a link nothing can open plus one line of text, so the line is
    #: the whole of the evidence — parsed on the server (`shared_posting`)
    #: rather than the client, because the parsing is the part worth testing
    #: and fixing once.
    url: str = ""
    title: str = ""
    text: str = ""
    #: Filled when the user corrected the guess in the form. Then it outranks
    #: anything read out of the share.
    company: str = ""


class JobSelectPayload(BaseModel):
    status: str = "interested"
    notes: str = ""
    manual_status_change: bool = False
    reason: str = ""
    submitted_on: date | None = None  # the person's actual date, if known


class JobBatchTailorPayload(BaseModel):
    job_ids: list[str] = Field(default_factory=list, max_length=25)


class ResumeRiskNotePayload(BaseModel):
    risk_key: str
    explanation: str = Field(default="", max_length=1000)
    dismiss: bool = False


class OnboardingResumePayload(BaseModel):


    resume_text: str = Field(default="", max_length=200_000)


class SetupChangesPayload(BaseModel):
    """Only fields supplied by the person are replaced; omitted fields remain."""

    model_config = ConfigDict(extra="forbid")

    resume_text: str | None = Field(default=None, max_length=200_000)
    resume_length: Literal["one_page", "two_pages", "auto"] | None = None


class SetupApplyPayload(BaseModel):
    changes: SetupChangesPayload
    preview_token: str = Field(max_length=1024)
    confirmed: bool = False


class BaseResumeChange(BaseModel):
    """One proposed edit to the base resume, drafted by an assistant.

    `ref` is a path from the readiness review, e.g. ["experience", 0, "bullets", 2].
    `original` is the field's current text (for replace/remove) or the role's
    current title (for move_to_projects); a mismatch means the draft is stale.
    """

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=40, description="Your id for this change, unique in the batch.")
    op: Literal["replace", "add_bullet", "remove", "add_skill", "move_to_projects"]
    ref: list[str | int] | None = Field(
        default=None, max_length=8,
        description="Path from review_base_resume: a text field for replace/remove, an entry for add_bullet, a role for move_to_projects.",
    )
    original: str = Field(default="", max_length=2000, description="The exact current text at ref (role title for move_to_projects).")
    text: str = Field(default="", max_length=600, description="The new text: replacement, new bullet, skill name, or project name.")
    basis: Literal["user_answer", "user_material", "existing_resume"] = Field(
        default="existing_resume",
        description="Where the content came from. user_answer/user_material need the words quoted in source.",
    )
    source: str = Field(default="", max_length=4000, description="The person's answer or the material excerpt the draft is based on.")
    group: str = Field(default="", max_length=80, description="add_skill only: the skills group label to add to.")
    project_type: str = Field(default="", max_length=80, description="move_to_projects only: e.g. Personal, Freelance, Udacity.")
    reason: str = Field(default="", max_length=300, description="Which finding this addresses, in a few words.")


class BaseResumeChangesPayload(BaseModel):
    changes: list[BaseResumeChange] = Field(min_length=1, max_length=40)


class BaseResumeDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=40)
    decision: Literal["approve", "edit", "reject"]
    text: str = Field(default="", max_length=600, description="For edit: the person's own wording.")


class BaseResumeApplyPayload(BaseModel):
    changes: list[BaseResumeChange] = Field(min_length=1, max_length=40)
    decisions: list[BaseResumeDecision] = Field(min_length=1, max_length=40)
    preview_token: str = Field(max_length=1024)
    confirmed: bool = False


