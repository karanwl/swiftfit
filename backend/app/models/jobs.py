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
from sqlalchemy.orm import Mapped, mapped_column, query_expression, relationship
from app.db import Base
from app.models.base import (
    FINAL_RESUME_ARTIFACT, JSONDocument, LIVE_RUN_STATUSES,
    SINGLETON_RUN_KINDS, _has_nul, _live_kinds_predicate,
    _strip_nul, json_document, )

class JobIntentCache(Base):
    """Candidate-blind job analysis reusable across exact repeated postings.

    The key binds the complete prompt, provider, and model. The prompt itself is
    never stored, and the cached value contains job facts only—never a resume.
    A bounded lifetime prevents an unversioned provider alias from pinning one
    historical model response forever.
    """

    __tablename__ = "job_intent_cache"

    cache_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    data: Mapped[dict] = mapped_column(json_document(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

class CompanyBoard(Base):


    __tablename__ = "company_boards"
    __table_args__ = (
        UniqueConstraint("provider", "token", name="uq_company_boards_provider_token"),
        Index("ix_company_boards_active_verified", "active", "last_verified_at"),
        Index("ix_company_boards_crawl_due", "active", "last_crawled_at", "crawl_claimed_until"),
        Index("ix_company_boards_recovery_due", "active", "retry_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String(24), nullable=False)
    token: Mapped[str] = mapped_column(String(120), nullable=False)
    board_url: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    display_name: Mapped[str] = mapped_column(String(240), default="", nullable=False)
    source: Mapped[str] = mapped_column(String(24), default="", nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    crawl_claimed_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recovery_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    role_count: Mapped[int] = mapped_column(default=0, nullable=False)
    surfaced_count: Mapped[int] = mapped_column(default=0, nullable=False)
    engaged_count: Mapped[int] = mapped_column(default=0, nullable=False)
    last_status: Mapped[str] = mapped_column(String(24), default="", nullable=False)
    last_error: Mapped[str] = mapped_column(Text, default="", nullable=False)
    consecutive_failures: Mapped[int] = mapped_column(default=0, nullable=False)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_crawl_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_fetch_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_store_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_crawl_phases: Mapped[dict] = mapped_column(
        json_document(), default=dict, nullable=False
    )
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_crawled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class JobPosting(Base):


    __tablename__ = "job_postings"
    __table_args__ = (
        UniqueConstraint("identity_key", name="uq_job_postings_identity_key"),
        Index(
            "uq_job_postings_url_hash",
            "url_hash",
            unique=True,
            postgresql_where=text("url_hash <> ''"),
            sqlite_where=text("url_hash <> ''"),
        ),
        Index(
            "ix_job_postings_provider_identity",
            "ats_provider",
            "source_site",
            "provider_job_id",
        ),
        Index("ix_job_postings_active_posted", "is_active", "posted_at"),
        Index(
            "ix_job_postings_area",
            "is_active",
            "location_country",
            "location_region",
            "location_city",
        ),
        Index("ix_job_postings_active_remote", "is_active", "is_remote"),
        Index("ix_job_postings_facets_version", "facets_version"),
        # The embedding queue's selection: live, and long enough to embed.
        Index("ix_job_postings_embeddable", "is_active", "description_chars"),
        Index("ix_job_postings_active_created", "is_active", "created_at"),
        Index("ix_job_postings_jd_fetch_due", "is_active", "jd_fetch_next_at"),
        Index("ix_job_postings_board_seen", "source_board_id", "last_seen_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    identity_key: Mapped[str] = mapped_column(String(320), nullable=False)
    source: Mapped[str] = mapped_column(String(80), default="unknown", nullable=False)
    title: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    company: Mapped[str] = mapped_column(String(240), default="", nullable=False)
    location: Mapped[str] = mapped_column(String(240), default="", nullable=False)
    url: Mapped[str] = mapped_column(Text, default="", nullable=False)
    url_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    description_source: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    ats_provider: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    provider_job_id: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    source_site: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    salary_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    salary_min_annual: Mapped[int | None] = mapped_column(Integer, nullable=True)
    salary_max_annual: Mapped[int | None] = mapped_column(Integer, nullable=True)
    salary_currency: Mapped[str] = mapped_column(String(3), default="", nullable=False)
    salary_period: Mapped[str] = mapped_column(String(6), default="", nullable=False)
    # "" when the posting names no closing date, which is the overwhelming
    # majority — measured at 1.0% of the corpus stating one.
    application_deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    source_board_id: Mapped[int | None] = mapped_column(
        ForeignKey("company_boards.id", ondelete="SET NULL"), nullable=True
    )
    posted_at_text: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    location_city: Mapped[str | None] = mapped_column(String(120), nullable=True)
    location_region: Mapped[str | None] = mapped_column(String(8), nullable=True)
    location_country: Mapped[str | None] = mapped_column(String(2), nullable=True)
    is_remote: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    work_arrangement: Mapped[str] = mapped_column(String(12), default="", nullable=False)
    employment_type: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    provider_work_arrangement: Mapped[str] = mapped_column(String(12), default="", nullable=False)
    provider_employment_type: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    education: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    required_years: Mapped[int | None] = mapped_column(Integer, nullable=True)
    skills: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    clearance_required: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # "" | "obtainable" | "active" | "required" — clearance_required is the
    # union of the last three, kept so existing filters read unchanged.
    clearance_status: Mapped[str] = mapped_column(String(12), default="", nullable=False)
    visa_sponsorship: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    # OWNED BY ADMIN, mapped here to be read. The facets sweep derives these
    # (Admin migrations 0043/0044 created them); the widths are copied from
    # Admin's model and must move with it. `facet_certainty` carries the
    # extractor's tier per facet, and `"assumed:<value>"` for the base-rate
    # default of a facet the posting never states — never written to the
    # facet's own column, which the corpus filters read.
    required_languages: Mapped[str] = mapped_column(String(500), default="[]", nullable=False)
    shift_components: Mapped[str] = mapped_column(String(120), default="[]", nullable=False)
    travel_percent: Mapped[int | None] = mapped_column(Integer, nullable=True)
    facet_certainty: Mapped[str] = mapped_column(String(200), default="{}", nullable=False)
    facets_version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    #: The posting id of this posting's duplicate-group leader — its OWN id when
    #: it stands alone, "" when the sweep has not reached it.
    #:
    #: ONE JOB AN EMPLOYER POSTED MANY TIMES, once per location or per
    #: requisition. Measured on production: 36.6% of the 1,485,982 active
    #: postings that state a company and a title are redundant under
    #: (company, title), and one live group is 7,630 copies of a single
    #: pharmacy-technician posting across 3,104 locations. On one real account
    #: 30 of the top 80 ranked entries were redundant, 19 of them byte-identical
    #: copies of one Farm Boy posting that the reranker read nineteen times and
    #: scored from apply/78 to maybe/68 on identical text.
    #:
    #: DECLARED HERE, DERIVED AND MIGRATED IN ADMIN, exactly as the title-shape
    #: and facet columns are: corpus schema belongs to Admin's
    #: `alembic_version_admin` ledger, and a migration on this side that so much
    #: as names `job_postings` fails the build. The columns and their indexes
    #: come from Admin's 0040; `services/posting_dedupe` there is the single
    #: definition of what a group means.
    dedupe_group_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    dedupe_version: Mapped[int] = mapped_column(
        SmallInteger, default=0, server_default=text("0"), nullable=False
    )

    # The role family the title names, with the level and the noise removed —
    # `Senior Software Engineer, Backend (Remote)` -> `software engineer`. The
    # grouping key and the URL for the public collection pages; NULL means
    # "names no role we would publish a page for" and is never a bucket.
    #
    # DECLARED HERE, DERIVED AND MIGRATED IN ADMIN. This service only READS
    # these, the same way it reads every other facet column: corpus schema
    # belongs to the Admin repository's `alembic_version_admin` ledger, and
    # `test_no_user_migration_touches_a_corpus_table` fails the build if a
    # migration on this side so much as names `job_postings`. The columns and
    # their indexes come from Admin's 0029; `services/title_shape` there is the
    # single definition of what they mean.
    title_canonical: Mapped[str | None] = mapped_column(String(120), nullable=True)
    title_seniority: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    title_shape_version: Mapped[int] = mapped_column(
        SmallInteger, default=0, server_default=text("0"), nullable=False
    )

    jd_fetch_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    jd_fetch_next_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    jd_fetch_claimed_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    inactive_reason: Mapped[str] = mapped_column(String(24), default="", nullable=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    description_preview: Mapped[str | None] = query_expression()
    description_length: Mapped[int | None] = query_expression()
    description_chars: Mapped[int] = mapped_column(
        Integer, Computed("length(description)", persisted=True), nullable=False
    )


def _posting_property(name: str, default=None):
    def getter(job):
        posting = job.posting
        return getattr(posting, name) if posting is not None else default

    def setter(job, value):
        if job.posting is None:
            token = uuid.uuid4().hex
            job.posting = JobPosting(id=token, identity_key=f"transient:{token}")
        setattr(job.posting, name, value)

    return property(getter, setter)

class JobRecord(Base):


    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_user_created", "user_id", "created_at"),
        Index("ix_jobs_user_status_updated", "user_id", "status", "updated_at"),
        Index("ix_jobs_jd_fetch_due", "jd_fetch_next_at"),
        UniqueConstraint("user_id", "posting_id", name="uq_jobs_user_posting"),
        UniqueConstraint("id", "user_id", name="uq_jobs_id_user"),
        CheckConstraint("sort_order >= 0", name="ck_jobs_sort_order_nonnegative"),
        CheckConstraint("jd_fetch_wave >= 0 AND jd_fetch_attempts >= 0", name="ck_jobs_fetch_counts_nonnegative"),
        CheckConstraint(
            "semantic_match IS NULL OR (semantic_match >= 0 AND semantic_match <= 100)",
            name="ck_jobs_semantic_match_range",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    posting_id: Mapped[str] = mapped_column(
        ForeignKey("job_postings.id", ondelete="RESTRICT"), index=True, nullable=False
    )
    posting: Mapped[JobPosting] = relationship(lazy="joined")
    sort_order: Mapped[int] = mapped_column(default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(40), default="found", nullable=False)
    jd_fetch_next_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    jd_fetch_wave: Mapped[int] = mapped_column(default=0, nullable=False)
    jd_fetch_attempted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    jd_fetch_attempts: Mapped[int] = mapped_column(default=0, nullable=False)
    semantic_match: Mapped[float | None] = mapped_column(nullable=True)
    #: What the ranking said about this posting when the user saved it:
    #: ``{"score": float, "promoted": bool, "fit": {...}}``, copied off their
    #: :class:`UserMatchEntry` by ``adopt_corpus_match``. A COPY, deliberately —
    #: the entry it came from is a cache keyed on the profile text and is
    #: emptied whenever that text changes, and this is a record of a decision
    #: rather than of the current ranking's opinion. NULL for jobs saved before
    #: this existed, and for any job that did not come from the corpus.
    #:
    #: Not to be confused with ``fit`` below, which is the older per-job
    #: fit-check: one boolean and a sentence, from a different pass.
    assay: Mapped[dict | None] = mapped_column(json_document(), nullable=True)
    fit: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    fit_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    fit_fp: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    auto_filtered_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    source = _posting_property("source", "unknown")
    title = _posting_property("title", "")
    company = _posting_property("company", "")
    location = _posting_property("location", "")
    url = _posting_property("url", "")
    url_hash = _posting_property("url_hash", "")
    description = _posting_property("description", "")
    description_source = _posting_property("description_source", "")
    ats_provider = _posting_property("ats_provider", "")
    provider_job_id = _posting_property("provider_job_id", "")
    source_site = _posting_property("source_site", "")
    salary_text = _posting_property("salary_text", "")
    source_board_id = _posting_property("source_board_id", None)
    posted_at_text = _posting_property("posted_at_text", "")
    posted_at = _posting_property("posted_at")
    posting_first_seen_at = _posting_property("created_at")
    #: WHETHER THE CRAWL STILL FINDS IT. The one fact on a saved job that can
    #: change after the user saves it: everything else proxied above is the
    #: posting as it was written, and this is the corpus's current opinion of
    #: whether it is still on the employer's board.
    #:
    #: Defaults TRUE when there is no posting behind the record, because the
    #: honest reading of "we have nothing to check" is not "expired".
    is_active = _posting_property("is_active", True)
    #: When the crawl last saw it listed. NULL for a posting no sweep has
    #: confirmed since it was acquired, which is why the surfaces that show it
    #: must not require it to render the fact above.
    last_seen_at = _posting_property("last_seen_at")


