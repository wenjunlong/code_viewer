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
const systemGraphSection = ref<HTMLElement | null>(null)

function openLayer(layer: { key: string; target_ids?: readonly number[] }) {
  const firstTarget = layer.target_ids?.[0]
  if (layer.key === 'flows') void router.push(firstTarget ? `/projects/${projectId.value}/flows/${firstTarget}` : `/projects/${projectId.value}/flows`)
  else if (layer.key === 'data') void router.push(firstTarget ? `/projects/${projectId.value}/data/${firstTarget}` : `/projects/${projectId.value}/data`)
  else if (layer.key === 'system' && systemGraph.value && systemGraphSection.value) {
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
        <div class="section-heading"><div><h2 id="understanding-map-title">系统理解地图</h2><span>由上到下逐层展开</span></div></div>
        <ol class="pyramid-map">
          <li v-for="layer in displayedLayers" :key="layer.key" :class="`pyramid-level pyramid-${layer.key}`">
            <button :aria-label="`${layer.title}，进入这一层`" @click="openLayer(layer)">
              <span class="level-index">{{ layer.order }}</span>
              <span class="level-content"><strong>{{ layer.title }}</strong><span>{{ layer.summary }}</span></span>
              <ArrowRight :size="17" />
            </button>
          </li>
        </ol>
      </section>

      <section ref="systemGraphSection" class="system-context-section" v-if="systemGraph || systemGraphError" aria-label="系统范围关系">
        <p class="graph-inline-notice" v-if="systemGraphError" role="status">{{ systemGraphError }}</p>
        <GraphExplorer v-if="systemGraph" :document="systemGraph" @open-reference="openGraphReference" @open-evidence="openGraphEvidence" />
      </section>

      <section class="guided-paths">
        <div class="guided-path">
          <div class="section-heading"><div><Workflow :size="18" /><div><p class="guide-question">一次请求怎样走？</p><h2>沿流程理解</h2></div></div><button class="text-action" @click="router.push(`/projects/${projectId}/flows`)">全部流程<ArrowRight :size="15" /></button></div>
          <div class="summary-list"><button v-for="item in featuredFlows" :key="item.id" class="summary-row compact-summary-row" @click="router.push(`/projects/${projectId}/flows/${item.id}`)"><div><strong>{{ item.title }}</strong><small>{{ item.entry_kind }}</small></div><StatusBadge :status="item.understanding_status" /><ArrowRight :size="16" /></button></div>
        </div>
        <div class="guided-path">
          <div class="section-heading"><div><Database :size="18" /><div><p class="guide-question">系统依赖哪些数据？</p><h2>沿数据理解</h2></div></div><button class="text-action" @click="router.push(`/projects/${projectId}/data`)">全部数据<ArrowRight :size="15" /></button></div>
          <div class="summary-list"><button v-for="item in featuredData" :key="item.id" class="summary-row compact-summary-row" @click="router.push(`/projects/${projectId}/data/${item.id}`)"><div><strong>{{ item.qualified_name }}</strong><small>{{ item.kind }}</small></div><StatusBadge :status="item.understanding_status" /><ArrowRight :size="16" /></button></div>
        </div>
      </section>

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
