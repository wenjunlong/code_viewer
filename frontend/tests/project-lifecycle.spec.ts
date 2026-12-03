import { expect, test } from '@playwright/test'
import { expectNoHorizontalOverflow, job, json, project, publication, unexpected } from './fixtures'

test('admin creates a project, configures inputs, tests the database and starts analysis', async ({ page }) => {
  const repositories: Array<Record<string, unknown>> = []
  const databases: Array<Record<string, unknown>> = []
  const createdProject = { ...project, default_view: 'flow' as const }
  let projectCreated = false
  let analysisStarted = false
  let analysisRequestChecked = false

  await page.route('**/api/v1/**', async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    const method = request.method()
    if (path === '/api/v1/session') return json(route, { id: 'acceptance-admin', display_name: '验收管理员', role: 'admin' })
    if (path === '/api/v1/workers') return json(route, [])
    if (path === '/api/v1/projects' && method === 'GET') return json(route, {
      items: projectCreated ? [{ ...createdProject, analysis_status: analysisStarted ? { id: 41, status: 'running', stage: 'analyze' } : null }] : [],
      next_cursor: null,
    })
    if (path === '/api/v1/projects' && method === 'POST') {
      expect(request.postDataJSON()).toEqual({ name: '退款系统', slug: 'refund-system', default_view: 'flow' })
      projectCreated = true
      return json(route, createdProject, 201)
    }
    if (path === '/api/v1/projects/1' && method === 'GET') {
      return json(route, { ...createdProject, repositories, database_connections: databases })
    }
    if (path === '/api/v1/projects/1/repositories' && method === 'POST') {
      expect(request.postDataJSON()).toMatchObject({ name: '退款服务', local_path: '/srv/refund' })
      const submitted = request.postDataJSON()
      repositories.push({
        id: 11,
        ...submitted,
        local_path: 'refund',
        config_revision: 1,
        enabled: true,
        database_connection_id: null,
      })
      return json(route, repositories[0], 201)
    }
    if (path === '/api/v1/projects/1/database-connections' && method === 'POST') {
      expect(request.postDataJSON()).toMatchObject({ database_name: 'refund', allowed_schemas: ['business', 'public'] })
      databases.push({
        id: 21,
        engine: 'postgresql',
        ...request.postDataJSON(),
        config_revision: 1,
        enabled: true,
      })
      return json(route, databases[0], 201)
    }
    if (path === '/api/v1/projects/1/repositories/11' && method === 'PATCH') {
      expect(request.headers()['if-match']).toBe('"1"')
      expect(request.postDataJSON()).toEqual({ database_connection_id: 21 })
      repositories[0].database_connection_id = 21
      repositories[0].config_revision = 2
      return json(route, repositories[0])
    }
    if (path === '/api/v1/projects/1/database-connections/21/test' && method === 'POST') {
      return json(route, { reachable: true, authenticated: true, database_version: '17.2', scopes: [] })
    }
    if (path === '/api/v1/projects/1/analyses' && method === 'POST') {
      expect(request.headers()['idempotency-key']).toBeTruthy()
      expect(request.postDataJSON()).toEqual({ reason: 'manual', branch_key: 'main', generate_core_understanding: true })
      analysisRequestChecked = true
      analysisStarted = true
      return json(route, job('queued'), 202)
    }
    if (path === '/api/v1/jobs/41') return json(route, job('running'))
    if (path === '/api/v1/projects/1/flows') {
      expect(request.headers()['x-publication-sequence']).toBe('3')
      return json(route, { ...publication, data: { items: [], next_cursor: null } })
    }
    return unexpected(route)
  })

  await page.goto('/projects')
  await page.getByRole('button', { name: '新建项目' }).click()
  const projectDialog = page.getByRole('dialog', { name: '新建项目' })
  await expectNoHorizontalOverflow(page)
  const projectName = page.getByLabel('项目名称')
  await expect(projectName).toBeFocused()
  const closeProjectDialog = projectDialog.getByTitle('关闭')
  await closeProjectDialog.focus()
  await page.keyboard.press('Shift+Tab')
  await expect(projectDialog.getByRole('button', { name: '创建', exact: true })).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(closeProjectDialog).toBeFocused()
  await projectName.focus()
  await projectName.fill('退款系统')
  await page.keyboard.press('Tab')
  await expect(page.getByLabel('项目标识')).toBeFocused()
  await page.getByLabel('项目标识').fill('refund-system')
  await page.keyboard.press('Tab')
  await expect(projectDialog.getByRole('radio', { name: '数据设计' })).toBeFocused()
  await page.keyboard.press('ArrowRight')
  await expect(projectDialog.getByRole('radio', { name: '执行流程' })).toBeChecked()
  await page.getByRole('button', { name: '创建', exact: true }).click()
  await expect(page.getByRole('heading', { name: '项目设置' })).toBeVisible()

  await page.getByRole('button', { name: '添加仓库' }).click()
  await expectNoHorizontalOverflow(page)
  await expect(page.getByRole('dialog', { name: '添加源码仓库' }).getByLabel('名称')).toBeFocused()
  await page.getByLabel('名称').fill('退款服务')
  await page.getByLabel('服务端本地路径').fill('/srv/refund')
  await page.getByRole('button', { name: '保存' }).click()
  await expect(page.getByText('refund', { exact: true })).toBeVisible()

  await page.getByRole('button', { name: '添加连接' }).click()
  await expectNoHorizontalOverflow(page)
  await expect(page.getByRole('dialog', { name: '添加 PostgreSQL' }).getByLabel('名称')).toBeFocused()
  await page.getByLabel('名称').fill('退款库')
  await page.getByLabel('数据库', { exact: true }).fill('refund')
  await page.getByLabel('凭据引用').fill('env:REFUND_DATABASE')
  await page.getByLabel('Schema（逗号分隔）').fill('business, public')
  await page.getByRole('button', { name: '保存' }).click()
  await page.getByLabel('数据库连接').selectOption('21')
  await expect(page.getByLabel('数据库连接')).toHaveValue('21')

  await page.getByRole('button', { name: '测试' }).click()
  await expect(page.getByRole('status').filter({ hasText: '连接成功' })).toBeVisible()
  await page.getByRole('button', { name: '开始分析' }).click()
  await expect(page.getByRole('status').filter({ hasText: /等待分析|正在分析/ })).toBeVisible()
  await expectNoHorizontalOverflow(page)
  expect(analysisRequestChecked).toBe(true)
  await page.getByRole('link', { name: 'A System 项目列表' }).click()
  await expect(page.getByText('正在分析')).toBeVisible()
  await page.getByRole('button', { name: /退款系统/ }).click()
  await expect(page).toHaveURL(/\/projects\/1\/flows$/)
  await expect(page.getByRole('heading', { name: '执行流程' })).toBeVisible()
  await expectNoHorizontalOverflow(page)
})

test('analysis progress ends with a concrete failure reason and scope', async ({ page }) => {
  let jobReads = 0
  let sessionReads = 0
  await page.route('**/api/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/v1/session') {
      sessionReads += 1
      if (sessionReads === 1) {
        return json(route, { code: 'session_unavailable', detail: '会话暂时不可用' }, 503)
      }
      return json(route, { id: 'acceptance-admin', display_name: '验收管理员', role: 'admin' })
    }
    if (path === '/api/v1/projects/1') return json(route, {
      ...project,
      analysis_status: jobReads >= 3 ? { id: 41, status: 'failed', stage: 'validate', message: '事实校验失败' } : null,
    })
    if (path === '/api/v1/projects/1/overview') {
      return json(route, { ...publication, data: { summary: '退款系统', analysis_status: 'complete', capabilities: [], core_data_objects: [], main_flows: [], limitations: [] } })
    }
    if (path === '/api/v1/projects/1/graphs/system_context/1') return json(route, { code: 'not_found', detail: '该历史版本未生成关系图' }, 404)
    if (path === '/api/v1/projects/1/analyses') return json(route, job('queued'), 202)
    if (path === '/api/v1/jobs/41') {
      jobReads += 1
      if (jobReads === 1) return json(route, { code: 'temporary_failure', detail: '临时网关错误' }, 502)
      if (jobReads < 3) return json(route, job('running'))
      return json(route, job('failed', {
        progress: { stage: 'validate', completed_units: 3, total_units: 5, message: '事实校验失败' },
        error: { code: 'validation_failed', message: '唯一约束证据校验失败', retryable: false, failed_scope: ['business.refund'] },
      }))
    }
    return unexpected(route)
  })

  await page.goto('/projects/1/overview')
  await expect(page.getByRole('alert')).toHaveText('会话暂时不可用')
  await expect(page.getByRole('button', { name: '开始分析' })).toHaveCount(0)
  await page.getByRole('button', { name: '重试' }).click()
  await expect(page.getByRole('heading', { name: '总览' })).toBeVisible()
  await page.getByRole('button', { name: '开始分析' }).click()
  await expect(page.getByRole('status').filter({ hasText: '正在分析' })).toBeVisible()
  await expect(page.getByRole('status').filter({ hasText: '唯一约束证据校验失败' })).toBeVisible({ timeout: 8_000 })
  await expect(page.getByText('失败范围：business.refund')).toBeVisible()
  await expectNoHorizontalOverflow(page)
  await page.reload()
  await expect(page.getByRole('status').filter({ hasText: '唯一约束证据校验失败' })).toBeVisible()
  await expectNoHorizontalOverflow(page)
})
