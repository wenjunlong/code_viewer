export type Role = 'admin' | 'reader'
export type UnderstandingStatus = 'valid' | 'stale' | 'generating' | 'failed' | 'missing'
export type Certainty = 'declared' | 'certain' | 'possible' | 'unknown'

export interface SessionUser {
  id: string
  display_name: string
  role: Role
}

export interface WorkerHeartbeat {
  worker_id: string
  version: string
  current_job_id: number | null
  last_heartbeat: string
  stale: boolean
}

export interface PublicationRef {
  id: number
  sequence: number
  input_id: number
  published_at: string
}

export interface Project {
  id: number
  slug: string
  name: string
  default_view: 'data' | 'flow'
  retention_count?: number
  config_revision: number
  created_at: string
  disabled_at: string | null
  current_publication?: PublicationRef | null
  current_publication_id?: number | null
  analysis_status?: JobSummary | null
}

export interface Repository {
  id: number
  name: string
  local_path: string
  include_globs: string[]
  exclude_globs: string[]
  config_revision: number
  enabled: boolean
  database_connection_id: number | null
}

export interface DatabaseConnection {
  id: number
  name: string
  engine: 'postgresql'
  host: string
  port: number
  database_name: string
  environment: string
  credential_ref: string
  allowed_schemas: string[]
  config_revision: number
  enabled: boolean
}

export interface ConnectionTestResult {
  reachable: boolean
  authenticated: boolean
  database_version: string | null
  scopes: Array<{
    schema: string
    visible: boolean
    complete: boolean
    object_counts: Record<string, number>
    limitation?: string | null
  }>
}

export interface ProjectDetail extends Project {
  repositories: Repository[]
  database_connections: DatabaseConnection[]
}

export interface JobSummary {
  id: number
  status: Job['status']
  stage: string
  message?: string | null
}

export interface Job {
  id: number
  project_id: number
  input_id?: number | null
  job_kind: 'analyze' | 'generate_detail' | 'investigate' | 'cleanup'
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
  progress: {
    stage: string
    completed_units: number
    total_units: number | null
    message?: string | null
  }
  cancel_requested: boolean
  error?: { code: string; message: string; retryable: boolean; failed_scope?: string[] } | null
  created_at: string
  started_at?: string | null
  finished_at?: string | null
}

export interface PublishedEnvelope<T> {
  project_id: number
  publication_id: number
  publication_sequence: number
  input_id: number
  data: T
}

export interface NamedSummary {
  key: string
  title: string
  summary: string
}

export interface DataObjectSummary {
  id: number
  kind: 'table' | 'view' | 'materialized_view' | 'function' | 'procedure' | 'trigger'
  qualified_name: string
  summary?: string | null
  definition_status: 'complete' | 'partial' | 'unavailable'
  understanding_status: UnderstandingStatus
}

export interface FlowSummary {
  id: number
  title: string
  summary?: string | null
  entry_kind: string
  understanding_status: UnderstandingStatus
}

export type GraphKind = 'system_context' | 'control_flow' | 'data_lineage' | 'database_er'

export interface GraphNode {
  id: string
  stable_key: string
  kind: string
  title: string
  summary?: string | null
  reference_kind?: 'project' | 'flow' | 'data_object' | null
  reference_id?: number | null
  certainty: Certainty
  evidence_ids: number[]
  status: 'resolved' | 'unresolved' | 'external'
  group_id: string | null
  attributes: Record<string, unknown>
}

export interface GraphEdge {
  id: string
  source: string
  target: string
  kind: string
  label?: string | null
  certainty: Certainty
  evidence_ids: number[]
  direction: 'forward' | 'reverse' | 'bidirectional'
  attributes: Record<string, unknown>
}

export interface GraphCoverage {
  complete: boolean
  included_node_count: number
  total_node_count: number
  included_edge_count: number
  total_edge_count: number
  truncated: boolean
  truncation_reason?: string | null
  unresolved_edge_count: number
}

export interface GraphDocument {
  schema_version: 1
  id: string
  graph_kind: GraphKind
  title: string
  subject_kind: 'project' | 'flow' | 'data_object'
  subject_id: number
  roots: string[]
  nodes: GraphNode[]
  edges: GraphEdge[]
  coverage: GraphCoverage
  limitations: string[]
}

export interface GraphIndexItem {
  id: string
  graph_kind: GraphKind
  title: string
  subject_kind: 'project' | 'flow' | 'data_object'
  subject_id: number
  node_count: number
  edge_count: number
  complete: boolean
}

export interface GraphIndex {
  schema_version: 1
  items: GraphIndexItem[]
  next_cursor: string | null
  limitation?: string | null
}

export interface Overview {
  summary: string
  analysis_status?: 'complete' | 'partial'
  understanding_map?: {
    schema_version: 1
    reading_direction: 'top_down'
    layers: Array<{
      key: 'system' | 'flows' | 'data' | 'evidence'
      order: number
      title: string
      summary: string
      target_kind: 'flow' | 'data_object' | null
      target_ids: number[]
    }>
  }
  capabilities: NamedSummary[]
  core_data_objects: DataObjectSummary[]
  main_flows: FlowSummary[]
  limitations: string[]
}

export interface CursorPage<T> {
  items: T[]
  next_cursor: string | null
}

export interface PublishedPage<T> extends CursorPage<T> {
  limitation?: string | null
}

export interface ColumnDefinition {
  id: number
  name: string
  ordinal: number
  native_type: string
  nullable: boolean
  default_expression?: string | null
  generated_expression?: string | null
  comment?: string | null
  meaning?: string | null
  definition_status: 'known' | 'unavailable' | 'unsupported'
}

export interface ConstraintDefinition {
  name: string
  kind: 'primary_key' | 'foreign_key' | 'unique' | 'check'
  columns: string[]
  target?: string | null
  expression?: string | null
  status: 'enabled' | 'disabled' | 'unvalidated' | 'unknown'
}

export interface IndexDefinition {
  name: string
  unique: boolean
  method?: string | null
  parts: string[]
  predicate?: string | null
}

export interface EvidenceRef {
  id: number
  kind: 'source' | 'database_definition' | 'tool_output' | 'documentation'
  label: string
}

export interface ExplanationClaim {
  kind: 'input' | 'output' | 'responsibility' | 'condition' | 'state' | 'exception' | 'issue'
  text: string
  support_level: 'supported' | 'inferred' | 'unknown'
  evidence_ids: number[]
}

export interface Explanation {
  title: string
  summary: string
  completion_meaning?: string | null
  claims: ExplanationClaim[]
  limitations: string[]
}

export interface DataUsage {
  access_kind: 'read' | 'insert' | 'update' | 'delete' | 'ddl' | 'unknown'
  fields?: string[]
  certainty: Certainty
  flow_id?: number | null
  step_id?: number | null
  evidence: EvidenceRef
}

export interface DataObjectDetail extends DataObjectSummary {
  purpose?: string | null
  columns: ColumnDefinition[]
  constraints: ConstraintDefinition[]
  indexes: IndexDefinition[]
  usages: DataUsage[]
  related_flows: FlowSummary[]
  evidence: EvidenceRef[]
  explanation?: Explanation | null
}

export interface FlowNode {
  id: number
  kind: 'entry' | 'step' | 'condition' | 'wait' | 'data_operation' | 'external_call' | 'result' | 'error'
  title: string
  summary?: string | null
  order: number
  certainty: Certainty
  inputs?: string[]
  outputs?: string[]
  evidence?: EvidenceRef[]
  sql_statement_id?: number | null
  data_object_id?: number | null
}

export interface FlowLink {
  from: number
  to: number
  kind: 'next' | 'condition' | 'loop' | 'error' | 'async' | 'data_usage' | 'hierarchy'
  label?: string | null
  certainty: Certainty
}

export interface FlowDetail extends FlowSummary {
  purpose?: string | null
  completion_meaning?: string | null
  nodes: FlowNode[]
  links: FlowLink[]
  evidence: EvidenceRef[]
  explanation?: Explanation | null
}

export interface InsightIssueSnapshot {
  target_id: number
  target_kind: 'flow' | 'data_object'
  target_title: string
  claim_index: number
  claim: ExplanationClaim
  evidence: EvidenceRef[]
}

export interface InsightIssueEvent {
  id: number
  issue_id: number
  event_kind: 'reported' | 'commented' | 'resolved' | 'reopened'
  note: string | null
  actor: string
  created_at: string
}

export interface InsightIssueSummary {
  id: number
  project_id: number
  target_kind: 'flow' | 'data_object'
  source_target_id: number
  current_target_id: number | null
  target_stable_key: string
  source_publication_sequence: number
  source_claim_hash: string
  source_snapshot: InsightIssueSnapshot
  status: 'open' | 'resolved'
  revision: number
  created_by: string
  resolved_by: string | null
  created_at: string
  updated_at: string
  resolved_at: string | null
}

export interface InsightIssue extends InsightIssueSummary {
  events: InsightIssueEvent[]
  events_next_cursor: number | null
}

export interface ChangeItem {
  target_kind: string
  target_id: number
  change_kind: 'added' | 'changed' | 'removed' | 'invalidated' | 'regenerated'
  description: string
  old_evidence_id?: number | null
  new_evidence_id?: number | null
}

export interface ChangeSummary {
  base_publication_sequence: number | null
  items: ChangeItem[]
}

export interface Evidence {
  id: number
  kind: EvidenceRef['kind']
  locator: Record<string, unknown>
  language?: string | null
  content: string
  truncated: boolean
}

export type InvestigationStatus =
  | 'queued'
  | 'running'
  | 'succeeded'
  | 'partial'
  | 'failed'
  | 'cancelled'
  | 'exhausted'

export type InvestigationSupport = 'supported' | 'possible' | 'unknown' | 'contradicted'

export interface InvestigationClaim {
  id: number
  sequence: number
  claim_kind: string
  statement: string
  support_level: InvestigationSupport
  evidence_ids: number[]
  fact_keys: string[]
  relation_keys: string[]
  counter_evidence_ids: number[]
  limitations: string[]
}

export interface Investigation {
  id: number
  project_id: number
  publication_id: number
  publication_sequence: number
  input_id: number
  job_id: number
  base_publication_id: number | null
  investigation_kind: 'question' | 'gap' | 'refinement' | 'impact' | 'remediation'
  question: string
  target_kind: 'flow' | 'data_object' | 'fact' | null
  target_key: string | null
  status: InvestigationStatus
  policy_version: number
  budget: Record<string, number>
  result_sha256: string | null
  result: {
    summary: string
    claims: unknown[]
    open_questions: string[]
    limitations: string[]
  } | null
  claims: InvestigationClaim[]
  stop_reason: { code: string; [key: string]: unknown } | null
  created_by: string
  created_at: string
  started_at: string | null
  finished_at: string | null
}

export interface InvestigationPage {
  items: Investigation[]
  next_cursor: number | null
}

export interface InvestigationStep {
  id: number
  sequence: number
  action_kind: 'tool' | 'final'
  tool_name: string | null
  status: string
  item_count: number
  truncated: boolean
  observation_sha256: string | null
  started_at: string
  finished_at: string | null
}

export interface InvestigationStepPage {
  items: InvestigationStep[]
  next_cursor: number | null
}
