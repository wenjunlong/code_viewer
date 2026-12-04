<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { ChevronDown, ChevronLeft, ChevronRight, ChevronUp, ExternalLink, FileCode2, Focus, List, Search, ZoomIn, ZoomOut } from 'lucide-vue-next'
import type { GraphDocument, GraphEdge, GraphNode } from '../../types'
import { edgePath, layoutGraph } from './graphLayout'

const props = defineProps<{ document: GraphDocument }>()
const emit = defineEmits<{
  openReference: [node: GraphNode]
  openEvidence: [evidenceId: number]
}>()

const viewMode = ref<'graph' | 'list'>('graph')
const zoom = ref(1)
const query = ref('')
const selectedNodeId = ref<string | null>(null)
const selectedEdgeId = ref<string | null>(null)
const kindFilter = ref('')
const certaintyFilter = ref('')
const stage = ref<HTMLElement | null>(null)
let fittedDocumentId = ''
const layout = computed(() => layoutGraph(props.document))
const nodeById = computed(() => new Map(props.document.nodes.map((node) => [node.id, node])))
const selectedNode = computed(() => selectedNodeId.value ? nodeById.value.get(selectedNodeId.value) ?? null : null)
const selectedEdge = computed(() => selectedEdgeId.value ? props.document.edges.find((edge) => edge.id === selectedEdgeId.value) ?? null : null)
const markerId = computed(() => `arrow-${props.document.id.replace(/[^a-zA-Z0-9_-]/g, '-')}`)
const nodeKinds = computed(() => [...new Set(props.document.nodes.map((node) => node.kind))].sort())
const svgStyle = computed(() => ({
  width: `${Math.max(680, layout.value.width * zoom.value)}px`,
  height: `${Math.max(410, layout.value.height * zoom.value)}px`,
}))
const normalizedQuery = computed(() => query.value.trim().toLocaleLowerCase())
const adjacentIds = computed(() => {
  if (!selectedNodeId.value) return new Set<string>()
  return new Set(props.document.edges.flatMap((edge) => edge.source === selectedNodeId.value
    ? [edge.target]
    : edge.target === selectedNodeId.value ? [edge.source] : []))
})

watch(() => props.document.id, () => {
  selectedNodeId.value = null
  selectedEdgeId.value = null
  zoom.value = 1
  query.value = ''
  kindFilter.value = ''
  certaintyFilter.value = ''
  fittedDocumentId = ''
}, { immediate: true })

watch(stage, (element, _previous, onCleanup) => {
  if (!element) return
  const observer = new ResizeObserver(() => {
    if (element.clientWidth <= 0 || fittedDocumentId === props.document.id) return
    fittedDocumentId = props.document.id
    void fitGraph(false)
  })
  observer.observe(element)
  onCleanup(() => observer.disconnect())
}, { flush: 'post' })

function displayTitle(value: string, max = 25) {
  return value.length > max ? `${value.slice(0, max - 1)}…` : value
}

const nodeKindLabels: Record<string, string> = {
  project: '系统', entry: '入口', step: '处理步骤', condition: '条件判断', wait: '等待',
  data_operation: '数据操作', external_call: '外部调用', result: '处理结果', error: '异常',
  service: '服务', transform: '数据转换', event: '事件', sql: 'SQL 操作', data_object: '数据对象',
  input: '数据输入', output: '数据输出', schema: '数据库结构', table: '数据表', view: '视图',
  field_group: '字段组', external: '外部系统', repository: '代码仓库', module: '模块', database: '数据库',
}
const edgeKindLabels: Record<string, string> = {
  next: '下一步', condition: '条件分支', loop: '循环', error: '异常路径', async: '异步执行', data_usage: '使用数据',
  read: '读取', insert: '新增', update: '更新', delete: '删除', emit: '发布', consume: '消费', transform: '转换',
  foreign_key: '外键关联', view_dependency: '视图依赖', contains: '包含', depends_on: '依赖', calls: '调用', writes: '写入', reads: '读取',
}
const certaintyLabels: Record<string, string> = { declared: '已声明', certain: '确定', possible: '可能', unknown: '未知' }
const statusLabels: Record<string, string> = { resolved: '已解析', unresolved: '未解析', external: '外部边界' }
const directionLabels: Record<string, string> = { forward: '正向', reverse: '反向', bidirectional: '双向' }
function semanticLabel(value: string, labels: Record<string, string>) { return labels[value] ?? `原始类型：${value}` }
function nodeKindLabel(value: string) { return semanticLabel(value, nodeKindLabels) }
function edgeKindLabel(value: string) { return semanticLabel(value, edgeKindLabels) }
function certaintyLabel(value: string) { return semanticLabel(value, certaintyLabels) }
function statusLabel(value: string) { return semanticLabel(value, statusLabels) }
function directionLabel(value: string) { return semanticLabel(value, directionLabels) }

function nodeClass(node: GraphNode) {
  return {
    selected: selectedNodeId.value === node.id,
    'synthetic-group': Boolean(node.attributes?.synthetic_group),
    dimmed: Boolean(kindFilter.value && node.kind !== kindFilter.value)
      || Boolean(certaintyFilter.value && node.certainty !== certaintyFilter.value)
      || Boolean(normalizedQuery.value && !`${node.title} ${node.kind}`.toLocaleLowerCase().includes(normalizedQuery.value))
      || Boolean(!normalizedQuery.value && selectedNodeId.value && selectedNodeId.value !== node.id && !adjacentIds.value.has(node.id)),
    unresolved: node.status === 'unresolved',
    external: node.status === 'external',
  }
}

function edgeDimmed(edge: GraphEdge) {
  const source = nodeById.value.get(edge.source)
  const target = nodeById.value.get(edge.target)
  return Boolean(certaintyFilter.value && edge.certainty !== certaintyFilter.value)
    || Boolean(kindFilter.value && source?.kind !== kindFilter.value && target?.kind !== kindFilter.value)
}

function selectNode(node: GraphNode) {
  selectedNodeId.value = node.id
  selectedEdgeId.value = null
}

function selectEdge(edge: GraphEdge) {
  selectedEdgeId.value = edge.id
  selectedNodeId.value = null
}

function nodeKeydown(event: KeyboardEvent, node: GraphNode) {
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault()
    selectNode(node)
  }
}

async function focusSearchResult() {
  const match = props.document.nodes.find((node) => `${node.title} ${node.kind}`.toLocaleLowerCase().includes(normalizedQuery.value))
  if (!match) return
  selectNode(match)
  await nextTick()
  document.getElementById(nodeDomId(match.id))?.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'center' })
}

function nodeDomId(id: string) {
  return `graph-node-dom-${encodeURIComponent(id)}`
}

async function fitGraph(smooth = true) {
  const viewport = stage.value
  if (!viewport || viewport.clientWidth <= 0) return
  const widthRatio = Math.max(0, viewport.clientWidth - 24) / layout.value.width
  const heightRatio = Math.max(0, viewport.clientHeight - 24) / layout.value.height
  const fittedZoom = Math.max(.5, Math.min(1, widthRatio, heightRatio || 1))
  zoom.value = fittedZoom
  await nextTick()
  viewport.scrollTo({
    top: 0,
    left: Math.max(0, (layout.value.width * fittedZoom - viewport.clientWidth) / 2),
    behavior: smooth ? 'smooth' : 'auto',
  })
}

function pan(left: number, top: number) {
  stage.value?.scrollBy({ left, top, behavior: 'smooth' })
}

function hasReference(node: GraphNode) {
  return Boolean((node.reference_kind && node.reference_id) || Number(node.attributes?.data_object_id))
}
</script>

<template>
  <section class="graph-explorer" data-testid="graph-explorer" :aria-label="document.title">
    <header class="graph-explorer-heading">
      <div>
        <h2>{{ document.title }}</h2>
        <p>{{ document.nodes.length }} 个节点 · {{ document.edges.length }} 条关系</p>
      </div>
      <div class="graph-mode-switch" aria-label="图形显示方式">
        <button :class="{ active: viewMode === 'graph' }" :aria-pressed="viewMode === 'graph'" @click="viewMode = 'graph'"><Focus :size="15" />关系图</button>
        <button :class="{ active: viewMode === 'list' }" :aria-pressed="viewMode === 'list'" @click="viewMode = 'list'"><List :size="15" />关系列表</button>
      </div>
    </header>

    <div class="graph-toolbar" aria-label="图形工具栏">
      <form @submit.prevent="focusSearchResult"><Search :size="15" /><label class="sr-only" for="graph-node-search">搜索节点</label><input id="graph-node-search" v-model="query" placeholder="搜索节点" /><button class="sr-only" type="submit">定位</button></form>
      <label class="sr-only" for="graph-kind-filter">节点类型</label><select id="graph-kind-filter" v-model="kindFilter"><option value="">全部节点</option><option v-for="kind in nodeKinds" :key="kind" :value="kind">{{ nodeKindLabel(kind) }}</option></select>
      <label class="sr-only" for="graph-certainty-filter">可信度</label><select id="graph-certainty-filter" v-model="certaintyFilter"><option value="">全部可信度</option><option value="declared">已声明</option><option value="certain">确定</option><option value="possible">可能</option><option value="unknown">未知</option></select>
      <template v-if="viewMode === 'graph'">
        <button class="icon-button" title="向左平移" aria-label="向左平移" @click="pan(-180, 0)"><ChevronLeft :size="17" /></button>
        <button class="icon-button" title="向右平移" aria-label="向右平移" @click="pan(180, 0)"><ChevronRight :size="17" /></button>
        <button class="icon-button" title="向上平移" aria-label="向上平移" @click="pan(0, -150)"><ChevronUp :size="17" /></button>
        <button class="icon-button" title="向下平移" aria-label="向下平移" @click="pan(0, 150)"><ChevronDown :size="17" /></button>
        <button class="icon-button" title="放大" aria-label="放大关系图" :disabled="zoom >= 1.8" @click="zoom = Math.min(1.8, zoom + .2)"><ZoomIn :size="17" /></button>
        <button class="icon-button" title="缩小" aria-label="缩小关系图" :disabled="zoom <= .25" @click="zoom = Math.max(.25, zoom - .2)"><ZoomOut :size="17" /></button>
        <button class="icon-button" title="适合窗口" aria-label="适合窗口" @click="fitGraph()"><Focus :size="17" /></button>
      </template>
    </div>

    <div class="graph-empty" v-if="document.nodes.length === 0" role="status">当前版本没有可展示的关系节点</div>
    <div v-else-if="viewMode === 'graph'" ref="stage" class="graph-stage" data-testid="graph-canvas" tabindex="0" aria-label="可滚动关系图画布">
      <svg :viewBox="`0 0 ${layout.width} ${layout.height}`" :style="svgStyle" role="group" :aria-label="`${document.title}关系图`" preserveAspectRatio="xMidYMin meet">
        <defs>
          <marker :id="markerId" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M 0 0 L 10 5 L 0 10 z" />
          </marker>
        </defs>
        <g class="graph-edges">
          <g v-for="edge in layout.edges" :key="edge.id" :data-graph-edge-id="edge.id" :data-testid="`graph-edge-${edge.id}`" :class="['graph-edge', `edge-${edge.kind}`, `certainty-${edge.certainty}`, { selected: selectedEdgeId === edge.id, dimmed: edgeDimmed(edge) }]">
            <path class="edge-visible" :d="edgePath(edge)" :marker-end="`url(#${markerId})`" />
            <path class="edge-hit" :d="edgePath(edge)" tabindex="0" role="button" :aria-label="`${nodeById.get(edge.source)?.title || edge.source} 到 ${nodeById.get(edge.target)?.title || edge.target}：${edge.label || edgeKindLabel(edge.kind)}，${certaintyLabel(edge.certainty)}`" @click="selectEdge(edge)" @keydown.enter.prevent="selectEdge(edge)" @keydown.space.prevent="selectEdge(edge)" />
            <text v-if="edge.label" :x="(edge.sourceNode.x + edge.targetNode.x + edge.sourceNode.width) / 2" :y="(edge.sourceNode.y + edge.targetNode.y + edge.sourceNode.height) / 2 - 5"><tspan>{{ displayTitle(edge.label, 18) }}</tspan></text>
          </g>
        </g>
        <g class="graph-nodes">
          <g v-for="node in layout.nodes" :id="nodeDomId(node.id)" :key="node.id" :data-graph-node-id="node.id" :data-testid="`graph-node-${node.id}`" :class="['graph-node', `node-${node.kind}`, `certainty-${node.certainty}`, nodeClass(node)]" :transform="`translate(${node.x}, ${node.y})`" tabindex="0" role="button" :aria-label="`${node.title}，${nodeKindLabel(node.kind)}，${certaintyLabel(node.certainty)}`" @click="selectNode(node)" @keydown="nodeKeydown($event, node)">
            <rect :width="node.width" :height="node.height" rx="6" />
            <circle cx="18" cy="19" r="5" />
            <text class="node-kind" x="31" y="23">{{ displayTitle(nodeKindLabel(node.kind), 16) }}</text>
            <text class="node-title" x="14" y="49"><tspan>{{ displayTitle(node.title) }}</tspan></text>
            <text class="node-status" x="14" y="68">{{ node.status === 'resolved' ? certaintyLabel(node.certainty) : statusLabel(node.status) }}</text>
          </g>
        </g>
      </svg>
    </div>

    <div v-else class="graph-fallback" aria-label="关系列表">
      <section><h3>节点</h3><ol><li v-for="node in document.nodes" :key="node.id" :data-graph-node-id="node.id"><button @click="selectNode(node)"><strong>{{ node.title }}</strong><span>{{ nodeKindLabel(node.kind) }} · {{ certaintyLabel(node.certainty) }}</span></button></li></ol></section>
      <section><h3>关系</h3><ol><li v-for="edge in document.edges" :key="edge.id" :data-graph-edge-id="edge.id"><button @click="selectEdge(edge)"><strong>{{ nodeById.get(edge.source)?.title || edge.source }} → {{ nodeById.get(edge.target)?.title || edge.target }}</strong><span>{{ edge.label || edgeKindLabel(edge.kind) }} · {{ certaintyLabel(edge.certainty) }}</span></button></li></ol></section>
    </div>

    <aside class="graph-inspector" aria-label="关系详情" v-if="selectedNode || selectedEdge">
      <template v-if="selectedNode">
        <div><span>{{ nodeKindLabel(selectedNode.kind) }}</span><strong>{{ selectedNode.title }}</strong><p v-if="selectedNode.summary">{{ selectedNode.summary }}</p></div>
        <dl><dt>可信度</dt><dd>{{ certaintyLabel(selectedNode.certainty) }}</dd><dt>状态</dt><dd>{{ statusLabel(selectedNode.status) }}</dd><template v-if="selectedNode.evidence_ids.length"><dt>证据</dt><dd class="graph-evidence-actions"><button v-for="id in selectedNode.evidence_ids" :key="id" @click="emit('openEvidence', id)"><FileCode2 :size="12" />#{{ id }}</button></dd></template></dl>
        <button v-if="hasReference(selectedNode)" class="button subtle small" @click="emit('openReference', selectedNode)"><ExternalLink :size="14" />打开详情</button>
      </template>
      <template v-else-if="selectedEdge">
        <div><span>{{ edgeKindLabel(selectedEdge.kind) }}</span><strong>{{ nodeById.get(selectedEdge.source)?.title }} → {{ nodeById.get(selectedEdge.target)?.title }}</strong><p>{{ selectedEdge.label || '未提供关系说明' }}</p></div>
        <dl><dt>可信度</dt><dd>{{ certaintyLabel(selectedEdge.certainty) }}</dd><dt>方向</dt><dd>{{ directionLabel(selectedEdge.direction) }}</dd><template v-if="selectedEdge.evidence_ids.length"><dt>证据</dt><dd class="graph-evidence-actions"><button v-for="id in selectedEdge.evidence_ids" :key="id" @click="emit('openEvidence', id)"><FileCode2 :size="12" />#{{ id }}</button></dd></template></dl>
      </template>
    </aside>

    <div class="graph-legend" aria-label="图例">
      <span><i class="legend-solid" />确定关系</span><span><i class="legend-dashed" />可能或未解析</span><span><i class="legend-error" />异常路径</span>
    </div>
    <div class="graph-coverage" v-if="document.coverage.truncated || !document.coverage.complete" role="note">
      当前图展示 {{ document.coverage.included_node_count }}/{{ document.coverage.total_node_count }} 个节点、{{ document.coverage.included_edge_count }}/{{ document.coverage.total_edge_count }} 条关系。{{ document.coverage.truncation_reason || '存在尚未解析的关系。' }}
    </div>
    <ul class="graph-limitations" v-if="document.limitations.length"><li v-for="item in document.limitations" :key="item">{{ item }}</li></ul>
  </section>
</template>
