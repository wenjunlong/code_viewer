import { expect, test, type APIRequestContext, type APIResponse } from '@playwright/test'

type JsonObject = Record<string, unknown>

async function json(response: APIResponse): Promise<JsonObject> {
  return await response.json() as JsonObject
}

async function waitForJob(request: APIRequestContext, baseURL: string, jobId: number): Promise<JsonObject> {
  for (let attempt = 0; attempt < 80; attempt += 1) {
    const response = await request.get(`${baseURL}/api/v1/jobs/${jobId}`)
    expect(response.status()).toBe(200)
    const job = await json(response)
    if (job.status === 'succeeded') return job
    if (job.status === 'failed' || job.status === 'cancelled') {
      throw new Error(`Analysis job ${jobId} ended as ${String(job.status)}: ${JSON.stringify(job.error)}`)
    }
    await new Promise((resolve) => setTimeout(resolve, 250))
  }
  throw new Error(`Analysis job ${jobId} did not finish within 20 seconds`)
}

function firstEvidence(value: unknown): { id: number, label: string } | undefined {
  if (Array.isArray(value)) {
    for (const item of value) {
      const found = firstEvidence(item)
      if (found) return found
    }
    return undefined
  }
  if (!value || typeof value !== 'object') return undefined
  const object = value as JsonObject
  if (typeof object.id === 'number' && typeof object.label === 'string') {
    return { id: object.id, label: object.label }
  }
  for (const child of Object.values(object)) {
    const found = firstEvidence(child)
    if (found) return found
  }
  return undefined
}

test('production frontend creates and reads a project through FastAPI with CSRF', async ({ context, page, baseURL }) => {
  const sessionToken = process.env.A_SYSTEM_REAL_API_SESSION_TOKEN
  const csrfToken = process.env.A_SYSTEM_REAL_API_CSRF_TOKEN
  const repositoryPath = process.env.A_SYSTEM_REAL_API_REPOSITORY_PATH
  if (!baseURL || !sessionToken || !csrfToken || !repositoryPath) throw new Error('Real API smoke environment is incomplete')

  await context.addCookies([
    { name: 'a_session', value: sessionToken, url: baseURL, httpOnly: true, sameSite: 'Lax' },
    { name: 'a_csrf', value: csrfToken, url: baseURL, sameSite: 'Lax' },
  ])

  const rejected = await context.request.post(`${baseURL}/api/v1/projects`, {
    data: { name: 'Rejected Project', slug: 'rejected-project', default_view: 'data' },
  })
  expect(rejected.status()).toBe(403)
  expect(await rejected.json()).toMatchObject({ code: 'csrf_failed' })

  const documentResponse = await page.goto('/projects')
  expect(documentResponse?.status()).toBe(200)
  expect(documentResponse?.headers()['content-type']).toContain('text/html')
  await expect(page.getByText('Frontend Acceptance')).toBeVisible()

  await page.getByRole('button', { name: '新建项目' }).first().click()
  await page.getByLabel('项目名称').fill('真实 API 验收项目')
  await page.getByLabel('项目标识').fill('real-api-acceptance')
  const createResponsePromise = page.waitForResponse((response) => {
    const request = response.request()
    return request.method() === 'POST' && new URL(response.url()).pathname === '/api/v1/projects'
  })
  await page.getByRole('button', { name: '创建', exact: true }).click()
  const createResponse = await createResponsePromise
  expect(createResponse.status()).toBe(201)
  expect(createResponse.headers()['content-type']).toContain('application/json')
  expect(createResponse.request().headers()['x-csrf-token']).toBe(csrfToken)
  await expect(page.getByRole('heading', { name: '项目设置' })).toBeVisible()

  const createdProject = await createResponse.json() as { id: number }
  const projectId = createdProject.id
  const writeHeaders = { 'X-CSRF-Token': csrfToken }
  const repositoryResponse = await context.request.post(`${baseURL}/api/v1/projects/${projectId}/repositories`, {
    headers: writeHeaders,
    data: {
      name: 'refund-service',
      local_path: repositoryPath,
      include_globs: ['**/*'],
      exclude_globs: ['target/**'],
    },
  })
  expect(repositoryResponse.status()).toBe(201)

  const firstAnalysisResponse = await context.request.post(`${baseURL}/api/v1/projects/${projectId}/analyses`, {
    headers: { ...writeHeaders, 'Idempotency-Key': 'frontend-real-api-first-analysis' },
    data: { reason: 'frontend real API acceptance', branch_key: 'main', generate_core_understanding: false },
  })
  expect(firstAnalysisResponse.status()).toBe(202)
  const firstJob = await json(firstAnalysisResponse)
  expect(typeof firstJob.id).toBe('number')
  await waitForJob(context.request, baseURL, firstJob.id as number)

  const overviewResponse = await context.request.get(`${baseURL}/api/v1/projects/${projectId}/overview`)
  expect(overviewResponse.status()).toBe(200)
  const overview = await json(overviewResponse)
  expect(overview.project_id).toBe(projectId)
  expect(typeof overview.publication_id).toBe('number')
  expect(typeof overview.publication_sequence).toBe('number')
  expect(typeof overview.input_id).toBe('number')
  const firstSequence = overview.publication_sequence as number

  const flowIndexResponse = await context.request.get(`${baseURL}/api/v1/projects/${projectId}/flows`, {
    headers: { 'X-Publication-Sequence': String(firstSequence) },
  })
  expect(flowIndexResponse.status()).toBe(200)
  const flowIndex = await json(flowIndexResponse)
  expect(flowIndex.publication_id).toBe(overview.publication_id)
  expect(flowIndex.input_id).toBe(overview.input_id)
  const flowItems = (flowIndex.data as { items: Array<{ id: number, title: string }> }).items
  expect(flowItems.length).toBeGreaterThan(0)
  const flow = flowItems[0]

  const graphIndexResponse = await context.request.get(`${baseURL}/api/v1/projects/${projectId}/graphs`, {
    headers: { 'X-Publication-Sequence': String(firstSequence) },
  })
  expect(graphIndexResponse.status()).toBe(200)
  const graphIndex = await json(graphIndexResponse)
  expect(graphIndex.publication_id).toBe(overview.publication_id)
  const graphItems = (graphIndex.data as {
    items: Array<{ graph_kind: string, subject_id: number, node_count: number, edge_count: number }>
  }).items
  expect(graphItems.some((item) => item.graph_kind === 'system_context' && item.subject_id === projectId)).toBe(true)
  expect(graphItems.some((item) => item.graph_kind === 'control_flow' && item.subject_id === flow.id)).toBe(true)

  const controlGraphResponse = await context.request.get(
    `${baseURL}/api/v1/projects/${projectId}/graphs/control_flow/${flow.id}`,
    { headers: { 'X-Publication-Sequence': String(firstSequence) } },
  )
  expect(controlGraphResponse.status()).toBe(200)
  const controlGraph = await json(controlGraphResponse)
  const graphData = controlGraph.data as {
    graph_kind: string
    nodes: Array<{ id: string }>
    edges: Array<{ source: string, target: string }>
    coverage: { included_node_count: number, included_edge_count: number }
  }
  expect(graphData.graph_kind).toBe('control_flow')
  expect(graphData.nodes.length).toBeGreaterThan(0)
  expect(graphData.coverage.included_node_count).toBe(graphData.nodes.length)
  expect(graphData.coverage.included_edge_count).toBe(graphData.edges.length)
  const graphNodeIds = new Set(graphData.nodes.map((node) => node.id))
  expect(graphData.edges.every((edge) => graphNodeIds.has(edge.source) && graphNodeIds.has(edge.target))).toBe(true)

  const detailResponse = await context.request.get(`${baseURL}/api/v1/projects/${projectId}/flows/${flow.id}`, {
    headers: { 'X-Publication-Sequence': String(firstSequence) },
  })
  expect(detailResponse.status()).toBe(200)
  const detail = await json(detailResponse)
  expect(detail.publication_id).toBe(overview.publication_id)
  expect(detail.publication_sequence).toBe(firstSequence)
  expect(detail.input_id).toBe(overview.input_id)
  const evidence = firstEvidence((detail as JsonObject).data)
  expect(evidence, 'fixture flow must expose source evidence').toBeTruthy()

  const evidenceResponse = await context.request.get(`${baseURL}/api/v1/projects/${projectId}/evidence/${evidence!.id}`, {
    headers: { 'X-Publication-Sequence': String(firstSequence) },
  })
  expect(evidenceResponse.status()).toBe(200)
  const evidenceBody = await json(evidenceResponse)
  expect(typeof evidenceBody.content).toBe('string')
  expect((evidenceBody.content as string).length).toBeGreaterThan(0)

  await page.goto(`/projects/${projectId}/overview`)
  await expect(page.getByRole('heading', { name: '从全局到细节' })).toBeVisible()
  await page.getByText('展开系统关系总图', { exact: true }).click()
  await expect(page.getByTestId('graph-explorer')).toBeVisible()
  await page.goto(`/projects/${projectId}/flows/${flow.id}`)
  await expect(page.getByRole('heading', { name: flow.title, level: 1 })).toBeVisible()
  await expect(page.getByTestId('graph-canvas')).toBeVisible()
  await page.getByRole('button', { name: evidence!.label }).first().click()
  const evidenceDialog = page.getByRole('dialog', { name: '证据详情' })
  await expect(evidenceDialog).toBeVisible()
  await expect(evidenceDialog.locator('pre code')).not.toBeEmpty()
  await evidenceDialog.getByTitle('关闭').click()

  const secondAnalysisResponse = await context.request.post(`${baseURL}/api/v1/projects/${projectId}/analyses`, {
    headers: { ...writeHeaders, 'Idempotency-Key': 'frontend-real-api-second-analysis' },
    data: { reason: 'publication rollover acceptance', branch_key: 'main', generate_core_understanding: false },
  })
  expect(secondAnalysisResponse.status()).toBe(202)
  const secondJob = await json(secondAnalysisResponse)
  await waitForJob(context.request, baseURL, secondJob.id as number)

  const currentOverviewResponse = await context.request.get(`${baseURL}/api/v1/projects/${projectId}/overview`)
  expect(currentOverviewResponse.status()).toBe(200)
  const currentOverview = await json(currentOverviewResponse)
  expect(currentOverview.publication_sequence).toBe(firstSequence + 1)
  expect(currentOverview.input_id).toBe(overview.input_id)

  const staleResponse = await context.request.get(`${baseURL}/api/v1/projects/${projectId}/flows/${flow.id}`, {
    headers: { 'X-Publication-Sequence': String(firstSequence) },
  })
  expect(staleResponse.status()).toBe(409)
  expect(await json(staleResponse)).toMatchObject({ code: 'publication_changed' })

  await page.getByRole('button', { name: '执行流程' }).click()
  const versionAlert = page.getByRole('status').filter({ hasText: '分析结果已有新版本' })
  await expect(versionAlert).toBeVisible()
  await versionAlert.getByRole('button', { name: '刷新' }).click()
  await expect(page.getByRole('heading', { name: '执行流程' })).toBeVisible()
  await expect(versionAlert).toBeHidden()

  await page.getByRole('link', { name: 'A System 项目列表' }).click()
  await expect(page.getByText('真实 API 验收项目')).toBeVisible()
  await expect(page.getByText('real-api-acceptance')).toBeVisible()
})

