import { expect, test } from '@playwright/test'
import { expectNoHorizontalOverflow, json, project, unexpected } from './fixtures'

test('a bounded investigation stays on its publication and exposes evidence-backed steps', async ({ page }) => {
  let detailReads = 0
  const createdAt = '2026-12-02T08:00:00Z'
  const investigation = (status: 'queued' | 'running' | 'succeeded') => ({
    id: 81,
    project_id: 1,
    publication_id: 7,
    publication_sequence: 3,
    input_id: 5,
    job_id: 91,
    base_publication_id: null,
    investigation_kind: 'question',
    question: '修改 refund.status 会影响哪些流程？',
    target_kind: null,
    target_key: null,
    status,
    policy_version: 1,
    budget: { max_steps: 8 },
    result_sha256: status === 'succeeded' ? 'abc123' : null,
    result: status === 'succeeded' ? {
      summary: '退款状态字段参与退款提交流程。',
      claims: [],
      open_questions: [],
      limitations: ['动态消费者不在静态证据范围内。'],
    } : null,
    claims: status === 'succeeded' ? [{
      id: 101,
      sequence: 1,
      claim_kind: 'impact',
      statement: '退款提交流程读取并更新 refund.status。',
      support_level: 'supported',
      evidence_ids: [30],
      fact_keys: [],
      relation_keys: [],
      counter_evidence_ids: [],
      limitations: [],
    }] : [],
    stop_reason: status === 'succeeded' ? { code: 'completed' } : null,
    created_by: 'acceptance-reader',
    created_at: createdAt,
    started_at: status === 'queued' ? null : createdAt,
    finished_at: status === 'succeeded' ? '2026-12-02T08:00:02Z' : null,
  })

  await page.route('**/api/v1/**', async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (path === '/api/v1/session') {
      return json(route, { id: 'acceptance-reader', display_name: '验收读者', role: 'reader' })
    }
    if (path === '/api/v1/projects/1') return json(route, project)
    if (path === '/api/v1/projects/1/investigations' && request.method() === 'GET') {
      return json(route, { items: [], next_cursor: null })
    }
    if (path === '/api/v1/projects/1/investigations' && request.method() === 'POST') {
      expect(request.headers()['idempotency-key']).toBeTruthy()
      expect(request.postDataJSON()).toEqual({
        publication_sequence: 3,
        kind: 'question',
        question: '修改 refund.status 会影响哪些流程？',
      })
      return json(route, investigation('queued'), 202)
    }
    if (path === '/api/v1/projects/1/investigations/81') {
      detailReads += 1
      return json(route, investigation(detailReads > 1 ? 'succeeded' : 'running'))
    }
    if (path === '/api/v1/projects/1/investigations/81/steps') {
      return json(route, {
        items: detailReads > 1 ? [{
          id: 111,
          sequence: 1,
          action_kind: 'tool',
          tool_name: 'find_usage',
          status: 'complete',
          item_count: 2,
          truncated: false,
          observation_sha256: 'step-one',
          started_at: createdAt,
          finished_at: createdAt,
        }, {
          id: 112,
          sequence: 2,
          action_kind: 'final',
          tool_name: null,
          status: 'complete',
          item_count: 1,
          truncated: false,
          observation_sha256: null,
          started_at: createdAt,
          finished_at: createdAt,
        }] : [],
        next_cursor: null,
      })
    }
    if (path === '/api/v1/projects/1/evidence/30') {
      expect(request.headers()['x-publication-sequence']).toBe('3')
      return json(route, {
        id: 30,
        kind: 'source',
        locator: { path: 'RefundMapper.java', start_line: 8 },
        language: 'java',
        content: 'update refund set status = #{status}',
        truncated: false,
      })
    }
    return unexpected(route)
  })

  await page.goto('/projects/1/investigations')
  await expect(page.getByRole('heading', { name: '项目调查' })).toBeVisible()
  await page.getByLabel('问题').fill('修改 refund.status 会影响哪些流程？')
  await page.getByRole('button', { name: '发起调查' }).click()
  await expect(page.getByText('退款状态字段参与退款提交流程。')).toBeVisible()
  await expect(page.getByText('发布版本 3').first()).toBeVisible()
  await expect(page.getByText('退款提交流程读取并更新 refund.status。')).toBeVisible()
  await expect(page.getByText('find_usage')).toBeVisible()
  await expect(page.getByText('生成结论')).toBeVisible()
  await page.getByRole('button', { name: '证据 #30' }).click()
  await expect(page.getByRole('dialog', { name: '证据详情' })).toContainText(
    'update refund set status = #{status}',
  )
  await expectNoHorizontalOverflow(page)
})

test('an admin applies a successful refinement once through the publication job', async ({ page }) => {
  let projectReads = 0
  let applyRequests = 0
  const refinement = {
    id: 82,
    project_id: 1,
    publication_id: 7,
    publication_sequence: 3,
    input_id: 5,
    job_id: 92,
    base_publication_id: null,
    investigation_kind: 'refinement',
    question: '补全退款流程的异常与完成含义',
    target_kind: 'flow',
    target_key: '20',
    status: 'succeeded',
    policy_version: 1,
    budget: { max_steps: 8 },
    result_sha256: 'refinement-result',
    result: {
      summary: '退款流程说明已补全。', claims: [], open_questions: [], limitations: [],
    },
    claims: [],
    stop_reason: { code: 'completed' },
    created_by: 'acceptance-admin',
    created_at: '2026-12-02T08:00:00Z',
    started_at: '2026-12-02T08:00:00Z',
    finished_at: '2026-12-02T08:00:02Z',
  }

  await page.route('**/api/v1/**', async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (path === '/api/v1/session') {
      return json(route, { id: 'acceptance-admin', display_name: '验收管理员', role: 'admin' })
    }
    if (path === '/api/v1/projects/1') {
      projectReads += 1
      return json(route, {
        ...project,
        current_publication: projectReads > 1
          ? { id: 8, sequence: 4, input_id: 5, published_at: '2026-12-02T08:01:00Z' }
          : project.current_publication,
      })
    }
    if (path === '/api/v1/projects/1/investigations' && request.method() === 'GET') {
      return json(route, { items: [refinement], next_cursor: null })
    }
    if (path === '/api/v1/projects/1/investigations/82' && request.method() === 'GET') {
      return json(route, refinement)
    }
    if (path === '/api/v1/projects/1/investigations/82/steps') {
      return json(route, { items: [], next_cursor: null })
    }
    if (path === '/api/v1/projects/1/investigations/82/apply-refinement') {
      applyRequests += 1
      expect(request.method()).toBe('POST')
      expect(request.headers()['if-match']).toBe('"3"')
      expect(request.headers()['idempotency-key']).toBeTruthy()
      return json(route, {
        id: 93,
        project_id: 1,
        input_id: 5,
        job_kind: 'generate_detail',
        status: 'running',
        progress: { stage: 'publish', completed_units: 0, total_units: 1 },
        cancel_requested: false,
        error: null,
        created_at: '2026-12-02T08:01:00Z',
        started_at: '2026-12-02T08:01:00Z',
        finished_at: null,
      }, 202)
    }
    if (path === '/api/v1/jobs/93') {
      return json(route, {
        id: 93,
        project_id: 1,
        input_id: 5,
        job_kind: 'generate_detail',
        status: 'succeeded',
        progress: { stage: 'completed', completed_units: 1, total_units: 1 },
        cancel_requested: false,
        error: null,
        created_at: '2026-12-02T08:01:00Z',
        started_at: '2026-12-02T08:01:00Z',
        finished_at: '2026-12-02T08:01:01Z',
      })
    }
    return unexpected(route)
  })

  await page.goto('/projects/1/investigations?target_kind=flow&target_id=20')
  const apply = page.getByRole('button', { name: '应用精修' })
  await expect(apply).toBeVisible()
  await apply.click()
  await expect(page.getByRole('button', { name: '应用中' })).toBeDisabled()
  await expect(page.getByRole('button', { name: '已应用' })).toBeDisabled()
  expect(applyRequests).toBe(1)
  await expectNoHorizontalOverflow(page)
})
