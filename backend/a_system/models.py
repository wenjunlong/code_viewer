from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base

JsonType = JSON().with_variant(JSONB(), "postgresql")
IdType = BigInteger().with_variant(Integer(), "sqlite")


class Project(Base):
    __tablename__ = "project"
    __table_args__ = (
        CheckConstraint("retention_count >= 1 AND retention_count <= 500"),
        {"schema": "meta"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(63), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    default_view: Mapped[str] = mapped_column(String(20), default="data", nullable=False)
    retention_count: Mapped[int] = mapped_column(Integer, default=20, nullable=False)
    config_revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Repository(Base):
    __tablename__ = "repository"
    __table_args__ = (
        UniqueConstraint("project_id", "name"),
        UniqueConstraint("project_id", "local_path"),
        {"schema": "meta"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("meta.project.id", ondelete="CASCADE"), nullable=False
    )
    database_connection_id: Mapped[int | None] = mapped_column(
        ForeignKey("meta.db_connection.id", ondelete="SET NULL")
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    local_path: Mapped[str] = mapped_column(Text, nullable=False)
    include_globs: Mapped[list[str]] = mapped_column(JsonType, default=lambda: ["**/*"])
    exclude_globs: Mapped[list[str]] = mapped_column(JsonType, default=list)
    config_revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class DatabaseConnection(Base):
    __tablename__ = "db_connection"
    __table_args__ = (UniqueConstraint("project_id", "name"), {"schema": "meta"})

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("meta.project.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    engine: Mapped[str] = mapped_column(String(30), default="postgresql", nullable=False)
    host: Mapped[str] = mapped_column(String(253), nullable=False)
    port: Mapped[int] = mapped_column(Integer, default=5432, nullable=False)
    database_name: Mapped[str] = mapped_column(String(200), nullable=False)
    environment: Mapped[str] = mapped_column(String(80), nullable=False)
    credential_ref: Mapped[str] = mapped_column(String(500), nullable=False)
    allowed_schemas: Mapped[list[str]] = mapped_column(JsonType, nullable=False)
    config_revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AnalysisInput(Base):
    __tablename__ = "analysis_input"
    __table_args__ = (
        UniqueConstraint("project_id", "branch_key", "fingerprint"),
        {"schema": "meta"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("meta.project.id", ondelete="CASCADE"), nullable=False
    )
    branch_key: Mapped[str] = mapped_column(String(200), default="main", nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(30), default="preparing", nullable=False)
    config_snapshot: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    failure: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AnalysisJob(Base):
    __tablename__ = "analysis_job"
    __table_args__ = (
        UniqueConstraint("project_id", "idempotency_key"),
        UniqueConstraint("project_id", "id", name="analysis_job_project_id_id_key"),
        UniqueConstraint(
            "project_id", "id", "input_id", name="analysis_job_project_id_id_input_id_key"
        ),
        Index("analysis_job_claim_idx", "priority", "created_at"),
        {"schema": "meta"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("meta.project.id", ondelete="CASCADE"), nullable=False
    )
    input_id: Mapped[int | None] = mapped_column(
        ForeignKey("meta.analysis_input.id", ondelete="SET NULL")
    )
    job_kind: Mapped[str] = mapped_column(String(30), default="analyze", nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="queued", nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(200))
    target_fingerprint: Mapped[str | None] = mapped_column(String(64))
    progress: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    attempt: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(String(200))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    error: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    created_by: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JobIdempotencyKey(Base):
    __tablename__ = "job_idempotency_key"
    __table_args__ = (
        CheckConstraint("length(idempotency_key) >= 8 AND length(idempotency_key) <= 200"),
        ForeignKeyConstraint(
            ("project_id", "job_id"),
            ("meta.analysis_job.project_id", "meta.analysis_job.id"),
            ondelete="CASCADE",
        ),
        {"schema": "meta"},
    )

    project_id: Mapped[int] = mapped_column(primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    job_id: Mapped[int] = mapped_column(nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Artifact(Base):
    __tablename__ = "artifact"
    __table_args__ = (
        UniqueConstraint("project_id", "sha256"),
        UniqueConstraint("storage_key"),
        {"schema": "core"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("meta.project.id", ondelete="CASCADE"), nullable=False
    )
    artifact_kind: Mapped[str] = mapped_column(String(50), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    storage_key: Mapped[str] = mapped_column(Text, nullable=False)
    media_type: Mapped[str] = mapped_column(
        String(200), default="application/octet-stream", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class RepositorySnapshot(Base):
    __tablename__ = "repository_snapshot"
    __table_args__ = (
        UniqueConstraint("input_id", "repository_id"),
        {"schema": "core"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    input_id: Mapped[int] = mapped_column(
        ForeignKey("meta.analysis_input.id", ondelete="CASCADE"), nullable=False
    )
    repository_id: Mapped[int] = mapped_column(
        ForeignKey("meta.repository.id", ondelete="RESTRICT"), nullable=False
    )
    git_head_oid: Mapped[str | None] = mapped_column(String(64))
    git_tree_oid: Mapped[str] = mapped_column(String(64), nullable=False)
    dirty: Mapped[bool] = mapped_column(Boolean, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(40), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Evidence(Base):
    __tablename__ = "evidence"
    __table_args__ = (
        Index(
            "evidence_lookup_idx",
            "input_id",
            "evidence_kind",
            "artifact_id",
            "excerpt_sha256",
        ),
        {"schema": "core"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    input_id: Mapped[int] = mapped_column(
        ForeignKey("meta.analysis_input.id", ondelete="CASCADE"), nullable=False
    )
    evidence_kind: Mapped[str] = mapped_column(String(50), nullable=False)
    artifact_id: Mapped[int | None] = mapped_column(
        ForeignKey("core.artifact.id", ondelete="RESTRICT")
    )
    locator: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False)
    excerpt_sha256: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class FactObject(Base):
    __tablename__ = "fact_object"
    __table_args__ = (
        UniqueConstraint("project_id", "stable_key"),
        Index("fact_object_kind_idx", "project_id", "object_kind"),
        {"schema": "core"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("meta.project.id", ondelete="CASCADE"), nullable=False
    )
    object_kind: Mapped[str] = mapped_column(String(50), nullable=False)
    stable_key: Mapped[str] = mapped_column(String(1000), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class FactVersion(Base):
    __tablename__ = "fact_version"
    __table_args__ = (
        UniqueConstraint("object_id", "content_hash"),
        UniqueConstraint("object_id", "id"),
        {"schema": "core"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    object_id: Mapped[int] = mapped_column(
        ForeignKey("core.fact_object.id", ondelete="CASCADE"), nullable=False
    )
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    qualified_name: Mapped[str | None] = mapped_column(Text)
    attributes: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    primary_evidence_id: Mapped[int | None] = mapped_column(
        ForeignKey("core.evidence.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class InputFact(Base):
    __tablename__ = "input_fact"
    __table_args__ = ({"schema": "core"},)

    input_id: Mapped[int] = mapped_column(
        ForeignKey("meta.analysis_input.id", ondelete="CASCADE"), primary_key=True
    )
    object_id: Mapped[int] = mapped_column(
        ForeignKey("core.fact_object.id", ondelete="CASCADE"), primary_key=True
    )
    fact_version_id: Mapped[int] = mapped_column(
        ForeignKey("core.fact_version.id", ondelete="RESTRICT"), nullable=False
    )


class FactRelation(Base):
    __tablename__ = "fact_relation"
    __table_args__ = (
        UniqueConstraint("input_id", "relation_key"),
        Index("fact_relation_from_idx", "input_id", "from_object_id", "relation_kind"),
        {"schema": "core"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    input_id: Mapped[int] = mapped_column(
        ForeignKey("meta.analysis_input.id", ondelete="CASCADE"), nullable=False
    )
    relation_key: Mapped[str] = mapped_column(String(1000), nullable=False)
    relation_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    from_object_id: Mapped[int] = mapped_column(
        ForeignKey("core.fact_object.id", ondelete="CASCADE"), nullable=False
    )
    to_object_id: Mapped[int | None] = mapped_column(
        ForeignKey("core.fact_object.id", ondelete="CASCADE")
    )
    unresolved_target: Mapped[str | None] = mapped_column(Text)
    certainty: Mapped[str] = mapped_column(String(20), nullable=False)
    attributes: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    evidence_id: Mapped[int | None] = mapped_column(
        ForeignKey("core.evidence.id", ondelete="RESTRICT")
    )
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class Publication(Base):
    __tablename__ = "publication"
    __table_args__ = (
        UniqueConstraint("project_id", "sequence"),
        UniqueConstraint("project_id", "id", name="publication_project_id_id_key"),
        UniqueConstraint(
            "project_id", "id", "input_id", name="publication_project_id_id_input_id_key"
        ),
        UniqueConstraint("job_id"),
        {"schema": "meta"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("meta.project.id", ondelete="CASCADE"), nullable=False
    )
    sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    input_id: Mapped[int] = mapped_column(
        ForeignKey("meta.analysis_input.id", ondelete="RESTRICT"), nullable=False
    )
    job_id: Mapped[int] = mapped_column(
        ForeignKey("meta.analysis_job.id", ondelete="RESTRICT"), nullable=False
    )
    base_publication_id: Mapped[int | None] = mapped_column(
        ForeignKey("meta.publication.id", ondelete="RESTRICT")
    )
    status: Mapped[str] = mapped_column(String(20), default="published", nullable=False)
    summary: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    pinned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class ProjectState(Base):
    __tablename__ = "project_state"
    __table_args__ = ({"schema": "meta"},)

    project_id: Mapped[int] = mapped_column(
        ForeignKey("meta.project.id", ondelete="CASCADE"), primary_key=True
    )
    current_publication_id: Mapped[int | None] = mapped_column(
        ForeignKey("meta.publication.id", ondelete="RESTRICT")
    )
    target_input_id: Mapped[int | None] = mapped_column(
        ForeignKey("meta.analysis_input.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class StagedDocument(Base):
    __tablename__ = "ui_document"
    __table_args__ = ({"schema": "staging"},)

    job_id: Mapped[int] = mapped_column(
        ForeignKey("meta.analysis_job.id", ondelete="CASCADE"), primary_key=True
    )
    document_kind: Mapped[str] = mapped_column(String(50), primary_key=True)
    document_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)


class ReadDocument(Base):
    __tablename__ = "document"
    __table_args__ = (
        Index("read_document_lookup_idx", "project_id", "document_kind", "document_key"),
        {"schema": "read_ui"},
    )

    publication_id: Mapped[int] = mapped_column(
        ForeignKey("meta.publication.id", ondelete="CASCADE"), primary_key=True
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("meta.project.id", ondelete="CASCADE"), nullable=False
    )
    document_kind: Mapped[str] = mapped_column(String(50), primary_key=True)
    document_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DbCapture(Base):
    __tablename__ = "db_capture"
    __table_args__ = (UniqueConstraint("input_id", "connection_id"), {"schema": "core"})

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    input_id: Mapped[int] = mapped_column(
        ForeignKey("meta.analysis_input.id", ondelete="CASCADE"), nullable=False
    )
    connection_id: Mapped[int] = mapped_column(
        ForeignKey("meta.db_connection.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(40), nullable=False)
    database_version: Mapped[str | None] = mapped_column(Text)
    scope: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    completeness: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)
    raw_artifact_id: Mapped[int | None] = mapped_column(
        ForeignKey("core.artifact.id", ondelete="RESTRICT")
    )
    fingerprint: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeat"
    __table_args__ = ({"schema": "meta"},)

    worker_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    version: Mapped[str] = mapped_column(String(50), nullable=False)
    capabilities: Mapped[list[str]] = mapped_column(JsonType, default=list, nullable=False)
    current_job_id: Mapped[int | None] = mapped_column(
        ForeignKey("meta.analysis_job.id", ondelete="SET NULL")
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ModelRun(Base):
    __tablename__ = "model_run"
    __table_args__ = ({"schema": "core"},)

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(
        ForeignKey("meta.analysis_job.id", ondelete="CASCADE"), nullable=False
    )
    input_id: Mapped[int] = mapped_column(
        ForeignKey("meta.analysis_input.id", ondelete="CASCADE"), nullable=False
    )
    target_key: Mapped[str] = mapped_column(String(500), nullable=False)
    task_type: Mapped[str] = mapped_column(String(80), nullable=False)
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    config_revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    result_artifact_id: Mapped[int | None] = mapped_column(
        ForeignKey("core.artifact.id", ondelete="RESTRICT")
    )
    error: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Investigation(Base):
    __tablename__ = "investigation"
    __table_args__ = (
        UniqueConstraint("job_id"),
        ForeignKeyConstraint(
            ("project_id", "publication_id", "input_id"),
            ("meta.publication.project_id", "meta.publication.id", "meta.publication.input_id"),
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ("project_id", "job_id", "input_id"),
            (
                "meta.analysis_job.project_id",
                "meta.analysis_job.id",
                "meta.analysis_job.input_id",
            ),
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ("project_id", "base_publication_id"),
            ("meta.publication.project_id", "meta.publication.id"),
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "investigation_kind IN ('question', 'gap', 'refinement', 'impact', 'remediation')"
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'partial', 'failed', "
            "'cancelled', 'exhausted')"
        ),
        Index("investigation_project_created_idx", "project_id", "created_at", "id"),
        {"schema": "meta"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("meta.project.id", ondelete="CASCADE"), nullable=False
    )
    publication_id: Mapped[int] = mapped_column(nullable=False)
    input_id: Mapped[int] = mapped_column(
        ForeignKey("meta.analysis_input.id", ondelete="CASCADE"), nullable=False
    )
    job_id: Mapped[int] = mapped_column(nullable=False)
    base_publication_id: Mapped[int | None] = mapped_column()
    investigation_kind: Mapped[str] = mapped_column(String(30), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    target_kind: Mapped[str | None] = mapped_column(String(30))
    target_key: Mapped[str | None] = mapped_column(String(1000))
    status: Mapped[str] = mapped_column(String(30), default="queued", nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    model_config_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    budget: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False)
    result_artifact_id: Mapped[int | None] = mapped_column(
        ForeignKey("core.artifact.id", ondelete="RESTRICT")
    )
    result_sha256: Mapped[str | None] = mapped_column(String(64))
    stop_reason: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    created_by: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InvestigationStep(Base):
    __tablename__ = "investigation_step"
    __table_args__ = (
        UniqueConstraint("investigation_id", "sequence"),
        CheckConstraint("action_kind IN ('tool', 'final')"),
        Index("investigation_step_lookup_idx", "investigation_id", "sequence"),
        {"schema": "core"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    investigation_id: Mapped[int] = mapped_column(
        ForeignKey("meta.investigation.id", ondelete="CASCADE"), nullable=False
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    model_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("core.model_run.id", ondelete="SET NULL")
    )
    action_kind: Mapped[str] = mapped_column(String(20), nullable=False)
    rationale_summary: Mapped[str | None] = mapped_column(String(500))
    tool_name: Mapped[str | None] = mapped_column(String(80))
    arguments: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    arguments_sha256: Mapped[str | None] = mapped_column(String(64))
    observation_artifact_id: Mapped[int | None] = mapped_column(
        ForeignKey("core.artifact.id", ondelete="RESTRICT")
    )
    observation_sha256: Mapped[str | None] = mapped_column(String(64))
    item_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    truncated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InvestigationClaim(Base):
    __tablename__ = "investigation_claim"
    __table_args__ = (
        UniqueConstraint("investigation_id", "sequence"),
        CheckConstraint("support_level IN ('supported', 'possible', 'unknown', 'contradicted')"),
        Index("investigation_claim_lookup_idx", "investigation_id", "sequence"),
        {"schema": "core"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    investigation_id: Mapped[int] = mapped_column(
        ForeignKey("meta.investigation.id", ondelete="CASCADE"), nullable=False
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    claim_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    statement_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    support_level: Mapped[str] = mapped_column(String(20), nullable=False)
    fact_keys: Mapped[list[str]] = mapped_column(JsonType, default=list, nullable=False)
    relation_keys: Mapped[list[str]] = mapped_column(JsonType, default=list, nullable=False)
    counter_evidence_ids: Mapped[list[int]] = mapped_column(JsonType, default=list, nullable=False)
    limitations: Mapped[list[str]] = mapped_column(JsonType, default=list, nullable=False)


class InvestigationClaimEvidence(Base):
    __tablename__ = "investigation_claim_evidence"
    __table_args__ = ({"schema": "core"},)

    claim_id: Mapped[int] = mapped_column(
        ForeignKey("core.investigation_claim.id", ondelete="CASCADE"), primary_key=True
    )
    evidence_id: Mapped[int] = mapped_column(
        ForeignKey("core.evidence.id", ondelete="RESTRICT"), primary_key=True
    )


class UnderstandingNode(Base):
    __tablename__ = "understanding_node"
    __table_args__ = (UniqueConstraint("project_id", "stable_key"), {"schema": "core"})

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("meta.project.id", ondelete="CASCADE"), nullable=False
    )
    node_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    stable_key: Mapped[str] = mapped_column(String(500), nullable=False)
    focus_object_id: Mapped[int | None] = mapped_column(
        ForeignKey("core.fact_object.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class UnderstandingVersion(Base):
    __tablename__ = "understanding_version"
    __table_args__ = (
        UniqueConstraint("node_id", "content_hash"),
        {"schema": "core"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    node_id: Mapped[int] = mapped_column(
        ForeignKey("core.understanding_node.id", ondelete="CASCADE"), nullable=False
    )
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    completion_meaning: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False)
    model_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("core.model_run.id", ondelete="SET NULL")
    )
    author_type: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class InputUnderstanding(Base):
    __tablename__ = "input_understanding"
    __table_args__ = ({"schema": "core"},)

    input_id: Mapped[int] = mapped_column(
        ForeignKey("meta.analysis_input.id", ondelete="CASCADE"), primary_key=True
    )
    node_id: Mapped[int] = mapped_column(
        ForeignKey("core.understanding_node.id", ondelete="CASCADE"), primary_key=True
    )
    understanding_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("core.understanding_version.id", ondelete="RESTRICT")
    )
    validity: Mapped[str] = mapped_column(String(30), nullable=False)


class UnderstandingEvidence(Base):
    __tablename__ = "understanding_evidence"
    __table_args__ = ({"schema": "core"},)

    understanding_version_id: Mapped[int] = mapped_column(
        ForeignKey("core.understanding_version.id", ondelete="CASCADE"), primary_key=True
    )
    evidence_id: Mapped[int] = mapped_column(
        ForeignKey("core.evidence.id", ondelete="RESTRICT"), primary_key=True
    )
    role: Mapped[str] = mapped_column(String(80), primary_key=True)


class ResultDependency(Base):
    __tablename__ = "result_dependency"
    __table_args__ = (
        UniqueConstraint("understanding_version_id", "upstream_kind", "upstream_key", "role"),
        {"schema": "core"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    understanding_version_id: Mapped[int] = mapped_column(
        ForeignKey("core.understanding_version.id", ondelete="CASCADE"), nullable=False
    )
    upstream_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    upstream_key: Mapped[str] = mapped_column(String(500), nullable=False)
    upstream_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[str] = mapped_column(String(80), nullable=False)
    query_spec: Mapped[dict[str, Any] | None] = mapped_column(JsonType)


class InsightIssue(Base):
    __tablename__ = "insight_issue"
    __table_args__ = (
        UniqueConstraint("project_id", "target_stable_key", "source_claim_hash"),
        CheckConstraint("target_kind IN ('flow', 'data_object')"),
        CheckConstraint("status IN ('open', 'resolved')"),
        CheckConstraint("revision >= 1"),
        Index("insight_issue_project_status_idx", "project_id", "status", "updated_at"),
        {"schema": "meta"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("meta.project.id", ondelete="CASCADE"), nullable=False
    )
    target_kind: Mapped[str] = mapped_column(String(30), nullable=False)
    source_target_id: Mapped[int] = mapped_column(IdType, nullable=False)
    target_stable_key: Mapped[str] = mapped_column(String(1000), nullable=False)
    source_publication_sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_claim_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    source_snapshot: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="open", nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_by: Mapped[str] = mapped_column(String(200), nullable=False)
    resolved_by: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InsightIssueEvent(Base):
    __tablename__ = "insight_issue_event"
    __table_args__ = (
        CheckConstraint("event_kind IN ('reported', 'commented', 'resolved', 'reopened')"),
        Index("insight_issue_event_issue_idx", "issue_id", "created_at", "id"),
        {"schema": "meta"},
    )

    id: Mapped[int] = mapped_column(IdType, primary_key=True, autoincrement=True)
    issue_id: Mapped[int] = mapped_column(
        ForeignKey("meta.insight_issue.id", ondelete="CASCADE"), nullable=False
    )
    event_kind: Mapped[str] = mapped_column(String(20), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
