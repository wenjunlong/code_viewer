import { expect, test, type Page } from '@playwright/test'
import { dataObject, expectNoHorizontalOverflow, flow, json, project, publication, unexpected } from './fixtures'

async function installReadingApi(page: Page) {
  await page.route('**/api/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/v1/session') return json(route, { id: 'acceptance-reader', display_name: '验收读者', role: 'reader' })
    if (path === '/api/v1/projects/1') return json(route, project)
    if (path === '/api/v1/projects/1/overview') {
      return json(route, {
        ...publication,
        data: {
          summary: '退款系统负责接收与处理退款申请。',
          analysis_status: 'complete',
          capabilities: [],
          core_data_objects: [dataObject],
          main_flows: [flow],
          limitations: [],
        },
      })
    }
    if (path === '/api/v1/projects/1/data-objects/10') {
      expect(route.request().headers()['x-publication-sequence']).toBe('3')
      return json(route, { ...publication, data: dataObject })
    }
    if (path === '/api/v1/projects/1/flows/20') {
      expect(route.request().headers()['x-publication-sequence']).toBe('3')
      return json(route, { ...publication, data: flow })
    }
    if (path === '/api/v1/projects/1/evidence/30') {
      expect(route.request().headers()['x-publication-sequence']).toBe('3')
      return json(route, {
        id: 30,
        kind: 'source',
        locator: { path: 'src/main/java/RefundMapper.java', line_start: 18, line_end: 22 },
        language: 'java',
        content: 'Refund findByRequestNo(String requestNo);',
        truncated: false,
      })
    }
    if (path.startsWith('/api/v1/projects/1/graphs/')) return json(route, { code: 'not_found', detail: '该历史版本未生成关系图' }, 404)
    return unexpected(route)
  })
}

test('overview to SQL usage, flow and source evidence remains keyboard accessible', async ({ page }) => {
  await installReadingApi(page)
  await page.goto('/projects/1/overview')
  await page.getByRole('button', { name: /business\.refund/ }).click()
  await expect(page.getByRole('heading', { name: 'business.refund' })).toBeVisible()

  const openFlow = page.getByRole('button', { name: '查看流程' }).first()
  await openFlow.focus()
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/\/projects\/1\/flows\/20\?from=data&objectId=10/)
  await expect(page.getByRole('heading', { name: 'POST /refunds' })).toBeVisible()
  await expect(page.getByText('1. RefundMapper.findByRequestNo → 2. 返回受理结果')).toBeVisible()

  const evidenceButton = page.getByRole('button', { name: 'RefundMapper.findByRequestNo' })
  await evidenceButton.click()
  const drawer = page.getByRole('dialog', { name: '证据详情' })
  const closeDrawer = drawer.getByTitle('关闭')
  await expect(closeDrawer).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(closeDrawer).toBeFocused()
  await expect(drawer.getByText('src/main/java/RefundMapper.java')).toBeVisible()
  await expect(drawer.getByText('Refund findByRequestNo(String requestNo);')).toBeVisible()
  await expectNoHorizontalOverflow(page)
  await page.keyboard.press('Escape')
  await expect(drawer).toBeHidden()
  await expect(evidenceButton).toBeFocused()

  await page.getByRole('button', { name: '返回来源数据对象' }).click()
  await expect(page.getByRole('heading', { name: 'business.refund' })).toBeVisible()
  await expectNoHorizontalOverflow(page)
})

test('a flow data operation returns to the source flow after opening its table', async ({ page }) => {
  await installReadingApi(page)
  await page.goto('/projects/1/data/10')
  await page.getByRole('button', { name: '查看流程' }).first().click()
  await page.getByRole('button', { name: '查看数据对象' }).click()
  await expect(page).toHaveURL(/\/projects\/1\/data\/10\?from=flow&flowId=20&returnObjectId=10/)
  await expect(page.getByRole('heading', { name: 'business.refund' })).toBeVisible()
  await page.getByRole('button', { name: '返回来源流程' }).click()
  await expect(page.getByRole('heading', { name: 'POST /refunds' })).toBeVisible()
  await expect(page.getByRole('button', { name: '返回来源数据对象' })).toBeVisible()
  await page.getByRole('button', { name: '返回来源数据对象' }).click()
  await expect(page.getByRole('heading', { name: 'business.refund' })).toBeVisible()
  await expectNoHorizontalOverflow(page)
})

test('paginated projects, data objects and flows remain reachable', async ({ page }) => {
  const secondProject = {
    ...project,
    id: 2,
    slug: 'ledger-system',
    name: '账务系统',
    current_publication: { id: 9, sequence: 1, input_id: 8, published_at: '2026-01-02T00:00:00Z' },
  }
  const secondObject = { ...dataObject, id: 12, qualified_name: 'business.refund_audit' }
  const secondFlow = { ...flow, id: 22, title: 'POST /refunds/reconcile' }
  await page.route('**/api/v1/**', async (route) => {
    const url = new URL(route.request().url())
    const path = url.pathname
    if (path === '/api/v1/session') return json(route, { id: 'acceptance-reader', display_name: '验收读者', role: 'reader' })
    if (path === '/api/v1/projects') {
      return json(route, url.searchParams.get('cursor') === 'projects-next'
        ? { items: [secondProject], next_cursor: null }
        : { items: [project], next_cursor: 'projects-next' })
    }
    if (path === '/api/v1/projects/1') return json(route, project)
    if (path === '/api/v1/projects/2') return json(route, secondProject)
    if (path === '/api/v1/projects/1/data-objects') {
      return json(route, {
        ...publication,
        data: url.searchParams.get('cursor') === 'data-next'
          ? { items: [secondObject], next_cursor: null }
          : { items: [dataObject], next_cursor: 'data-next' },
      })
    }
    if (path === '/api/v1/projects/1/flows') {
      return json(route, {
        ...publication,
        data: url.searchParams.get('cursor') === 'flows-next'
          ? { items: [secondFlow], next_cursor: null }
          : { items: [flow], next_cursor: 'flows-next' },
      })
    }
    if (path === '/api/v1/projects/2/data-objects') {
      expect(route.request().headers()['x-publication-sequence']).toBe('1')
      return json(route, {
        project_id: 2,
        publication_id: 9,
        publication_sequence: 1,
        input_id: 8,
        data: { items: [secondObject], next_cursor: null },
      })
    }
    if (path === '/api/v1/projects/2/overview') {
      expect(route.request().headers()['x-publication-sequence']).toBe('1')
      return json(route, { code: 'not_found', detail: 'overview document was not found' }, 404)
    }
    return unexpected(route)
  })

  await page.goto('/projects')
  await page.getByRole('button', { name: '加载更多项目' }).click()
  await expect(page.getByText('账务系统')).toBeVisible()

  await page.goto('/projects/1/data')
  await page.getByRole('button', { name: '结构树' }).click()
  await expect(page.getByText('当前已加载范围：1 个对象')).toBeVisible()
  await expect(page.getByLabel('数据库结构树').getByText('business', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '加载更多数据对象' }).click()
  await expect(page.getByText('business.refund_audit')).toBeVisible()
  await expect(page.getByText('当前已加载范围')).toHaveCount(0)

  await page.goto('/projects/1/flows')
  await page.getByRole('button', { name: '加载更多流程' }).click()
  await expect(page.getByText('POST /refunds/reconcile')).toBeVisible()
  await expectNoHorizontalOverflow(page)

  await page.getByRole('link', { name: 'A System 项目列表' }).click()
  await page.getByRole('button', { name: '加载更多项目' }).click()
  await page.getByRole('button', { name: /账务系统/ }).click()
  await expect(page).toHaveURL(/\/projects\/2\/data$/)
  await expect(page.getByText('business.refund_audit')).toBeVisible()
  await page.getByRole('link', { name: '总览' }).click()
  await expect(page.getByRole('alert')).toHaveText('overview document was not found')
})
