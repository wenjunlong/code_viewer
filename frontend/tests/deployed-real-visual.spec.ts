import { expect, test, type APIResponse, type Page, type TestInfo } from '@playwright/test'

type GraphIndexItem = {
  graph_kind: 'system_context' | 'control_flow' | 'data_lineage' | 'database_er'
  subject_id: number
  node_count: number
  edge_count: number
}

async function body(response: APIResponse) {
  expect(response.status()).toBe(200)
  return await response.json() as {
    publication_sequence: number
    data: { items: GraphIndexItem[] }
  }
}

async function capture(testInfo: TestInfo, page: Page, name: string) {
  await page.screenshot({ path: testInfo.outputPath(`${name}.png`), fullPage: true })
}

test('真实 publication 的金字塔、流程图和 ER 图可读', async ({ page, request, baseURL }, testInfo) => {
  if (!baseURL) throw new Error('A_SYSTEM_DEPLOYED_BASE_URL is required')
  const graphIndex = await body(await request.get(`${baseURL}/api/v1/projects/1/graphs?limit=200`))
  const flow = graphIndex.data.items.find((item) => item.graph_kind === 'control_flow' && item.node_count > 1)
    ?? graphIndex.data.items.find((item) => item.graph_kind === 'control_flow')
  const data = graphIndex.data.items.find((item) => item.graph_kind === 'database_er' && item.edge_count > 0)
    ?? graphIndex.data.items.find((item) => item.graph_kind === 'database_er')
  expect(flow, '真实 publication 必须包含流程图').toBeTruthy()
  expect(data, '真实 publication 必须包含 ER 图').toBeTruthy()

  await page.goto('/projects/1/overview')
  await expect(page.getByRole('heading', { name: '从全局到细节' })).toBeVisible()
  await page.getByText('展开系统关系总图', { exact: true }).click()
  const systemCanvas = page.getByTestId('graph-canvas')
  await expect(systemCanvas).toBeVisible()
  const systemRoot = page.locator('[data-graph-node-id^="project:"]')
  await expect(systemRoot).toBeVisible()
  await expect.poll(async () => {
    const canvasBox = await systemCanvas.boundingBox()
    const rootBox = await systemRoot.boundingBox()
    if (!canvasBox || !rootBox) return false
    const rootCenterX = rootBox.x + rootBox.width / 2
    return rootCenterX >= canvasBox.x && rootCenterX <= canvasBox.x + canvasBox.width
      && rootBox.y >= canvasBox.y && rootBox.y < canvasBox.y + canvasBox.height
  }, { message: '系统根节点必须在关系图首屏内' }).toBe(true)
  await capture(testInfo, page, 'overview')

  await page.goto(`/projects/1/flows/${flow!.subject_id}`)
  await expect(page.getByTestId('graph-canvas')).toBeVisible()
  await expect(page.locator('[data-graph-node-id]').first()).toBeVisible()
  await capture(testInfo, page, 'control-flow')

  await page.goto(`/projects/1/data/${data!.subject_id}`)
  await page.getByRole('button', { name: 'ER 图' }).click()
  await expect(page.getByTestId('graph-canvas')).toBeVisible()
  await expect(page.locator('[data-graph-node-id]').first()).toBeVisible()
  await capture(testInfo, page, 'database-er')

  const pageOverflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1)
  expect(pageOverflow, '页面不能被关系图横向撑破').toBe(false)
})
