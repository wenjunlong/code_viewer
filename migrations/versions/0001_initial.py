"""Create the frozen V1 core schema.

Revision ID: 0001
Revises: none
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

SCHEMAS = ("meta", "core", "staging", "read_ui", "read_llm")


def _id_type() -> sa.types.TypeEngine:
    return sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _json_type() -> sa.types.TypeEngine:
    return sa.JSON().with_variant(JSONB(), "postgresql")


def _schema(name: str) -> str | None:
    return None if op.get_bind().dialect.name == "sqlite" else name


def _ref(schema: str, table: str, column: str = "id") -> str:
    prefix = f"{schema}." if _schema(schema) else ""
    return f"{prefix}{table}.{column}"


def _metadata() -> sa.MetaData:
    metadata = sa.MetaData()

    sa.Table(
        "project",
        metadata,
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column("slug", sa.String(63), nullable=False, unique=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("default_view", sa.String(20), nullable=False),
        sa.Column("retention_count", sa.Integer(), nullable=False),
        sa.Column("config_revision", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("disabled_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("retention_count >= 1 AND retention_count <= 500"),
        schema=_schema("meta"),
    )
    sa.Table(
        "repository",
        metadata,
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "project_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "project"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("local_path", sa.Text(), nullable=False),
        sa.Column("include_globs", _json_type(), nullable=False),
        sa.Column("exclude_globs", _json_type(), nullable=False),
        sa.Column("config_revision", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("project_id", "name"),
        sa.UniqueConstraint("project_id", "local_path"),
        schema=_schema("meta"),
    )
    sa.Table(
        "db_connection",
        metadata,
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "project_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "project"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("engine", sa.String(30), nullable=False),
        sa.Column("host", sa.String(253), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("database_name", sa.String(200), nullable=False),
        sa.Column("environment", sa.String(80), nullable=False),
        sa.Column("credential_ref", sa.String(500), nullable=False),
        sa.Column("allowed_schemas", _json_type(), nullable=False),
        sa.Column("config_revision", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("project_id", "name"),
        schema=_schema("meta"),
    )
    sa.Table(
        "analysis_input",
        metadata,
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "project_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "project"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("branch_key", sa.String(200), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("state", sa.String(30), nullable=False),
        sa.Column("config_snapshot", _json_type(), nullable=False),
        sa.Column("failure", _json_type()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("ready_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("project_id", "branch_key", "fingerprint"),
        schema=_schema("meta"),
    )
    sa.Table(
        "analysis_job",
        metadata,
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "project_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "project"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "input_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "analysis_input"), ondelete="SET NULL"),
        ),
        sa.Column("job_kind", sa.String(30), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(200)),
        sa.Column("target_fingerprint", sa.String(64)),
        sa.Column("progress", _json_type(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("lease_owner", sa.String(200)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False),
        sa.Column("error", _json_type()),
        sa.Column("created_by", sa.String(200), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("project_id", "idempotency_key"),
        sa.Index("analysis_job_claim_idx", "priority", "created_at"),
        schema=_schema("meta"),
    )
    sa.Table(
        "artifact",
        metadata,
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "project_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "project"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("artifact_kind", sa.String(50), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("media_type", sa.String(200), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("project_id", "sha256"),
        sa.UniqueConstraint("storage_key"),
        schema=_schema("core"),
    )
    sa.Table(
        "repository_snapshot",
        metadata,
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "input_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "analysis_input"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "repository_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "repository"), ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("git_head_oid", sa.String(64)),
        sa.Column("git_tree_oid", sa.String(64), nullable=False),
        sa.Column("dirty", sa.Boolean(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column(
            "captured_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("input_id", "repository_id"),
        schema=_schema("core"),
    )
    sa.Table(
        "evidence",
        metadata,
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "input_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "analysis_input"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("evidence_kind", sa.String(50), nullable=False),
        sa.Column(
            "artifact_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "artifact"), ondelete="RESTRICT"),
        ),
        sa.Column("locator", _json_type(), nullable=False),
        sa.Column("excerpt_sha256", sa.String(64)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema=_schema("core"),
    )
    sa.Table(
        "fact_object",
        metadata,
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "project_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "project"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("object_kind", sa.String(50), nullable=False),
        sa.Column("stable_key", sa.String(1000), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("project_id", "stable_key"),
        sa.Index("fact_object_kind_idx", "project_id", "object_kind"),
        schema=_schema("core"),
    )
    sa.Table(
        "fact_version",
        metadata,
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "object_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "fact_object"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("qualified_name", sa.Text()),
        sa.Column("attributes", _json_type(), nullable=False),
        sa.Column(
            "primary_evidence_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "evidence"), ondelete="RESTRICT"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("object_id", "content_hash"),
        sa.UniqueConstraint("object_id", "id"),
        schema=_schema("core"),
    )
    sa.Table(
        "input_fact",
        metadata,
        sa.Column(
            "input_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "analysis_input"), ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "object_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "fact_object"), ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "fact_version_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "fact_version"), ondelete="RESTRICT"),
            nullable=False,
        ),
        schema=_schema("core"),
    )
    sa.Table(
        "fact_relation",
        metadata,
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "input_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "analysis_input"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("relation_key", sa.String(1000), nullable=False),
        sa.Column("relation_kind", sa.String(80), nullable=False),
        sa.Column(
            "from_object_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "fact_object"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "to_object_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "fact_object"), ondelete="CASCADE"),
        ),
        sa.Column("unresolved_target", sa.Text()),
        sa.Column("certainty", sa.String(20), nullable=False),
        sa.Column("attributes", _json_type(), nullable=False),
        sa.Column(
            "evidence_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "evidence"), ondelete="RESTRICT"),
        ),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("input_id", "relation_key"),
        sa.Index("fact_relation_from_idx", "input_id", "from_object_id", "relation_kind"),
        schema=_schema("core"),
    )
    sa.Table(
        "model_run",
        metadata,
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "job_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "analysis_job"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "input_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "analysis_input"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("target_key", sa.String(500), nullable=False),
        sa.Column("task_type", sa.String(80), nullable=False),
        sa.Column("provider", sa.String(100), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("config_revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("input_tokens", sa.BigInteger()),
        sa.Column("output_tokens", sa.BigInteger()),
        sa.Column(
            "result_artifact_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "artifact"), ondelete="RESTRICT"),
        ),
        sa.Column("error", _json_type()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        schema=_schema("core"),
    )
    sa.Table(
        "understanding_node",
        metadata,
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "project_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "project"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("node_kind", sa.String(80), nullable=False),
        sa.Column("stable_key", sa.String(500), nullable=False),
        sa.Column(
            "focus_object_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "fact_object"), ondelete="SET NULL"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("project_id", "stable_key"),
        schema=_schema("core"),
    )
    sa.Table(
        "understanding_version",
        metadata,
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "node_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "understanding_node"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("completion_meaning", sa.Text()),
        sa.Column("details", _json_type(), nullable=False),
        sa.Column(
            "model_run_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "model_run"), ondelete="SET NULL"),
        ),
        sa.Column("author_type", sa.String(20), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("node_id", "content_hash"),
        schema=_schema("core"),
    )
    sa.Table(
        "input_understanding",
        metadata,
        sa.Column(
            "input_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "analysis_input"), ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "node_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "understanding_node"), ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "understanding_version_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "understanding_version"), ondelete="RESTRICT"),
        ),
        sa.Column("validity", sa.String(30), nullable=False),
        schema=_schema("core"),
    )
    sa.Table(
        "understanding_evidence",
        metadata,
        sa.Column(
            "understanding_version_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "understanding_version"), ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "evidence_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "evidence"), ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column("role", sa.String(80), primary_key=True),
        schema=_schema("core"),
    )
    sa.Table(
        "result_dependency",
        metadata,
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "understanding_version_id",
            _id_type(),
            sa.ForeignKey(_ref("core", "understanding_version"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("upstream_kind", sa.String(80), nullable=False),
        sa.Column("upstream_key", sa.String(500), nullable=False),
        sa.Column("upstream_hash", sa.String(64), nullable=False),
        sa.Column("role", sa.String(80), nullable=False),
        sa.Column("query_spec", _json_type()),
        sa.UniqueConstraint(
            "understanding_version_id", "upstream_kind", "upstream_key", "role"
        ),
        schema=_schema("core"),
    )
    sa.Table(
        "publication",
        metadata,
        sa.Column("id", _id_type(), primary_key=True, autoincrement=True),
        sa.Column(
            "project_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "project"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sequence", sa.BigInteger(), nullable=False),
        sa.Column(
            "input_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "analysis_input"), ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "job_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "analysis_job"), ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "base_publication_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "publication"), ondelete="RESTRICT"),
        ),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("summary", _json_type(), nullable=False),
        sa.Column(
            "published_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("pinned", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("project_id", "sequence"),
        sa.UniqueConstraint("job_id"),
        schema=_schema("meta"),
    )
    sa.Table(
        "project_state",
        metadata,
        sa.Column(
            "project_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "project"), ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "current_publication_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "publication"), ondelete="RESTRICT"),
        ),
        sa.Column(
            "target_input_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "analysis_input"), ondelete="SET NULL"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema=_schema("meta"),
    )
    sa.Table(
        "ui_document",
        metadata,
        sa.Column(
            "job_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "analysis_job"), ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("document_kind", sa.String(50), primary_key=True),
        sa.Column("document_key", sa.String(200), primary_key=True),
        sa.Column("payload", _json_type(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        schema=_schema("staging"),
    )
    sa.Table(
        "document",
        metadata,
        sa.Column(
            "publication_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "publication"), ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "project_id",
            _id_type(),
            sa.ForeignKey(_ref("meta", "project"), ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("document_kind", sa.String(50), primary_key=True),
        sa.Column("document_key", sa.String(200), primary_key=True),
        sa.Column("payload", _json_type(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Index("read_document_lookup_idx", "project_id", "document_kind", "document_key"),
        schema=_schema("read_ui"),
    )
    return metadata


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for schema in SCHEMAS:
            bind.execute(sa.text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
    _metadata().create_all(bind=bind, checkfirst=False)


def downgrade() -> None:
    bind = op.get_bind()
    _metadata().drop_all(bind=bind, checkfirst=False)
    if bind.dialect.name == "postgresql":
        for schema in reversed(SCHEMAS):
            bind.execute(sa.text(f'DROP SCHEMA IF EXISTS "{schema}"'))
