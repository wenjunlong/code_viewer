import { expect, test } from '@playwright/test'
import { dataObject, expectNoHorizontalOverflow, flow, job, json, project, publication, unexpected } from './fixtures'

test('a publication conflict prompts one full refresh before rendering the new version', async ({ page }) => {
  let projectReads = 0
  let returnMismatchedEnvelope = false
  await page.route('**/api/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/v1/session') return json(route, { id: 'acceptance-reader', display_name: '验收读者', role: 'reader' })
    if (path === '/api/v1/projects/1') {
      projectReads += 1
      const sequence = projectReads === 1 ? 3 : 4
      return json(route, {
        ...project,
        current_publication: { id: sequence === 3 ? 7 : 8, sequence, input_id: 6, published_at: '2026-01-02T00:00:00Z' },
      })
    }
    if (path === '/api/v1/projects/1/data-objects/10') {
      const sequence = route.request().headers()['x-publication-sequence']
      if (returnMismatchedEnvelope) {
        expect(sequence).toBe('4')
        return json(route, { ...publication, publication_sequence: 3, data: dataObject })
      }
      if (sequence !== '4') {
        return json(route, {
          type: 'about:blank',
          title: 'Publication changed',
          status: 409,
          code: 'publication_changed',
          detail: '页面展开期间发布版本已更新',
          request_id: 'request-1',
        }, 409)
      }
      return json(route, { ...publication, publication_id: 8, publication_sequence: 4, input_id: 6, data: dataObject })
    }
    if (path === '/api/v1/projects/1/changes') {
      expect(route.request().headers()['x-publication-sequence']).toBe('4')
      return json(route, {
        ...publication,
        publication_id: 8,
        publication_sequence: 4,
        input_id: 6,
        data: {
          base_publication_sequence: 3,
          items: [
            { target_kind: 'constraint', target_id: 91, change_kind: 'invalidated', description: '唯一约束 refund_request_no_uk 已移除' },
            { target_kind: 'data_object', target_id: 10, change_kind: 'regenerated', description: 'business.refund 说明已重建' },
          ],
        },
      })
    }
    if (path.startsWith('/api/v1/projects/1/graphs/')) return json(route, { code: 'not_found', detail: '该历史版本未生成关系图' }, 404)
    return unexpected(route)
  })

  await page.goto('/projects/1/data/10')
  const versionAlert = page.getByRole('status').filter({ hasText: '分析结果已有新版本' })
  await expect(versionAlert).toBeVisible()
  await expectNoHorizontalOverflow(page)
  const refresh = versionAlert.getByRole('button', { name: '刷新' })
  await refresh.focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('heading', { name: 'business.refund' })).toBeVisible()
  await expect(versionAlert).toBeHidden()
  await page.getByRole('link', { name: '变化记录' }).click()
  await expect(page.getByText('相对版本 3')).toBeVisible()
  await expect(page.getByText('唯一约束 refund_request_no_uk 已移除')).toBeVisible()
  await expect(page.getByText('已失效')).toBeVisible()
  await expectNoHorizontalOverflow(page)

  returnMismatchedEnvelope = true
  await page.goto('/projects/1/data/10')
  await expect(page.getByRole('status').filter({ hasText: '分析结果已有新版本' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'business.refund' })).toHaveCount(0)
})

test('a slower project refresh cannot replace the publication already bound by the page', async ({ page }) => {
  let projectReads = 0
  const repository = {
    id: 11,
    name: '退款服务',
    local_path: 'refund',
    include_globs: ['**/*'],
    exclude_globs: ['**/target/**', '**/.git/**'],
    config_revision: 1,
    enabled: true,
    database_connection_id: null as number | null,
  }
  const database = {
    id: 21,
    name: '退款库',
    engine: 'postgresql',
    host: 'db.internal',
    port: 5432,
    database_name: 'refund',
    environment: 'development',
    credential_ref: 'REFUND_DATABASE',
    allowed_schemas: ['business'],
    config_revision: 1,
    enabled: true,
  }

  await page.route('**/api/v1/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    if (path === '/api/v1/session') {
      return json(route, { id: 'acceptance-admin', display_name: '验收管理员', role: 'admin' })
    }
    if (path === '/api/v1/workers') {
      return json(route, [{
        worker_id: 'worker-a', version: '0.1.0', current_job_id: null,
        last_heartbeat: '2026-01-02T00:00:00Z', stale: false,
      }])
    }
    if (path === '/api/v1/projects/1' && request.method() === 'GET') {
      projectReads += 1
      if (projectReads > 1) await new Promise((resolve) => setTimeout(resolve, 50))
      const sequence = projectReads === 1 ? 3 : 4
      return json(route, {
        ...project,
        current_publication_id: sequence === 3 ? 7 : 8,
        current_publication: {
          id: sequence === 3 ? 7 : 8,
          sequence,
          input_id: sequence === 3 ? 5 : 6,
          published_at: '2026-01-02T00:00:00Z',
        },
        repositories: [repository],
        database_connections: [database],
      })
    }
    if (path === '/api/v1/projects/1/repositories/11' && request.method() === 'PATCH') {
      expect(request.headers()['if-match']).toBe('"1"')
      expect(request.postDataJSON()).toEqual({ database_connection_id: 21 })
      repository.database_connection_id = 21
      repository.config_revision = 2
      return json(route, repository)
    }
    if (path === '/api/v1/projects/1/data-objects') {
      expect(request.headers()['x-publication-sequence']).toBe('3')
      return json(route, { ...publication, data: { items: [dataObject], next_cursor: null } })
    }
    if (path === '/api/v1/projects/1/data-objects/10') {
      expect(request.headers()['x-publication-sequence']).toBe('3')
      return json(route, { ...publication, data: dataObject })
    }
    if (path === '/api/v1/projects/1/evidence/31') {
      expect(request.headers()['x-publication-sequence']).toBe('3')
      return json(route, {
        id: 31,
        kind: 'database_definition',
        locator: { schema: 'business', object: 'refund' },
        language: 'sql',
        content: 'CREATE TABLE business.refund (...)',
        truncated: false,
      })
    }
    if (path.startsWith('/api/v1/projects/1/graphs/')) return json(route, { code: 'not_found', detail: '该历史版本未生成关系图' }, 404)
    return unexpected(route)
  })

  await page.goto('/projects/1/settings')
  await expect(page.getByRole('heading', { name: '项目设置' })).toBeVisible()
  await expect(page.getByText('worker-a')).toBeVisible()
  await expect(page.getByText('健康')).toBeVisible()
  await page.getByLabel('数据库连接').selectOption('21')
  const versionAlert = page.getByRole('status').filter({ hasText: '分析结果已有新版本' })
  await expect(versionAlert).toBeVisible()

  await page.getByRole('link', { name: '数据设计' }).click()
  await page.getByRole('button', { name: /business\.refund/ }).click()
  await page.getByRole('button', { name: 'business.refund', exact: true }).click()
  const drawer = page.getByRole('dialog', { name: '证据详情' })
  await expect(drawer.getByText('CREATE TABLE business.refund (...)')).toBeVisible()
  await expect(versionAlert).toBeVisible()
  await expectNoHorizontalOverflow(page)
})

test('no database, partial capture, generating, failed and unsupported states are explicit', async ({ page }) => {
  const partialObject = { ...dataObject, definition_status: 'partial', understanding_status: 'generating' }
  const failedFlow = { ...flow, understanding_status: 'failed' }
  let generationRequests = 0

  await page.route('**/api/v1/**', async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (path === '/api/v1/session') return json(route, { id: 'acceptance-admin', display_name: '验收管理员', role: 'admin' })
    if (path === '/api/v1/workers') return json(route, [])
    if (path === '/api/v1/projects/1') return json(route, { ...project, database_connections: [] })
    if (path === '/api/v1/projects/1/overview') {
      return json(route, {
        ...publication,
        data: {
          summary: '部分输入已完成分析。',
          analysis_status: 'partial',
          capabilities: [
            { key: 'git_snapshot', title: 'Git 快照', summary: 'available' },
            { key: 'postgresql_metadata', title: 'PostgreSQL 元数据', summary: 'not_configured' },
            { key: 'jdt_symbol_binding', title: 'JDT 符号绑定', summary: 'unsupported' },
            { key: 'joern_call_graph', title: 'Joern 调用图', summary: 'unsupported' },
            { key: 'incremental_analysis', title: '选择性增量分析', summary: 'unsupported' },
          ],
          core_data_objects: [partialObject],
          main_flows: [failedFlow],
          limitations: ['Schema private 对采集账号不可见。'],
        },
      })
    }
    if (path === '/api/v1/projects/1/data-objects') {
      return json(route, { ...publication, data: { items: [partialObject], next_cursor: null, limitation: 'Schema private 对采集账号不可见。' } })
    }
    if (path === '/api/v1/projects/1/data-objects/10') {
      expect(request.headers()['x-publication-sequence']).toBe('3')
      return json(route, { ...publication, data: partialObject })
    }
    if (path === '/api/v1/projects/1/flows') {
      return json(route, { ...publication, data: { items: [failedFlow], next_cursor: null, limitation: null } })
    }
    if (path === '/api/v1/projects/1/generation-jobs' && request.method() === 'POST') {
      generationRequests += 1
      expect(request.headers()['x-publication-sequence']).toBe('3')
      expect(request.postDataJSON()).toMatchObject({ target_kind: 'data_object', target_id: 10 })
      return json(route, job('queued', { job_kind: 'generate_detail' }), 202)
    }
    if (path === '/api/v1/jobs/41') return json(route, job('running', { job_kind: 'generate_detail' }))
    if (path.startsWith('/api/v1/projects/1/graphs/')) return json(route, { code: 'not_found', detail: '该历史版本未生成关系图' }, 404)
    return unexpected(route)
  })

  await page.goto('/projects/1/settings')
  await expect(page.getByText('未配置数据库时仍可分析代码')).toBeVisible()
  await page.getByRole('link', { name: '总览' }).click()
  await page.getByText('哪些结论可信，哪些仍不确定？', { exact: true }).click()
  await expect(page.getByText('未配置')).toBeVisible()
  await expect(page.getByText('不支持')).toHaveCount(3)
  await expect(page.getByText('Schema private 对采集账号不可见。')).toBeVisible()
  await expect(page.getByText('生成中')).toBeVisible()
  await expect(page.getByText('失败')).toBeVisible()
  await expectNoHorizontalOverflow(page)

  await page.getByRole('link', { name: '数据设计' }).click()
  await expect(page.getByText('数据范围受限')).toBeVisible()
  await expect(page.getByText('部分')).toBeVisible()
  await expect(page.getByText('生成中')).toBeVisible()
  await expectNoHorizontalOverflow(page)
  await page.getByRole('link', { name: '执行流程' }).click()
  await expect(page.getByText('失败')).toBeVisible()
  await expectNoHorizontalOverflow(page)

  await page.getByRole('link', { name: '数据设计' }).click()
  await page.getByRole('button', { name: /business\.refund/ }).click()
  const generate = await page.getByRole('button', { name: '生成说明' }).elementHandle()
  if (!generate) throw new Error('generation control is missing')
  await generate.dispatchEvent('click')
  await generate.dispatchEvent('click')
  await expect.poll(() => generationRequests).toBe(1)
  await expect(page.getByRole('button', { name: '生成中' })).toBeDisabled()
})
