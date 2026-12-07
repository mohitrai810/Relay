
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from relay.database import Base


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid4()),
    )

    name: Mapped[str] = mapped_column(
        String(120),
        unique=True,
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )


class ConversationSource(Base):
    """A user-provided share link attached to a Relay project."""

    __tablename__ = "conversation_sources"
    __table_args__ = (
        UniqueConstraint("project_id", "source_url", name="uq_source_project_url"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    platform: Mapped[str] = mapped_column(String(32), nullable=False)
    source_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )


class SourceSnapshot(Base):
    """Latest bounded raw HTML snapshot for a saved source, stored locally."""

    __tablename__ = "source_snapshots"

    source_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("conversation_sources.id", ondelete="CASCADE"),
        primary_key=True,
    )
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    body: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )


class Conversation(Base):
    """Provider-neutral normalized conversation imported from one source."""

    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    source_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("conversation_sources.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    parser_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    imported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )


class ConversationMessage(Base):
    """An ordered message with provider identity and branch provenance."""

    __tablename__ = "conversation_messages"
    __table_args__ = (
        UniqueConstraint("conversation_id", "sequence", name="uq_message_sequence"),
        CheckConstraint("sequence >= 0", name="ck_message_sequence_nonnegative"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    provider_message_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    role: Mapped[str] = mapped_column(String(24), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_provider_message_id: Mapped[str | None] = mapped_column(
        String(256), nullable=True
    )
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)


class ExtractionScan(Base):
    """Record that a message was evaluated by a particular extraction ruleset."""

    __tablename__ = "extraction_scans"

    message_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("conversation_messages.id", ondelete="CASCADE"),
        primary_key=True,
    )
    ruleset_version: Mapped[str] = mapped_column(String(64), primary_key=True)
    scanned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )


class ExtractionRun(Base):
    """Auditable state for one consented external-model extraction attempt."""

    __tablename__ = "extraction_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'completed', 'partial', 'failed')",
            name="ck_extraction_run_status",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(256), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(64), nullable=False)
    role_policy: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="running", nullable=False)
    consented_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    message_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    batch_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    candidate_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rejected_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    safe_error_code: Mapped[str | None] = mapped_column(String(64))


class ExtractionBatch(Base):
    """Independently committed request batch and retry status."""

    __tablename__ = "extraction_batches"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'completed', 'retryable', 'failed')",
            name="ck_extraction_batch_status",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("extraction_runs.id", ondelete="CASCADE"), nullable=False
    )
    batch_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="running", nullable=False)
    message_ids_json: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    input_chars: Mapped[int] = mapped_column(Integer, nullable=False)
    input_tokens_estimate: Mapped[int] = mapped_column(Integer, nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    last_error_detail: Mapped[str | None] = mapped_column(String(500))
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProjectAssertion(Base):
    """A reviewable project memory item with explicit provenance."""

    __tablename__ = "project_assertions"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('decision', 'constraint', 'task', 'failure', 'claim', 'question', 'fact')",
            name="ck_assertion_kind",
        ),
        CheckConstraint(
            "status IN ('proposed', 'accepted', 'rejected', 'superseded')",
            name="ck_assertion_status",
        ),
        CheckConstraint(
            "origin IN ('user', 'conversation', 'repository', 'test')",
            name="ck_assertion_origin",
        ),
        CheckConstraint(
            "implementation_state IN ('not_started', 'in_progress', 'claimed', 'artifact_found', 'implemented', 'unknown')",
            name="ck_assertion_implementation_state",
        ),
        CheckConstraint(
            "validation_state IN ('not_run', 'passed', 'failed', 'inconclusive')",
            name="ck_assertion_validation_state",
        ),
        CheckConstraint(
            "status != 'accepted' OR user_confirmed = 1",
            name="ck_accepted_requires_confirmation",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="proposed", nullable=False)
    origin: Mapped[str] = mapped_column(String(24), nullable=False)
    evidence_message_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("conversation_messages.id", ondelete="SET NULL")
    )
    evidence_ref: Mapped[str | None] = mapped_column(String(2048))
    implementation_state: Mapped[str] = mapped_column(
        String(24), default="unknown", nullable=False
    )
    validation_state: Mapped[str] = mapped_column(
        String(24), default="not_run", nullable=False
    )
    implementation_ref: Mapped[str | None] = mapped_column(String(2048))
    validation_ref: Mapped[str | None] = mapped_column(String(2048))
    user_confirmed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AssertionSupersession(Base):
    """Auditable relation showing which accepted item replaced another."""

    __tablename__ = "assertion_supersessions"
    __table_args__ = (
        CheckConstraint(
            "old_assertion_id != replacement_assertion_id",
            name="ck_supersession_distinct_items",
        ),
    )

    old_assertion_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("project_assertions.id", ondelete="CASCADE"), primary_key=True
    )
    replacement_assertion_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("project_assertions.id", ondelete="CASCADE"),
        nullable=False,
    )
    superseded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )


class RepositorySnapshot(Base):
    """Read-only Git state observed for a project repository."""

    __tablename__ = "repository_snapshots"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    repository_path: Mapped[str] = mapped_column(String(4096), nullable=False)
    head_commit: Mapped[str] = mapped_column(String(64), nullable=False)
    branch: Mapped[str | None] = mapped_column(String(256), nullable=True)
    changed_files: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    files: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    inspected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )


class RepositoryFileEvidence(Base):
    """Hash-only evidence for an explicitly selected repository file."""

    __tablename__ = "repository_file_evidence"
    __table_args__ = (
        UniqueConstraint(
            "repository_snapshot_id", "file_path", name="uq_repo_file_snapshot_path"
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    repository_snapshot_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("repository_snapshots.id", ondelete="CASCADE"),
        nullable=False,
    )
    file_path: Mapped[str] = mapped_column(String(2048), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    line_count: Mapped[int] = mapped_column(Integer, nullable=False)
    start_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    inspected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )


class RepositoryExcerpt(Base):
    """Locally retained text explicitly selected for a task handoff."""

    __tablename__ = "repository_excerpts"
    __table_args__ = (
        UniqueConstraint(
            "repository_snapshot_id", "file_path", "start_line", "end_line",
            name="uq_repo_excerpt_snapshot_path_range",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    repository_snapshot_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("repository_snapshots.id", ondelete="CASCADE"),
        nullable=False,
    )
    file_path: Mapped[str] = mapped_column(String(2048), nullable=False)
    file_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    excerpt_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    selected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )


class RepositoryTestResult(Base):
    """User-recorded validation result tied to an observed repository snapshot."""

    __tablename__ = "repository_test_results"
    __table_args__ = (
        CheckConstraint("exit_code >= 0", name="ck_repo_test_exit_code_nonnegative"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    repository_snapshot_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("repository_snapshots.id", ondelete="CASCADE"),
        nullable=False,
    )
    task: Mapped[str | None] = mapped_column(String(4000))
    command: Mapped[str] = mapped_column(String(1000), nullable=False)
    exit_code: Mapped[int] = mapped_column(Integer, nullable=False)
    summary: Mapped[str] = mapped_column(String(1000), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(2048), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
