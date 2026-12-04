import { expect, test, type Page } from '@playwright/test'
import type { GraphDocument } from '../src/types'
import { dataObject, expectNoHorizontalOverflow, flow, json, project, publication, unexpected } from './fixtures'

const controlFlowGraph: GraphDocument = {
  schema_version: 1,
  id: 'control_flow:20',
  graph_kind: 'control_flow',
  title: 'POST /refunds 请求流程图',
  subject_kind: 'flow',
  subject_id: 20,
  roots: ['flow:20:node:1'],
  nodes: [{
    id: 'flow:20:node:1',
    stable_key: 'flow:20:node:1',
    kind: 'data_operation',
    title: '查询退款申请',
    summary: '按请求编号读取退款记录。',
    reference_kind: 'flow',
    reference_id: 20,
    certainty: 'certain',
    evidence_ids: [30],
    status: 'resolved',
    group_id: null,
    attributes: { data_object_id: 10 },
  }, {
    id: 'flow:20:node:9',
    stable_key: 'flow:20:node:9',
    kind: 'result',
    title: '返回受理结果',
    summary: '返回本次请求是否已被受理。',
    reference_kind: 'flow',
    reference_id: 20,
    certainty: 'certain',
    evidence_ids: [],
    status: 'resolved',
    group_id: null,
    attributes: {},
  }, {
    id: 'flow:20:node:2',
    stable_key: 'flow:20:node:2',
    kind: 'condition',
    title: '判断退款记录',
    summary: '根据查询结果选择正常或异常分支。',
    reference_kind: 'flow',
    reference_id: 20,
    certainty: 'certain',
    evidence_ids: [30],
    status: 'resolved',
    group_id: null,
    attributes: {},
  }, {
    id: 'flow:20:node:3',
    stable_key: 'flow:20:node:3',
    kind: 'error',
    title: '等待后重试',
    summary: '异常分支保留显式循环。',
    reference_kind: 'flow',
    reference_id: 20,
    certainty: 'possible',
    evidence_ids: [30],
    status: 'resolved',
    group_id: null,
    attributes: {},
  }],
  edges: [{
    id: 'flow:20:edge:1:2:next',
    source: 'flow:20:node:1',
    target: 'flow:20:node:2',
    kind: 'next',
    label: null,
    certainty: 'certain',
    evidence_ids: [30],
    direction: 'forward',
    attributes: {},
  }, {
    id: 'flow:20:edge:2:9:condition',
    source: 'flow:20:node:2',
    target: 'flow:20:node:9',
    kind: 'condition',
    label: '记录存在',
    certainty: 'certain',
    evidence_ids: [30],
    direction: 'forward',
    attributes: {},
  }, {
    id: 'flow:20:edge:2:3:error',
    source: 'flow:20:node:2',
    target: 'flow:20:node:3',
    kind: 'error',
    label: '查询失败',
    certainty: 'possible',
    evidence_ids: [30],
    direction: 'forward',
    attributes: {},
  }, {
    id: 'flow:20:edge:3:3:loop',
    source: 'flow:20:node:3',
    target: 'flow:20:node:3',
    kind: 'loop',
    label: '重试',
    certainty: 'possible',
    evidence_ids: [30],
    direction: 'forward',
    attributes: {},
  }],
  coverage: {
    complete: true,
    included_node_count: 4,
    total_node_count: 4,
    included_edge_count: 4,
    total_edge_count: 4,
    truncated: false,
    truncation_reason: null,
    unresolved_edge_count: 0,
  },
  limitations: [],
}

const systemContextGraph: GraphDocument = {
  schema_version: 1,
  id: 'system_context:1',
  graph_kind: 'system_context',
  title: '退款系统范围图',
  subject_kind: 'project',
  subject_id: 1,
  roots: ['project:1'],
  nodes: [{
    id: 'project:1', stable_key: 'project:1', kind: 'project', title: '退款系统', summary: '系统边界',
    reference_kind: 'project', reference_id: 1, certainty: 'declared', evidence_ids: [], status: 'resolved', group_id: null, attributes: {},
  }, {
    id: 'system:1:entry-layer', stable_key: 'system:1:entry-layer', kind: 'module', title: '入口与业务模块', summary: '入口层',
    reference_kind: 'project', reference_id: 1, certainty: 'declared', evidence_ids: [], status: 'resolved', group_id: 'project:1', attributes: { synthetic_group: true, group_role: 'entry_layer' },
  }, {
    id: 'system:1:module:refunds', stable_key: 'system:1:module:refunds', kind: 'module', title: 'HTTP 接口 · refunds', summary: '退款入口模块',
    reference_kind: 'project', reference_id: 1, certainty: 'declared', evidence_ids: [], status: 'resolved', group_id: 'system:1:entry-layer', attributes: { synthetic_group: true, group_role: 'flow_module' },
  }, {
    id: 'flow:20', stable_key: 'flow:20', kind: 'http_route', title: 'POST /refunds', summary: '退款流程',
    reference_kind: 'flow', reference_id: 20, certainty: 'declared', evidence_ids: [11], status: 'resolved', group_id: 'system:1:module:refunds', attributes: {},
  }, {
    id: 'system:1:data-layer', stable_key: 'system:1:data-layer', kind: 'database', title: '数据与基础设施', summary: '数据层',
    reference_kind: 'project', reference_id: 1, certainty: 'declared', evidence_ids: [], status: 'resolved', group_id: 'project:1', attributes: { synthetic_group: true, group_role: 'data_layer' },
  }, {
    id: 'system:1:schema:business', stable_key: 'system:1:schema:business', kind: 'schema', title: '数据库结构 · business', summary: '数据库结构',
    reference_kind: 'project', reference_id: 1, certainty: 'declared', evidence_ids: [], status: 'resolved', group_id: 'system:1:data-layer', attributes: { synthetic_group: true, group_role: 'data_schema' },
  }, {
    id: 'data:10', stable_key: 'data:10', kind: 'data_object', title: 'business.refund', summary: '核心数据',
    reference_kind: 'data_object', reference_id: 10, certainty: 'certain', evidence_ids: [31], status: 'resolved', group_id: 'system:1:schema:business', attributes: {},
  }],
  edges: [
    ['project:1', 'system:1:entry-layer'],
    ['system:1:entry-layer', 'system:1:module:refunds'],
    ['system:1:module:refunds', 'flow:20'],
    ['project:1', 'system:1:data-layer'],
    ['system:1:data-layer', 'system:1:schema:business'],
    ['system:1:schema:business', 'data:10'],
  ].map(([source, target], index) => ({
    id: `system:1:contains:${index}`, source, target, kind: 'contains', label: null,
    certainty: 'declared' as const, evidence_ids: [], direction: 'forward' as const, attributes: {},
  })).concat([{
    id: 'system:1:read:data:10:flow:20', source: 'data:10', target: 'flow:20', kind: 'read', label: '读取',
    certainty: 'certain' as const, evidence_ids: [31], direction: 'forward' as const, attributes: {},
  }]),
  coverage: {
    complete: true, included_node_count: 7, total_node_count: 7, included_edge_count: 7, total_edge_count: 7,
    truncated: false, truncation_reason: null, unresolved_edge_count: 0,
  },
  limitations: [],
}

async function installGraphApi(page: Page, graph: GraphDocument = controlFlowGraph) {
  await page.route('**/api/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/v1/session') {
      return json(route, { id: 'graph-reader', display_name: '图形验收读者', role: 'reader' })
    }
    if (path === '/api/v1/projects/1') return json(route, project)
    if (path === '/api/v1/projects/1/flows/20') {
      return json(route, { ...publication, data: flow })
    }
    if (path === '/api/v1/projects/1/graphs/control_flow/20') {
      expect(route.request().headers()['x-publication-sequence']).toBe('3')
      return json(route, { ...publication, data: graph })
    }
    return unexpected(route)
  })
}

function largeControlFlowGraph(): GraphDocument {
  const nodes = Array.from({ length: 200 }, (_, index) => ({
    id: `flow:20:node:${index}`,
    stable_key: `flow:20:node:${index}`,
    kind: index === 0 ? 'entry' : index === 199 ? 'result' : 'step',
    title: `流程步骤 ${index + 1}`,
    summary: null,
    reference_kind: 'flow' as const,
    reference_id: 20,
    certainty: 'certain',
    evidence_ids: [],
    status: 'resolved' as const,
    group_id: null,
    attributes: {},
  }))
  const edges = Array.from({ length: 199 }, (_, index) => ({
    id: `flow:20:edge:${index}:${index + 1}:next`,
    source: nodes[index].id,
    target: nodes[index + 1].id,
    kind: 'next',
    label: null,
    certainty: 'certain',
    evidence_ids: [],
    direction: 'forward' as const,
    attributes: {},
  }))
  return {
    ...controlFlowGraph,
    title: '200 节点容量流程图',
    roots: [nodes[0].id],
    nodes,
    edges,
    coverage: {
      complete: true,
      included_node_count: nodes.length,
      total_node_count: nodes.length,
      included_edge_count: edges.length,
      total_edge_count: edges.length,
      truncated: false,
      truncation_reason: null,
      unresolved_edge_count: 0,
    },
  }
}

function dataGraph(graphKind: 'data_lineage' | 'database_er'): GraphDocument {
  const root = {
    id: 'data:10',
    stable_key: 'data:10',
    kind: 'data_object',
    title: 'business.refund',
    summary: '退款数据',
    reference_kind: 'data_object' as const,
    reference_id: 10,
    certainty: 'declared',
    evidence_ids: [31],
    status: 'resolved' as const,
    group_id: null,
    attributes: {},
  }
  const target = graphKind === 'data_lineage' ? {
    id: 'flow:20',
    stable_key: 'flow:20',
    kind: 'flow',
    title: 'POST /refunds',
    summary: '读取退款数据',
    reference_kind: 'flow' as const,
    reference_id: 20,
    certainty: 'certain',
    evidence_ids: [30],
    status: 'resolved' as const,
    group_id: null,
    attributes: {},
  } : {
    id: 'data:11',
    stable_key: 'data:11',
    kind: 'data_object',
    title: 'business.customer',
    summary: '客户数据',
    reference_kind: 'data_object' as const,
    reference_id: 11,
    certainty: 'declared',
    evidence_ids: [31],
    status: 'resolved' as const,
    group_id: null,
    attributes: {},
  }
  return {
    schema_version: 1,
    id: `${graphKind}:10`,
    graph_kind: graphKind,
    title: graphKind === 'data_lineage' ? '退款数据流图' : '退款数据库关系图',
    subject_kind: 'data_object',
    subject_id: 10,
    roots: ['data:10'],
    nodes: [root, target],
    edges: [{
      id: `${graphKind}:10:edge:1`,
      source: 'data:10',
      target: target.id,
      kind: graphKind === 'data_lineage' ? 'read' : 'foreign_key',
      label: graphKind === 'data_lineage' ? '读取' : 'refund_customer_fk',
      certainty: 'declared',
      evidence_ids: [31],
      direction: 'forward',
      attributes: graphKind === 'data_lineage'
        ? { access_kind: 'read' }
        : { columns: ['customer_id'], referred_columns: ['id'] },
    }],
    coverage: {
      complete: true,
      included_node_count: 2,
      total_node_count: 2,
      included_edge_count: 1,
      total_edge_count: 1,
      truncated: false,
      truncation_reason: null,
      unresolved_edge_count: 0,
    },
    limitations: [],
  }
}

test('关系图的语义、几何、搜索和键盘路径保持一致', async ({ page }) => {
  await installGraphApi(page)
  await page.goto('/projects/1/flows/20')

  const explorer = page.getByTestId('graph-explorer')
  const canvas = page.getByTestId('graph-canvas')
  await expect(explorer).toBeVisible()
  await expect(canvas.getByRole('group', { name: 'POST /refunds 请求流程图关系图' })).toBeVisible()

  const paths = canvas.locator('.graph-edge .edge-visible')
  await expect(paths).toHaveCount(controlFlowGraph.edges.length)
  for (let index = 0; index < await paths.count(); index += 1) {
    await expect(paths.nth(index)).toHaveAttribute('d', /^M\s+\d/)
  }

  const geometry = await canvas.locator('.graph-node').evaluateAll((elements) => elements.map((element) => {
    const rect = element.querySelector('rect')
    const bounds = element.getBoundingClientRect()
    return {
      transform: element.getAttribute('transform'),
      width: Number(rect?.getAttribute('width')),
      height: Number(rect?.getAttribute('height')),
      bounds: { left: bounds.left, right: bounds.right, top: bounds.top, bottom: bounds.bottom },
    }
  }))
  expect(geometry).toHaveLength(controlFlowGraph.nodes.length)
  for (const node of geometry) {
    expect(node.transform).toMatch(/^translate\(\d+(?:\.\d+)?, \d+(?:\.\d+)?\)$/)
    expect(node.width).toBeGreaterThan(0)
    expect(node.height).toBeGreaterThan(0)
  }
  for (let left = 0; left < geometry.length; left += 1) {
    for (let right = left + 1; right < geometry.length; right += 1) {
      const a = geometry[left].bounds
      const b = geometry[right].bounds
      expect(a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top).toBe(true)
    }
  }

  await explorer.getByPlaceholder('搜索节点').fill('返回受理结果')
  await expect(page.getByTestId('graph-node-flow:20:node:1')).toHaveClass(/dimmed/)
  await expect(page.getByTestId('graph-node-flow:20:node:9')).not.toHaveClass(/dimmed/)

  const resultNode = page.getByTestId('graph-node-flow:20:node:9')
  await resultNode.focus()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('complementary', { name: '关系详情' })).toContainText('返回受理结果')

  const graphNodeIds = await canvas.locator('[data-graph-node-id]').evaluateAll(
    (elements) => elements.map((element) => element.getAttribute('data-graph-node-id')).sort(),
  )
  const graphEdgeIds = await canvas.locator('[data-graph-edge-id]').evaluateAll(
    (elements) => elements.map((element) => element.getAttribute('data-graph-edge-id')).sort(),
  )
  await explorer.getByRole('button', { name: '关系列表' }).click()
  const listNodeIds = await explorer.locator('[aria-label="关系列表"] [data-graph-node-id]').evaluateAll(
    (elements) => elements.map((element) => element.getAttribute('data-graph-node-id')).sort(),
  )
  const listEdgeIds = await explorer.locator('[aria-label="关系列表"] [data-graph-edge-id]').evaluateAll(
    (elements) => elements.map((element) => element.getAttribute('data-graph-edge-id')).sort(),
  )
  expect(listNodeIds).toEqual(graphNodeIds)
  expect(listEdgeIds).toEqual(graphEdgeIds)
  expect(graphNodeIds).toEqual(controlFlowGraph.nodes.map((node) => node.id).sort())
  expect(graphEdgeIds).toEqual(controlFlowGraph.edges.map((edge) => edge.id).sort())
  await expectNoHorizontalOverflow(page)
})

test('空图显示中文限制而不渲染空画布', async ({ page }) => {
  const emptyGraph = {
    ...controlFlowGraph,
    roots: [],
    nodes: [],
    edges: [],
    coverage: {
      complete: false,
      included_node_count: 0,
      total_node_count: 0,
      included_edge_count: 0,
      total_edge_count: 0,
      truncated: false,
      truncation_reason: null,
      unresolved_edge_count: 0,
    },
    limitations: ['当前分析能力没有找到可证明的请求步骤。'],
  }
  await installGraphApi(page, emptyGraph)
  await page.goto('/projects/1/flows/20')

  await expect(page.locator('.graph-empty')).toHaveText('当前版本没有可展示的关系节点')
  await expect(page.getByText('当前分析能力没有找到可证明的请求步骤。')).toBeVisible()
  await expect(page.getByTestId('graph-canvas')).toHaveCount(0)
  await expectNoHorizontalOverflow(page)
})

test('200 节点图完整渲染且通过滚动保持节点可读', async ({ page }) => {
  const graph = largeControlFlowGraph()
  await installGraphApi(page, graph)
  await page.goto('/projects/1/flows/20')

  const canvas = page.getByTestId('graph-canvas')
  await expect(canvas.locator('.graph-node')).toHaveCount(200)
  await expect(canvas.locator('.graph-edge .edge-visible')).toHaveCount(199)
  const sizes = await canvas.locator('.graph-node').evaluateAll((elements) => [
    elements[0].getBoundingClientRect(),
    elements[elements.length - 1].getBoundingClientRect(),
  ].map((bounds) => ({ width: bounds.width, height: bounds.height })))
  for (const size of sizes) {
    expect(size.width).toBeGreaterThanOrEqual(100)
    expect(size.height).toBeGreaterThanOrEqual(36)
  }
  const scrollState = await canvas.evaluate((element) => ({
    clientHeight: element.clientHeight,
    scrollHeight: element.scrollHeight,
  }))
  expect(scrollState.scrollHeight).toBeGreaterThan(scrollState.clientHeight)
  await expectNoHorizontalOverflow(page)
})

test('数据对象可在数据流和 ER 图之间切换', async ({ page }) => {
  await page.route('**/api/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/v1/session') return json(route, { id: 'graph-reader', display_name: '图形验收读者', role: 'reader' })
    if (path === '/api/v1/projects/1') return json(route, project)
    if (path === '/api/v1/projects/1/data-objects/10') return json(route, { ...publication, data: dataObject })
    if (path === '/api/v1/projects/1/graphs/data_lineage/10') return json(route, { ...publication, data: dataGraph('data_lineage') })
    if (path === '/api/v1/projects/1/graphs/database_er/10') return json(route, { ...publication, data: dataGraph('database_er') })
    return unexpected(route)
  })
  await page.goto('/projects/1/data/10')

  await expect(page.getByTestId('graph-explorer')).toContainText('退款数据流图')
  await page.getByRole('button', { name: 'ER 图' }).click()
  await expect(page.getByTestId('graph-explorer')).toContainText('退款数据库关系图')
  await expect(page.getByTestId('graph-canvas').locator('.graph-node')).toHaveCount(2)
  await expectNoHorizontalOverflow(page)
})

test('总览金字塔的流程层和数据层可下钻', async ({ page }) => {
  const overview = {
    summary: '退款系统负责接收与处理退款申请。',
    analysis_status: 'complete',
    understanding_map: {
      schema_version: 1,
      reading_direction: 'top_down',
      layers: [
        { key: 'system', order: 1, title: '系统范围', summary: '退款系统', target_kind: null, target_ids: [] },
        { key: 'flows', order: 2, title: '请求流程', summary: '沿请求理解', target_kind: 'flow', target_ids: [20] },
        { key: 'data', order: 3, title: '核心数据', summary: '沿数据理解', target_kind: 'data_object', target_ids: [10] },
        { key: 'evidence', order: 4, title: '证据边界', summary: '核对证据', target_kind: null, target_ids: [] },
      ],
    },
    capabilities: [],
    core_data_objects: [dataObject],
    main_flows: [flow],
    limitations: [],
    tool_runs: [],
    statistics: {},
    repositories: [],
  }
  await page.route('**/api/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/v1/session') return json(route, { id: 'graph-reader', display_name: '图形验收读者', role: 'reader' })
    if (path === '/api/v1/projects/1') return json(route, project)
    if (path === '/api/v1/projects/1/overview') return json(route, { ...publication, data: overview })
    if (path === '/api/v1/projects/1/graphs/system_context/1') return json(route, { ...publication, data: systemContextGraph })
    if (path === '/api/v1/projects/1/flows/20') return json(route, { ...publication, data: flow })
    if (path === '/api/v1/projects/1/graphs/control_flow/20') return json(route, { ...publication, data: controlFlowGraph })
    if (path === '/api/v1/projects/1/data-objects/10') return json(route, { ...publication, data: dataObject })
    if (path === '/api/v1/projects/1/graphs/data_lineage/10') return json(route, { ...publication, data: dataGraph('data_lineage') })
    if (path === '/api/v1/projects/1/graphs/database_er/10') return json(route, { ...publication, data: dataGraph('database_er') })
    return unexpected(route)
  })
  await page.goto('/projects/1/overview')

  await expect(page.getByTestId('graph-explorer')).toContainText('退款系统范围图')
  const hierarchyY = await page.getByTestId('graph-canvas').locator('[data-graph-node-id]').evaluateAll((elements) => Object.fromEntries(
    elements.map((element) => {
      const match = element.getAttribute('transform')?.match(/translate\([^,]+,\s*([\d.]+)\)/)
      return [element.getAttribute('data-graph-node-id'), Number(match?.[1])]
    }),
  ))
  expect(hierarchyY['project:1']).toBeLessThan(hierarchyY['system:1:entry-layer'])
  expect(hierarchyY['system:1:entry-layer']).toBeLessThan(hierarchyY['system:1:module:refunds'])
  expect(hierarchyY['system:1:module:refunds']).toBeLessThan(hierarchyY['flow:20'])
  expect(hierarchyY['system:1:data-layer']).toBeLessThan(hierarchyY['system:1:schema:business'])
  expect(hierarchyY['system:1:schema:business']).toBeLessThan(hierarchyY['data:10'])
  expect(hierarchyY['flow:20']).toBe(hierarchyY['data:10'])
  await page.getByRole('button', { name: '系统范围，进入这一层' }).click()
  await expect(page.getByTestId('graph-canvas')).toBeInViewport()

  await page.getByRole('button', { name: '请求流程，进入这一层' }).click()
  await expect(page).toHaveURL(/\/projects\/1\/flows\/20$/)
  await page.goto('/projects/1/overview')
  await page.getByRole('button', { name: '核心数据，进入这一层' }).click()
  await expect(page).toHaveURL(/\/projects\/1\/data\/10$/)
  await expectNoHorizontalOverflow(page)
})
