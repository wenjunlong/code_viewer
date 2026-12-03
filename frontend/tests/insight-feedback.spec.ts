import { expect, test } from '@playwright/test'
import { dataObject, expectNoHorizontalOverflow, json, project, publication, unexpected } from './fixtures'

test('reader reports and comments on a claim while admin resolves and reopens it', async ({ page }) => {
  let role: 'reader' | 'admin' = 'reader'
  let issueStatus: 'open' | 'resolved' = 'open'
  let revision = 1
  let createCalls = 0
  let duplicateLookup = false
  const events = [{
    id: 1, issue_id: 71, event_kind: 'reported', note: '状态含义不准确', actor: 'reader-1',
    created_at: '2026-12-01T08:00:00Z',
  }]
  const issue = () => ({
    id: 71,
    project_id: 1,
    target_kind: 'data_object',
    source_target_id: 10,
    current_target_id: 10,
    target_stable_key: 'table:business.refund',
    source_publication_sequence: 3,
    source_claim_hash: 'a'.repeat(64),
    source_snapshot: {
      target_id: 10,
      target_kind: 'data_object',
      target_title: 'business.refund',
      claim_index: 0,
      claim: dataObject.explanation.claims[0],
      evidence: [{ id: 30, kind: 'source', label: 'RefundMapper.findByRequestNo' }],
    },
    status: issueStatus,
    revision,
    created_by: 'reader-1',
    resolved_by: issueStatus === 'resolved' ? 'admin-1' : null,
    created_at: '2026-12-01T08:00:00Z',
    updated_at: '2026-12-01T08:00:00Z',
    resolved_at: issueStatus === 'resolved' ? '2026-12-01T09:00:00Z' : null,
    events,
    events_next_cursor: null,
  })

  await page.route('**/api/v1/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    if (path === '/api/v1/session') {
      return json(route, { id: `${role}-1`, display_name: role === 'admin' ? '管理员' : '普通读者', role })
    }
    if (path === '/api/v1/projects/1') return json(route, project)
    if (path === '/api/v1/projects/1/data-objects/10') {
      return json(route, { ...publication, data: dataObject })
    }
    if (path === '/api/v1/projects/1/insight-issues' && request.method() === 'POST') {
      createCalls += 1
      if (createCalls > 1) {
        return json(route, { code: 'insight_issue_exists', detail: 'already tracked' }, 409)
      }
      expect(request.postDataJSON()).toEqual({
        publication_sequence: 3,
        target_kind: 'data_object',
        target_id: 10,
        claim_index: 0,
        note: '状态含义不准确',
      })
      return json(route, issue(), 201)
    }
    if (path === '/api/v1/projects/1/insight-issues' && request.method() === 'GET') {
      if (url.searchParams.get('target_id')) duplicateLookup = true
      return json(route, url.searchParams.get('status') === issueStatus ? [issue()] : [])
    }
    if (path === '/api/v1/projects/1/insight-issues/71' && request.method() === 'GET') {
      return json(route, issue())
    }
    if (path === '/api/v1/projects/1/insight-issues/71/comments') {
      expect(request.postDataJSON()).toEqual({ note: '补充：生产状态还包含人工复核。' })
      revision += 1
      events.push({
        id: events.length + 1, issue_id: 71, event_kind: 'commented',
        note: '补充：生产状态还包含人工复核。', actor: `${role}-1`,
        created_at: '2026-12-01T08:30:00Z',
      })
      return json(route, issue(), 201)
    }
    if (path === '/api/v1/projects/1/insight-issues/71' && request.method() === 'PATCH') {
      expect(request.headers()['if-match']).toBe(`"${revision}"`)
      const body = request.postDataJSON() as { status: 'open' | 'resolved'; note: string }
      expect(body.note).toBe(issueStatus === 'open' ? '已修正状态说明。' : '新证据显示仍需调整。')
      issueStatus = body.status
      revision += 1
      events.push({
        id: events.length + 1, issue_id: 71,
        event_kind: issueStatus === 'resolved' ? 'resolved' : 'reopened', note: body.note,
        actor: 'admin-1', created_at: '2026-12-01T09:00:00Z',
      })
      return json(route, issue())
    }
    if (path.startsWith('/api/v1/projects/1/graphs/')) return json(route, { code: 'not_found', detail: '该历史版本未生成关系图' }, 404)
    return unexpected(route)
  })

  await page.goto('/projects/1/data/10')
  await expect(page.getByText('退款表负责保存退款申请和处理状态。')).toBeVisible()
  await expect(page.getByText('supported')).toBeVisible()
  const flagButton = page.getByRole('button', { name: /标记问题：退款表负责/ })
  await flagButton.click()
  const feedbackDialog = page.getByRole('dialog', { name: '标记说明问题' })
  const feedbackNote = page.getByLabel('补充说明（可选）')
  const closeFeedback = feedbackDialog.getByTitle('关闭')
  await expect(feedbackNote).toBeFocused()
  await closeFeedback.focus()
  await page.keyboard.press('Shift+Tab')
  await expect(page.getByRole('button', { name: '记录问题' })).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(closeFeedback).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(feedbackDialog).toHaveCount(0)
  await expect(flagButton).toBeFocused()

  await flagButton.click()
  await feedbackNote.fill('状态含义不准确')
  await page.getByRole('button', { name: '记录问题' }).click()
  await expect(page.getByText('已记录为问题 #71')).toBeVisible()
  await page.getByRole('button', { name: '完成' }).click()

  await flagButton.click()
  await page.getByRole('button', { name: '记录问题' }).click()
  await expect(page.getByText('这条说明已经被记录')).toBeVisible()
  await expect(page.getByRole('button', { name: '查看问题列表' })).toBeVisible()
  expect(duplicateLookup).toBe(true)
  await page.getByRole('button', { name: '完成' }).click()

  await page.getByRole('link', { name: '说明问题' }).click()
  await expect(page.getByRole('heading', { name: 'business.refund' })).toBeVisible()
  await page.getByLabel('补充说明').fill('补充：生产状态还包含人工复核。')
  await page.getByRole('button', { name: '提交评论' }).click()
  await expect(page.getByText('补充：生产状态还包含人工复核。')).toBeVisible()
  await expect(page.getByRole('button', { name: '标记为已解决' })).toHaveCount(0)
  await expectNoHorizontalOverflow(page)

  role = 'admin'
  await page.reload()
  await page.getByLabel('解决问题').fill('已修正状态说明。')
  await page.getByRole('button', { name: '标记为已解决' }).click()
  await page.getByRole('button', { name: '已解决', exact: true }).click()
  await expect(page.getByText('已修正状态说明。')).toBeVisible()
  await page.getByLabel('重新打开').fill('新证据显示仍需调整。')
  await page.getByRole('button', { name: '重新打开', exact: true }).click()
  await page.getByRole('button', { name: '待处理' }).click()
  await expect(page.getByText('新证据显示仍需调整。')).toBeVisible()
  await expectNoHorizontalOverflow(page)
})

test('issue pagination keeps the newest selection and prepends older events', async ({ page }) => {
  const summary = (id: number) => ({
    id,
    project_id: 1,
    target_kind: 'data_object' as const,
    source_target_id: id + 1000,
    current_target_id: id + 2000,
    target_stable_key: `table:item_${id}`,
    source_publication_sequence: 3,
    source_claim_hash: String(id).padStart(64, '0'),
    source_snapshot: {
      target_id: id + 1000,
      target_kind: 'data_object',
      target_title: `Target ${id}`,
      claim_index: 0,
      claim: dataObject.explanation.claims[0],
      evidence: [],
    },
    status: 'open' as const,
    revision: 1,
    created_by: 'reader-1',
    resolved_by: null,
    created_at: '2026-12-01T08:00:00Z',
    updated_at: '2026-12-01T08:00:00Z',
    resolved_at: null,
  })
  const detail = (id: number, older = false) => ({
    ...summary(id),
    events: [{
      id: older ? 9 : 11,
      issue_id: id,
      event_kind: older ? 'reported' : 'commented',
      note: older ? '更早的报告' : '最新的评论',
      actor: 'reader-1',
      created_at: older ? '2026-11-30T08:00:00Z' : '2026-12-01T08:00:00Z',
    }],
    events_next_cursor: older ? null : 10,
  })

  await page.route('**/api/v1/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.pathname === '/api/v1/session') {
      return json(route, { id: 'reader-1', display_name: '普通读者', role: 'reader' })
    }
    if (url.pathname === '/api/v1/projects/1') return json(route, project)
    if (url.pathname === '/api/v1/projects/1/insight-issues') {
      expect(url.searchParams.get('limit')).toBe('101')
      return json(route, url.searchParams.get('cursor')
        ? [summary(100)]
        : Array.from({ length: 101 }, (_, index) => summary(200 - index)))
    }
    const match = url.pathname.match(/^\/api\/v1\/projects\/1\/insight-issues\/(\d+)$/)
    if (match) {
      const id = Number(match[1])
      if (url.searchParams.get('event_cursor')) {
        expect(url.searchParams.get('event_cursor')).toBe('10')
        return json(route, detail(id, true))
      }
      if (id === 199) await new Promise((resolve) => setTimeout(resolve, 180))
      return json(route, detail(id))
    }
    return unexpected(route)
  })

  await page.goto('/projects/1/issues')
  await expect(page.getByRole('heading', { name: 'Target 200' })).toBeVisible()
  await page.getByRole('button', { name: /Target 199/ }).click()
  await page.getByRole('button', { name: /Target 198/ }).click()
  await expect(page.getByRole('heading', { name: 'Target 198' })).toBeVisible()
  await page.waitForTimeout(220)
  await expect(page.getByRole('heading', { name: 'Target 198' })).toBeVisible()

  await page.getByRole('button', { name: '加载更早事件' }).click()
  await expect(page.getByText('更早的报告')).toBeVisible()
  const notes = page.locator('.event-timeline li p')
  await expect(notes.nth(0)).toHaveText('更早的报告')
  await expect(notes.nth(1)).toHaveText('最新的评论')

  await page.getByRole('button', { name: '加载更多问题' }).click()
  await expect(page.getByRole('button', { name: /Target 100/ })).toBeVisible()
  await expectNoHorizontalOverflow(page)
})
