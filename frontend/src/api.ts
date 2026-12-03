import type {
  ChangeSummary,
  ConnectionTestResult,
  CursorPage,
  DataObjectDetail,
  DataObjectSummary,
  DatabaseConnection,
  Evidence,
  FlowDetail,
  FlowSummary,
  GraphDocument,
  GraphIndex,
  GraphKind,
  InsightIssue,
  InsightIssueSummary,
  Investigation,
  InvestigationPage,
  InvestigationStepPage,
  Job,
  Overview,
  Project,
  ProjectDetail,
  PublishedEnvelope,
  PublishedPage,
  Repository,
  SessionUser,
  WorkerHeartbeat,
} from './types'

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
  ) {
    super(message)
  }
}

function cookie(name: string): string | undefined {
  return document.cookie
    .split('; ')
    .find((part) => part.startsWith(`${name}=`))
    ?.split('=')
    .slice(1)
    .join('=')
}

async function request<T>(
  path: string,
  init: RequestInit = {},
  publicationSequence?: number,
): Promise<T> {
  const headers = new Headers(init.headers)
  headers.set('Accept', 'application/json')
  if (init.body) headers.set('Content-Type', 'application/json')
  const csrf = cookie('a_csrf')
  if (csrf && init.method && init.method !== 'GET') headers.set('X-CSRF-Token', decodeURIComponent(csrf))
  if (publicationSequence) headers.set('X-Publication-Sequence', String(publicationSequence))
  const response = await fetch(`/api/v1${path}`, { ...init, headers, credentials: 'same-origin' })
  if (!response.ok) {
    const problem = await response.json().catch(() => ({}))
    throw new ApiError(response.status, problem.code ?? 'request_failed', problem.detail ?? problem.title ?? '请求失败')
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

function key(): string {
  return crypto.randomUUID()
}

export const api = {
  session: () => request<SessionUser>('/session'),
  workers: () => request<WorkerHeartbeat[]>('/workers'),
  projects: (cursor?: string) => request<CursorPage<Project>>(
    `/projects${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''}`,
  ),
  project: (id: number) => request<ProjectDetail>(`/projects/${id}`),
  createProject: (body: { slug: string; name: string; default_view: 'data' | 'flow' }) =>
    request<Project>('/projects', { method: 'POST', body: JSON.stringify(body) }),
  createRepository: (projectId: number, body: { name: string; local_path: string; include_globs: string[]; exclude_globs: string[] }) =>
    request<Repository>(`/projects/${projectId}/repositories`, { method: 'POST', body: JSON.stringify(body) }),
  updateRepositoryBinding: (projectId: number, repository: Repository, databaseConnectionId: number | null) =>
    request<Repository>(`/projects/${projectId}/repositories/${repository.id}`, {
      method: 'PATCH',
      headers: { 'If-Match': `"${repository.config_revision}"` },
      body: JSON.stringify({ database_connection_id: databaseConnectionId }),
    }),
  createDatabase: (projectId: number, body: Record<string, unknown>) =>
    request<DatabaseConnection>(`/projects/${projectId}/database-connections`, { method: 'POST', body: JSON.stringify(body) }),
  testDatabase: (projectId: number, connectionId: number) =>
    request<ConnectionTestResult>(`/projects/${projectId}/database-connections/${connectionId}/test`, { method: 'POST' }),
  startAnalysis: (projectId: number) =>
    request<Job>(`/projects/${projectId}/analyses`, {
      method: 'POST',
      headers: { 'Idempotency-Key': key() },
      body: JSON.stringify({ reason: 'manual', branch_key: 'main', generate_core_understanding: true }),
    }),
  generateDetail: (
    projectId: number,
    targetKind: 'flow' | 'data_object',
    targetId: number,
    sequence: number,
  ) => request<Job>(`/projects/${projectId}/generation-jobs`, {
    method: 'POST',
    headers: { 'Idempotency-Key': key() },
    body: JSON.stringify({ target_kind: targetKind, target_id: targetId, force: false }),
  }, sequence),
  job: (id: number) => request<Job>(`/jobs/${id}`),
  cancelJob: (id: number) => request<Job>(`/jobs/${id}/cancel`, { method: 'POST' }),
  overview: (projectId: number, sequence?: number) => request<PublishedEnvelope<Overview>>(`/projects/${projectId}/overview`, {}, sequence),
  dataObjects: (projectId: number, sequence?: number, query?: string, cursor?: string) => {
    const parameters = new URLSearchParams()
    if (query) parameters.set('query', query)
    if (cursor) parameters.set('cursor', cursor)
    const suffix = parameters.size ? `?${parameters.toString()}` : ''
    return request<PublishedEnvelope<PublishedPage<DataObjectSummary>>>(
      `/projects/${projectId}/data-objects${suffix}`,
      {},
      sequence,
    )
  },
  dataObject: (projectId: number, objectId: number, sequence?: number) =>
    request<PublishedEnvelope<DataObjectDetail>>(`/projects/${projectId}/data-objects/${objectId}`, {}, sequence),
  flows: (projectId: number, sequence?: number, cursor?: string) =>
    request<PublishedEnvelope<PublishedPage<FlowSummary>>>(
      `/projects/${projectId}/flows${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''}`,
      {},
      sequence,
    ),
  flow: (projectId: number, flowId: number, sequence?: number) =>
    request<PublishedEnvelope<FlowDetail>>(`/projects/${projectId}/flows/${flowId}`, {}, sequence),
  graphs: (projectId: number, sequence?: number, cursor?: string) =>
    request<PublishedEnvelope<GraphIndex>>(
      `/projects/${projectId}/graphs${cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''}`,
      {},
      sequence,
    ),
  graph: (projectId: number, graphKind: GraphKind, subjectId: number, sequence?: number) =>
    request<PublishedEnvelope<GraphDocument>>(
      `/projects/${projectId}/graphs/${graphKind}/${subjectId}`,
      {},
      sequence,
    ),
  changes: (projectId: number, sequence?: number) =>
    request<PublishedEnvelope<ChangeSummary>>(`/projects/${projectId}/changes`, {}, sequence),
  evidence: (projectId: number, evidenceId: number, sequence: number) =>
    request<Evidence>(`/projects/${projectId}/evidence/${evidenceId}`, {}, sequence),
  insightIssues: (
    projectId: number,
    options: {
      status?: 'open' | 'resolved'
      targetKind?: 'flow' | 'data_object'
      targetId?: number
      cursor?: number
      limit?: number
    } = {},
  ) => {
    const parameters = new URLSearchParams()
    if (options.status) parameters.set('status', options.status)
    if (options.targetKind) parameters.set('target_kind', options.targetKind)
    if (options.targetId) parameters.set('target_id', String(options.targetId))
    if (options.cursor) parameters.set('cursor', String(options.cursor))
    parameters.set('limit', String(options.limit ?? 100))
    return request<InsightIssueSummary[]>(
      `/projects/${projectId}/insight-issues?${parameters.toString()}`,
    )
  },
  insightIssue: (projectId: number, issueId: number, eventCursor?: number, eventLimit = 100) => {
    const parameters = new URLSearchParams({ event_limit: String(eventLimit) })
    if (eventCursor) parameters.set('event_cursor', String(eventCursor))
    return request<InsightIssue>(
      `/projects/${projectId}/insight-issues/${issueId}?${parameters.toString()}`,
    )
  },
  createInsightIssue: (
    projectId: number,
    body: {
      publication_sequence: number
      target_kind: 'flow' | 'data_object'
      target_id: number
      claim_index: number
      note?: string
    },
  ) => request<InsightIssue>(`/projects/${projectId}/insight-issues`, {
    method: 'POST',
    body: JSON.stringify(body),
  }),
  commentInsightIssue: (projectId: number, issueId: number, note: string) =>
    request<InsightIssue>(`/projects/${projectId}/insight-issues/${issueId}/comments`, {
      method: 'POST',
      body: JSON.stringify({ note }),
    }),
  updateInsightIssue: (
    projectId: number,
    issueId: number,
    revision: number,
    status: 'open' | 'resolved',
    note: string,
  ) => request<InsightIssue>(`/projects/${projectId}/insight-issues/${issueId}`, {
    method: 'PATCH',
    headers: { 'If-Match': `"${revision}"` },
    body: JSON.stringify({ status, note }),
  }),
  investigations: (projectId: number, cursor?: number) => request<InvestigationPage>(
    `/projects/${projectId}/investigations${cursor ? `?cursor=${cursor}` : ''}`,
  ),
  investigation: (projectId: number, investigationId: number) => request<Investigation>(
    `/projects/${projectId}/investigations/${investigationId}`,
  ),
  investigationSteps: (projectId: number, investigationId: number, cursor?: number) =>
    request<InvestigationStepPage>(
      `/projects/${projectId}/investigations/${investigationId}/steps${cursor ? `?cursor=${cursor}` : ''}`,
    ),
  createInvestigation: (
    projectId: number,
    body: {
      publication_sequence: number
      kind: 'question' | 'gap' | 'refinement' | 'impact' | 'remediation'
      question: string
      target?: { kind: 'flow' | 'data_object' | 'fact'; id?: number; key?: string }
      base_publication_sequence?: number
    },
  ) => request<Investigation>(`/projects/${projectId}/investigations`, {
    method: 'POST',
    headers: { 'Idempotency-Key': key() },
    body: JSON.stringify(body),
  }),
  cancelInvestigation: (projectId: number, investigationId: number) => request<Job>(
    `/projects/${projectId}/investigations/${investigationId}/cancel`,
    { method: 'POST' },
  ),
  applyRefinement: (
    projectId: number,
    investigationId: number,
    publicationSequence: number,
  ) => request<Job>(
    `/projects/${projectId}/investigations/${investigationId}/apply-refinement`,
    {
      method: 'POST',
      headers: {
        'Idempotency-Key': key(),
        'If-Match': `"${publicationSequence}"`,
      },
    },
  ),
}
