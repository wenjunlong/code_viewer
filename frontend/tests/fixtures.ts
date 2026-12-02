import { expect, type Page, type Route } from '@playwright/test'

export const publication = {
  project_id: 1,
  publication_id: 7,
  publication_sequence: 3,
  input_id: 5,
}

export const project = {
  id: 1,
  slug: 'refund-system',
  name: '退款系统',
  default_view: 'data' as const,
  retention_count: 20,
  config_revision: 1,
  created_at: '2026-01-01T00:00:00Z',
  disabled_at: null,
  current_publication: { id: 7, sequence: 3, input_id: 5, published_at: '2026-01-01T00:00:00Z' },
  analysis_status: null,
  repositories: [],
  database_connections: [],
}

export const dataObject = {
  id: 10,
  kind: 'table',
  qualified_name: 'business.refund',
  summary: '退款申请及处理状态',
  purpose: '保存退款申请与处理结果。',
  definition_status: 'complete',
  understanding_status: 'valid',
  explanation: {
    title: '退款数据说明',
    summary: '退款表保存申请、状态和处理结果。',
    completion_meaning: null,
    claims: [{
      kind: 'responsibility',
      text: '退款表负责保存退款申请和处理状态。',
      support_level: 'supported',
      evidence_ids: [30],
    }, {
      kind: 'issue',
      text: '未确认历史退款数据的归档周期。',
      support_level: 'unknown',
      evidence_ids: [],
    }],
    limitations: ['未采集归档策略。'],
  },
  columns: [
    { id: 11, name: 'request_no', ordinal: 1, native_type: 'text', nullable: false, definition_status: 'known' },
  ],
  constraints: [{ name: 'refund_request_no_uk', kind: 'unique', columns: ['request_no'], status: 'enabled' }],
  indexes: [],
  usages: [{
    access_kind: 'read',
    fields: ['request_no'],
    certainty: 'certain',
    flow_id: 20,
    evidence: { id: 30, kind: 'source', label: 'RefundMapper.findByRequestNo' },
  }],
  related_flows: [{ id: 20, title: 'POST /refunds', summary: '提交退款', entry_kind: 'http_route', understanding_status: 'valid' }],
  evidence: [{ id: 31, kind: 'database_definition', label: 'business.refund' }],
}

export const flow = {
  id: 20,
  title: 'POST /refunds',
  summary: '提交退款',
  purpose: '校验并创建退款请求。',
  entry_kind: 'http_route',
  understanding_status: 'valid',
  completion_meaning: '退款已被受理，不代表最终成功。',
  nodes: [{
    id: 1,
    kind: 'data_operation',
    title: 'RefundMapper.findByRequestNo',
    order: 0,
    certainty: 'certain',
    outputs: ['business.refund'],
    data_object_id: 10,
    evidence: [{ id: 30, kind: 'source', label: 'RefundMapper.findByRequestNo' }],
  }, {
    id: 9,
    kind: 'result',
    title: '返回受理结果',
    order: 1,
    certainty: 'certain',
    inputs: ['business.refund'],
    evidence: [],
  }],
  links: [{ from: 1, to: 9, kind: 'next', label: '记录存在', certainty: 'certain' }],
  evidence: [],
}

export function job(status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled', overrides: Record<string, unknown> = {}) {
  return {
    id: 41,
    project_id: 1,
    input_id: 5,
    job_kind: 'analyze',
    status,
    progress: {
      stage: status === 'queued' ? 'snapshot' : status === 'running' ? 'analyze' : 'complete',
      completed_units: status === 'running' ? 2 : 0,
      total_units: 5,
      message: status === 'running' ? '正在解析 MyBatis 映射' : null,
    },
    cancel_requested: false,
    error: null,
    created_at: '2026-01-01T00:00:00Z',
    ...overrides,
  }
}

export async function json(route: Route, body: unknown, status = 200) {
  await route.fulfill({
    status,
    contentType: status >= 400 ? 'application/problem+json' : 'application/json',
    body: JSON.stringify(body),
  })
}

export async function unexpected(route: Route): Promise<never> {
  const request = route.request()
  throw new Error(`Unexpected API request: ${request.method()} ${request.url()}`)
}

export async function expectNoHorizontalOverflow(page: Page) {
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
}
