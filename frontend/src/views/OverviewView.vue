<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowRight, Database, Workflow, AlertTriangle, Compass, ShieldCheck } from 'lucide-vue-next'
import { api, ApiError } from '../api'
import { useAppState } from '../state'
import type { EvidenceRef, GraphDocument, GraphNode, Overview } from '../types'
import EmptyState from '../components/EmptyState.vue'
import StatusBadge from '../components/StatusBadge.vue'
import EvidenceDrawer from '../components/EvidenceDrawer.vue'
import GraphExplorer from '../components/graph/GraphExplorer.vue'

const route = useRoute(); const router = useRouter(); const app = useAppState()
const projectId = computed(() => Number(route.params.projectId))
const overview = ref<Overview | null>(null); const error = ref(''); const loading = ref(true)
const systemGraph = ref<GraphDocument | null>(null); const systemGraphError = ref(''); const selectedEvidence = ref<EvidenceRef | null>(null)
let loadGeneration = 0
const mapLayers = computed(() => overview.value?.understanding_map?.layers ?? [])
const targetIds = (key: 'flows' | 'data') => mapLayers.value.find((item) => item.key === key)?.target_ids ?? []
const featuredFlows = computed(() => {
  const items = overview.value?.main_flows ?? []; const ids = targetIds('flows')
  return ids.length ? ids.flatMap((id) => items.filter((item) => item.id === id)) : items.slice(0, 3)
})
const featuredData = computed(() => {
  const items = overview.value?.core_data_objects ?? []; const ids = targetIds('data')
  return ids.length ? ids.flatMap((id) => items.filter((item) => item.id === id)) : items.slice(0, 3)
})
const fallbackLayers = computed(() => overview.value ? [
  { key: 'system', order: 1, title: '先明确系统范围', summary: app.state.project?.name || '当前系统' },
  { key: 'flows', order: 2, title: '再沿关键流程理解行为', summary: `从 ${overview.value.main_flows.length} 条主要流程建立主线` },
  { key: 'data', order: 3, title: '然后用数据结构解释流程', summary: `结合 ${overview.value.core_data_objects.length} 个核心数据对象核对理解` },
  { key: 'evidence', order: 4, title: '最后核对证据与边界', summary: `${overview.value.capabilities.length} 项分析能力 · ${overview.value.limitations.length} 项已知边界` },
] as const : [])
const displayedLayers = computed(() => mapLayers.value.length === 4 ? mapLayers.value : fallbackLayers.value)
const boundaryDetails = ref<HTMLDetailsElement | null>(null)
const systemGraphSection = ref<HTMLDetailsElement | null>(null)

function openLayer(layer: { key: string; target_ids?: readonly number[] }) {
  const firstTarget = layer.target_ids?.[0]
  if (layer.key === 'flows') void router.push(firstTarget ? `/projects/${projectId.value}/flows/${firstTarget}` : `/projects/${projectId.value}/flows`)
  else if (layer.key === 'data') void router.push(firstTarget ? `/projects/${projectId.value}/data/${firstTarget}` : `/projects/${projectId.value}/data`)
  else if (layer.key === 'system' && systemGraph.value && systemGraphSection.value) {
    systemGraphSection.value.open = true
    systemGraphSection.value.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
  else if (layer.key === 'evidence' && boundaryDetails.value) {
    boundaryDetails.value.open = true
    boundaryDetails.value.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }
  else document.querySelector('.overview-intro')?.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

function openGraphReference(node: GraphNode) {
  if (!node.reference_id) return
  if (node.reference_kind === 'flow') void router.push(`/projects/${projectId.value}/flows/${node.reference_id}`)
  else if (node.reference_kind === 'data_object') void router.push(`/projects/${projectId.value}/data/${node.reference_id}`)
}

function openGraphEvidence(evidenceId: number) {
  selectedEvidence.value = { id: evidenceId, kind: 'tool_output', label: `证据 #${evidenceId}` }
}

async function load() {
  const generation = ++loadGeneration; const requestedProject = projectId.value
  overview.value = null; systemGraph.value = null; systemGraphError.value = ''; selectedEvidence.value = null; error.value = ''; loading.value = true
  try {
    const graphRequest = api.graph(requestedProject, 'system_context', requestedProject, app.state.publicationSequence)
      .catch((reason: unknown): Error => reason instanceof Error ? reason : new Error('系统关系图读取失败'))
    const [result, graphResult] = await Promise.all([
      api.overview(requestedProject, app.state.publicationSequence),
      graphRequest,
    ])
    if (generation !== loadGeneration || requestedProject !== projectId.value) return
    if (!app.acceptPublication(result.publication_sequence)) return
    overview.value = result.data
    if (!(graphResult instanceof Error) && app.acceptPublication(graphResult.publication_sequence)) systemGraph.value = graphResult.data
    else if (!(graphResult instanceof ApiError && graphResult.status === 404)) systemGraphError.value = '系统关系图暂时无法读取，文字总览仍可正常查看。'
  } catch (reason) {
    if (generation !== loadGeneration || requestedProject !== projectId.value) return
    app.handleReadError(reason)
    if (!(reason instanceof ApiError && reason.status === 404 && reason.code === 'not_published')) error.value = reason instanceof Error ? reason.message : '总览读取失败'
  } finally { if (generation === loadGeneration) loading.value = false }
}
watch(projectId, load, { immediate: true })
</script>

<template>
  <main class="content-page overview-page">
    <div class="content-heading"><div><p class="eyebrow">系统导览</p><h1>从全局到细节</h1></div><StatusBadge v-if="overview?.analysis_status" :status="overview.analysis_status" /></div>
    <div class="loading-line" v-if="loading" />
    <p class="error-text" v-else-if="error" role="alert">{{ error }}</p>
    <EmptyState v-else-if="!overview" title="尚无分析结果" detail="完成首次分析后，总览会显示核心数据和主要流程。" />
    <template v-else>
      <section class="overview-intro">
        <div class="intro-marker"><Compass :size="20" /></div>
        <div><p class="guide-question">这个系统是什么？</p><p>{{ overview.summary }}</p></div>
      </section>

      <section class="understanding-map" aria-labelledby="understanding-map-title">
        <div class="section-heading"><div><h2 id="understanding-map-title">四步读懂这个系统</h2><span>先看全貌，再看运行，最后追溯证据</span></div></div>
        <ol class="pyramid-map">
          <li v-for="layer in displayedLayers" :key="layer.key" :class="`pyramid-level pyramid-${layer.key}`">
            <button class="pyramid-level-heading" :aria-label="`${layer.title}，进入这一层`" @click="openLayer(layer)">
              <span class="level-index">{{ layer.order }}</span>
              <span class="level-content"><strong>{{ layer.title }}</strong><span>{{ layer.summary }}</span></span>
              <span class="level-action">{{ layer.key === 'evidence' ? '核对依据' : '开始探索' }}<ArrowRight :size="16" /></span>
            </button>

            <div v-if="layer.key === 'system'" class="layer-preview system-preview" aria-label="系统组成示意">
              <button @click="router.push(`/projects/${projectId}/flows`)"><Workflow :size="18" /><span><small>用户与外部请求</small><strong>{{ overview.main_flows.length }} 个代表流程</strong></span></button>
              <ArrowRight :size="17" />
              <button @click="openLayer(layer)"><Compass :size="18" /><span><small>当前系统</small><strong>{{ app.state.project?.name || '系统全貌' }}</strong></span></button>
              <ArrowRight :size="17" />
              <button @click="router.push(`/projects/${projectId}/data`)"><Database :size="18" /><span><small>数据存储</small><strong>{{ overview.core_data_objects.length }} 个代表数据</strong></span></button>
            </div>
            <div v-else-if="layer.key === 'flows'" class="layer-preview object-preview" aria-label="代表流程">
              <button v-for="item in featuredFlows" :key="item.id" @click="router.push(`/projects/${projectId}/flows/${item.id}`)"><Workflow :size="16" /><span><strong>{{ item.title }}</strong><small>查看请求如何一步步执行</small></span><ArrowRight :size="14" /></button>
            </div>
            <div v-else-if="layer.key === 'data'" class="layer-preview object-preview" aria-label="核心数据对象">
              <button v-for="item in featuredData" :key="item.id" @click="router.push(`/projects/${projectId}/data/${item.id}`)"><Database :size="16" /><span><strong>{{ item.qualified_name }}</strong><small>查看上下游关系与字段结构</small></span><ArrowRight :size="14" /></button>
            </div>
            <div v-else class="layer-preview evidence-preview" aria-label="分析覆盖摘要">
              <span><ShieldCheck :size="16" /><strong>{{ overview.capabilities.length }}</strong> 项分析能力</span>
              <span><AlertTriangle :size="16" /><strong>{{ overview.limitations.length }}</strong> 项已知边界</span>
              <small>所有结论都可继续查看源码证据，不确定之处会明确标出。</small>
            </div>
          </li>
        </ol>
      </section>

      <details ref="systemGraphSection" class="system-context-section" v-if="systemGraph || systemGraphError">
        <summary><Compass :size="18" /><span><strong>展开系统关系总图</strong><small>按需查看完整节点、筛选关系并追溯证据</small></span><ArrowRight :size="16" /></summary>
        <div class="system-graph-content">
          <p class="graph-inline-notice" v-if="systemGraphError" role="status">{{ systemGraphError }}</p>
          <GraphExplorer v-if="systemGraph" :document="systemGraph" @open-reference="openGraphReference" @open-evidence="openGraphEvidence" />
        </div>
      </details>

      <details ref="boundaryDetails" class="boundary-details" v-if="overview.capabilities.length || overview.limitations.length">
        <summary><ShieldCheck :size="18" /><span><strong>哪些结论可信，哪些仍不确定？</strong><small>查看分析能力与边界</small></span><ArrowRight :size="16" /></summary>
        <div class="boundary-content">
          <div class="capability-list"><div v-for="capability in overview.capabilities" :key="capability.key"><strong>{{ capability.title }}</strong><StatusBadge :status="capability.summary" /></div></div>
          <section class="limitation-band" v-if="overview.limitations.length"><AlertTriangle :size="18" /><div><strong>当前边界</strong><ul><li v-for="item in overview.limitations" :key="item">{{ item }}</li></ul></div></section>
        </div>
      </details>
      <EvidenceDrawer :project-id="projectId" :evidence="selectedEvidence" @close="selectedEvidence = null" />
    </template>
  </main>
</template>
