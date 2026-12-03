from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)


class ApiModel(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")


class UpdateModel(ApiModel):
    model_config = ConfigDict(json_schema_extra={"minProperties": 1})

    @model_validator(mode="after")
    def require_at_least_one_field(self) -> UpdateModel:
        if not self.model_fields_set:
            raise ValueError("at least one field must be provided")
        return self


class ProblemFieldError(ApiModel):
    field: str
    message: str


class Problem(ApiModel):
    type: str
    title: str
    status: int = Field(ge=400, le=599)
    detail: str | None = None
    instance: str | None = None
    code: str
    request_id: str
    errors: list[ProblemFieldError] | None = None


PROBLEM_RESPONSE: dict[str, Any] = {
    "model": Problem,
    "description": "Error response",
    "content": {
        "application/problem+json": {
            "schema": {"$ref": "#/components/schemas/Problem"},
        }
    },
}


class ProjectCreate(ApiModel):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    name: str = Field(min_length=1, max_length=200)
    default_view: Literal["data", "flow"] = "data"


class ProjectUpdate(UpdateModel):
    name: str = Field(default=None, min_length=1, max_length=200)
    default_view: Literal["data", "flow"] = None
    retention_count: int = Field(default=None, ge=1, le=500)


class PublicationRef(ApiModel):
    id: int
    sequence: int
    input_id: int
    published_at: datetime


class JobSummary(ApiModel):
    id: int
    status: str
    stage: str
    message: str | None = None


class ProjectOut(ApiModel):
    id: int
    slug: str
    name: str
    default_view: str
    retention_count: int
    config_revision: int
    created_at: datetime
    disabled_at: datetime | None
    current_publication_id: int | None = None
    current_publication: PublicationRef | None = None
    analysis_status: JobSummary | None = None


class ProjectPage(ApiModel):
    items: list[ProjectOut]
    next_cursor: str | None = None


class RepositoryCreate(ApiModel):
    name: str = Field(min_length=1, max_length=100)
    local_path: str = Field(min_length=1, max_length=2000)
    include_globs: list[str] = Field(default=["**/*"])
    exclude_globs: list[str] = Field(default=[])
    database_connection_id: int | None = Field(default=None, ge=1)


class RepositoryUpdate(UpdateModel):
    include_globs: list[str] = None
    exclude_globs: list[str] = None
    enabled: bool = None
    database_connection_id: int | None = Field(default=None, ge=1)


class RepositoryOut(ApiModel):
    id: int
    name: str
    local_path: str
    include_globs: list[str]
    exclude_globs: list[str]
    config_revision: int
    enabled: bool
    database_connection_id: int | None

    @field_serializer("local_path")
    def serialize_local_path(self, value: str) -> str:
        return Path(value).name


class DatabaseConnectionCreate(ApiModel):
    name: str = Field(min_length=1, max_length=100)
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(default=5432, ge=1, le=65535)
    database_name: str = Field(min_length=1, max_length=200)
    environment: str = Field(min_length=1, max_length=80)
    credential_ref: str = Field(min_length=1, max_length=500)
    allowed_schemas: list[str] = Field(min_length=1)

    @field_validator("allowed_schemas")
    @classmethod
    def unique_schemas(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value]
        if any(not item for item in cleaned) or len(cleaned) != len(set(cleaned)):
            raise ValueError("allowed_schemas must contain unique non-empty names")
        return cleaned


class DatabaseConnectionUpdate(UpdateModel):
    host: str = Field(default=None, min_length=1, max_length=253)
    port: int = Field(default=None, ge=1, le=65535)
    database_name: str = Field(default=None, min_length=1, max_length=200)
    environment: str = Field(default=None, min_length=1, max_length=80)
    credential_ref: str = Field(default=None, min_length=1, max_length=500)
    allowed_schemas: list[str] = Field(default=None, min_length=1)
    enabled: bool = None

    @field_validator("allowed_schemas")
    @classmethod
    def unique_schemas(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value]
        if any(not item for item in cleaned) or len(cleaned) != len(set(cleaned)):
            raise ValueError("allowed_schemas must contain unique non-empty names")
        return cleaned


class DatabaseConnectionOut(ApiModel):
    id: int
    name: str
    engine: str
    host: str
    port: int
    database_name: str
    environment: str
    credential_ref: str
    allowed_schemas: list[str]
    config_revision: int
    enabled: bool


class ConnectionScopeResult(ApiModel):
    schema_name: str = Field(alias="schema", serialization_alias="schema")
    visible: bool
    complete: bool
    object_counts: dict[str, int]
    limitation: str | None = None


class ConnectionTestResult(ApiModel):
    reachable: bool
    authenticated: bool
    database_version: str | None
    scopes: list[ConnectionScopeResult]


class ProjectDetail(ProjectOut):
    repositories: list[RepositoryOut]
    database_connections: list[DatabaseConnectionOut]


class AnalysisCreate(ApiModel):
    reason: str = Field(default="manual", max_length=500)
    branch_key: str = Field(default="main", min_length=1, max_length=200)
    generate_core_understanding: bool = True


class GenerationCreate(ApiModel):
    target_kind: Literal["flow", "data_object"]
    target_id: int = Field(ge=1)
    force: bool = False


class InvestigationTarget(ApiModel):
    kind: Literal["flow", "data_object", "fact"]
    id: int | None = Field(default=None, ge=1)
    key: str | None = Field(default=None, min_length=1, max_length=1000)

    @model_validator(mode="after")
    def require_identifier(self) -> InvestigationTarget:
        if self.id is None and self.key is None:
            raise ValueError("target requires id or key")
        return self


class InvestigationCreate(ApiModel):
    publication_sequence: int = Field(ge=1)
    kind: Literal["question", "gap", "refinement", "impact", "remediation"]
    question: str = Field(min_length=1, max_length=4000)
    target: InvestigationTarget | None = None
    base_publication_sequence: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def require_impact_base(self) -> InvestigationCreate:
        if self.kind == "impact" and self.base_publication_sequence is None:
            raise ValueError("impact investigation requires base_publication_sequence")
        return self


class InvestigationClaimOut(ApiModel):
    id: int
    sequence: int
    claim_kind: str
    statement: str
    support_level: Literal["supported", "possible", "unknown", "contradicted"]
    evidence_ids: list[int]
    fact_keys: list[str]
    relation_keys: list[str]
    counter_evidence_ids: list[int]
    limitations: list[str]


class InvestigationOut(ApiModel):
    id: int
    project_id: int
    publication_id: int
    publication_sequence: int
    input_id: int
    job_id: int
    base_publication_id: int | None
    investigation_kind: str
    question: str
    target_kind: str | None
    target_key: str | None
    status: Literal["queued", "running", "succeeded", "partial", "failed", "cancelled", "exhausted"]
    policy_version: int
    budget: dict[str, Any]
    result_sha256: str | None
    result: dict[str, Any] | None
    claims: list[InvestigationClaimOut]
    stop_reason: dict[str, Any] | None
    created_by: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class InvestigationPage(ApiModel):
    items: list[InvestigationOut]
    next_cursor: int | None


class InvestigationStepOut(ApiModel):
    id: int
    sequence: int
    action_kind: Literal["tool", "final"]
    tool_name: str | None
    status: str
    item_count: int
    truncated: bool
    observation_sha256: str | None
    started_at: datetime
    finished_at: datetime | None


class InvestigationStepPage(ApiModel):
    items: list[InvestigationStepOut]
    next_cursor: int | None


class JobProgress(ApiModel):
    stage: str = "snapshot"
    completed_units: int = 0
    total_units: int | None = None
    message: str | None = None


class JobOut(ApiModel):
    id: int
    project_id: int
    input_id: int | None
    job_kind: str
    status: str
    progress: dict[str, Any]
    cancel_requested: bool
    error: dict[str, Any] | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class SessionOut(ApiModel):
    id: str
    display_name: str
    role: str


class WorkerHeartbeatOut(ApiModel):
    worker_id: str
    version: str
    current_job_id: int | None
    last_heartbeat: datetime
    stale: bool


class InsightIssueCreate(ApiModel):
    publication_sequence: int = Field(ge=1)
    target_kind: Literal["flow", "data_object"]
    target_id: int = Field(ge=1)
    claim_index: int = Field(ge=0)
    note: str | None = Field(default=None, min_length=1, max_length=4000)


class InsightIssueComment(ApiModel):
    note: str = Field(min_length=1, max_length=4000)


class InsightIssueStatusUpdate(ApiModel):
    status: Literal["open", "resolved"]
    note: str = Field(min_length=1, max_length=4000)


class InsightIssueEventOut(ApiModel):
    id: int
    issue_id: int
    event_kind: Literal["reported", "commented", "resolved", "reopened"]
    note: str | None
    actor: str
    created_at: datetime


class InsightIssueSummary(ApiModel):
    id: int
    project_id: int
    target_kind: Literal["flow", "data_object"]
    source_target_id: int
    target_stable_key: str
    source_publication_sequence: int
    source_claim_hash: str
    source_snapshot: dict[str, Any]
    status: Literal["open", "resolved"]
    revision: int
    created_by: str
    resolved_by: str | None
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None
    current_target_id: int | None = None


class InsightIssueOut(InsightIssueSummary):
    events: list[InsightIssueEventOut]
    events_next_cursor: int | None = None


class PublishedEnvelope(ApiModel):
    project_id: int
    publication_id: int
    publication_sequence: int
    input_id: int
    data: dict[str, Any]


class PageDocument(ApiModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class UnderstandingMapLayer(PageDocument):
    key: Literal["system", "flows", "data", "evidence"]
    order: int = Field(ge=1, le=4)
    title: str = Field(min_length=1, max_length=120)
    summary: str = Field(min_length=1, max_length=500)
    target_kind: Literal["flow", "data_object"] | None
    target_ids: list[int] = Field(max_length=3)


class UnderstandingMap(PageDocument):
    schema_version: Literal[1]
    reading_direction: Literal["top_down"]
    layers: list[UnderstandingMapLayer] = Field(min_length=4, max_length=4)


class GraphNode(PageDocument):
    id: str = Field(min_length=1, max_length=300)
    stable_key: str = Field(min_length=1, max_length=1000)
    kind: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=500)
    summary: str | None = Field(default=None, max_length=2000)
    reference_kind: Literal["project", "flow", "data_object"] | None = None
    reference_id: int | None = Field(default=None, ge=1)
    certainty: Literal["declared", "certain", "possible", "unknown"]
    evidence_ids: list[int] = Field(default_factory=list)
    status: Literal["resolved", "unresolved", "external"] = "resolved"
    group_id: str | None = Field(default=None, max_length=300)
    attributes: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def require_reference_pair(self) -> GraphNode:
        if (self.reference_kind is None) != (self.reference_id is None):
            raise ValueError("graph node reference kind and id must be provided together")
        if self.status == "resolved" and self.reference_kind is None:
            raise ValueError("resolved graph node requires an object reference")
        return self


class GraphEdge(PageDocument):
    id: str = Field(min_length=1, max_length=1000)
    source: str = Field(min_length=1, max_length=300)
    target: str = Field(min_length=1, max_length=300)
    kind: str = Field(min_length=1, max_length=80)
    label: str | None = Field(default=None, max_length=500)
    certainty: Literal["declared", "certain", "possible", "unknown"]
    evidence_ids: list[int] = Field(default_factory=list)
    direction: Literal["forward", "reverse", "bidirectional"] = "forward"
    attributes: dict[str, Any] = Field(default_factory=dict)


class GraphCoverage(PageDocument):
    complete: bool
    included_node_count: int = Field(ge=0)
    total_node_count: int = Field(ge=0)
    included_edge_count: int = Field(ge=0)
    total_edge_count: int = Field(ge=0)
    truncated: bool
    truncation_reason: str | None = Field(default=None, max_length=1000)
    unresolved_edge_count: int = Field(ge=0)


class GraphDocument(PageDocument):
    schema_version: Literal[1]
    id: str = Field(min_length=1, max_length=300)
    graph_kind: Literal["system_context", "control_flow", "data_lineage", "database_er"]
    title: str = Field(min_length=1, max_length=500)
    subject_kind: Literal["project", "flow", "data_object"]
    subject_id: int = Field(ge=1)
    roots: list[str]
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    coverage: GraphCoverage
    limitations: list[str]


class GraphIndexItem(PageDocument):
    id: str = Field(min_length=1, max_length=300)
    graph_kind: Literal["system_context", "control_flow", "data_lineage", "database_er"]
    title: str = Field(min_length=1, max_length=500)
    subject_kind: Literal["project", "flow", "data_object"]
    subject_id: int = Field(ge=1)
    node_count: int = Field(ge=0)
    edge_count: int = Field(ge=0)
    complete: bool


class GraphIndex(PageDocument):
    schema_version: Literal[1]
    items: list[GraphIndexItem]
    next_cursor: str | None
    limitation: str | None = None


class OverviewDocument(PageDocument):
    summary: str
    analysis_status: Literal["complete", "partial"]
    understanding_map: UnderstandingMap
    capabilities: list[dict[str, Any]]
    core_data_objects: list[dict[str, Any]]
    main_flows: list[dict[str, Any]]
    limitations: list[str]
    tool_runs: list[dict[str, Any]]
    statistics: dict[str, int]
    repositories: list[dict[str, Any]]


class IndexDocument(PageDocument):
    items: list[dict[str, Any]]
    next_cursor: str | None
    limitation: str | None = None


class SourceIndexDocument(PageDocument):
    items: list[dict[str, Any]]
    next_cursor: str | None


class ChangesDocument(PageDocument):
    base_publication_sequence: int | None
    items: list[dict[str, Any]]
    summary: str


class DataObjectDocument(PageDocument):
    id: int = Field(ge=1)
    kind: str
    qualified_name: str
    summary: str | None
    definition_status: str
    understanding_status: str
    purpose: str | None
    columns: list[dict[str, Any]]
    constraints: list[dict[str, Any]]
    indexes: list[dict[str, Any]]
    usages: list[dict[str, Any]]
    related_flows: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    title: str | None = None
    completion_meaning: str | None = None
    explanation: dict[str, Any] | None = None


class FlowDocument(PageDocument):
    id: int = Field(ge=1)
    title: str
    summary: str
    entry_kind: str
    understanding_status: str
    purpose: str | None
    completion_meaning: str | None
    nodes: list[dict[str, Any]]
    links: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    explanation: dict[str, Any] | None = None


class EvidenceOut(ApiModel):
    id: int
    kind: str
    locator: dict[str, Any]
    language: str | None
    content: str
    truncated: bool
