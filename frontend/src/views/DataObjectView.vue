<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { ChevronLeft, FileCode2, ArrowRight, KeyRound, Link2, Gauge, SearchCode, Sparkles, Network, TableProperties } from 'lucide-vue-next'
import { api, ApiError } from '../api'
import { useAppState } from '../state'
import type { DataObjectDetail, EvidenceRef, GraphDocument, GraphNode } from '../types'
import StatusBadge from '../components/StatusBadge.vue'
import EvidenceDrawer from '../components/EvidenceDrawer.vue'
import InsightClaims from '../components/InsightClaims.vue'
import GraphExplorer from '../components/graph/GraphExplorer.vue'

const route = useRoute(); const router = useRouter(); const app = useAppState()
const projectId = computed(() => Number(route.params.projectId)); const objectId = computed(() => Number(route.params.objectId))
const originFlowId = computed(() => route.query.from === 'flow' ? Number(route.query.flowId) : null)
const returnObjectId = computed(() => route.query.returnObjectId ? Number(route.query.returnObjectId) : null)
const item = ref<DataObjectDetail | null>(null); const selectedEvidence = ref<EvidenceRef | null>(null); const loading = ref(true); const error = ref('')
const lineageGraph = ref<GraphDocument | null>(null); const erGraph = ref<GraphDocument | null>(null)
const activeGraphKind = ref<'data_lineage' | 'database_er'>('data_lineage'); const graphError = ref('')
const activeGraph = computed(() => activeGraphKind.value === 'data_lineage' ? lineageGraph.value : erGraph.value)
const claimEvidence = computed(() => {
  const refs = [...(item.value?.evidence ?? []), ...(item.value?.usages ?? []).map((usage) => usage.evidence)]
  return [...new Map(refs.map((entry) => [entry.id, entry])).values()]
})
let loadGeneration = 0
function openFlow(flowId: number) {
  void router.push({ path: `/projects/${projectId.value}/flows/${flowId}`, query: { from: 'data', objectId: objectId.value } })
}
function openGraphReference(node: GraphNode) {
  const attributeDataObjectId = Number(node.attributes?.data_object_id)
  if (Number.isInteger(attributeDataObjectId) && attributeDataObjectId > 0 && attributeDataObjectId !== objectId.value) {
    void router.push(`/projects/${projectId.value}/data/${attributeDataObjectId}`)
  }
  else if (!node.reference_id) return
  else if (node.reference_kind === 'flow') openFlow(node.reference_id)
  else if (node.reference_kind === 'data_object' && node.reference_id !== objectId.value) {
    void router.push(`/projects/${projectId.value}/data/${node.reference_id}`)
  }
  else if (node.reference_kind === 'project') void router.push(`/projects/${projectId.value}/overview`)
}
function openGraphEvidence(evidenceId: number) {
  selectedEvidence.value = { id: evidenceId, kind: 'tool_output', label: `证据 #${evidenceId}` }
}
function usageFieldsLabel(fields?: string[]) {
  if (!fields?.length) return '表级操作'
  const visible = fields.slice(0, 8).join('、')
  return fields.length > 8 ? `${visible}，另有 ${fields.length - 8} 项` : visible
}
function goBack() {
  if (originFlowId.value) {
    void router.push({
      path: `/projects/${projectId.value}/flows/${originFlowId.value}`,
      query: returnObjectId.value ? { from: 'data', objectId: returnObjectId.value } : undefined,
    })
  }
  else void router.push(`/projects/${projectId.value}/data`)
}
async function load() {
  const generation = ++loadGeneration; const requestedProject = projectId.value; const requestedObject = objectId.value
  loading.value = true; error.value = ''; graphError.value = ''; item.value = null; lineageGraph.value = null; erGraph.value = null; selectedEvidence.value = null
  try {
    const graphRequest = (kind: 'data_lineage' | 'database_er') => api.graph(requestedProject, kind, requestedObject, app.state.publicationSequence)
      .catch((reason: unknown): Error => reason instanceof Error ? reason : new Error('关系图读取失败'))
    const [result, lineageResult, erResult] = await Promise.all([
      api.dataObject(requestedProject, requestedObject, app.state.publicationSequence),
      graphRequest('data_lineage'),
      graphRequest('database_er'),
    ])
    if (generation !== loadGeneration || requestedProject !== projectId.value || requestedObject !== objectId.value) return
    if (!app.acceptPublication(result.publication_sequence)) return
    item.value = result.data
    if (!(lineageResult instanceof Error) && app.acceptPublication(lineageResult.publication_sequence)) lineageGraph.value = lineageResult.data
    if (!(erResult instanceof Error) && app.acceptPublication(erResult.publication_sequence)) erGraph.value = erResult.data
    const unexpectedGraphError = [lineageResult, erResult].some((entry) => entry instanceof Error && !(entry instanceof ApiError && entry.status === 404))
    if (unexpectedGraphError) graphError.value = '部分关系图读取失败，文字详情仍可正常查看。'
  }
  catch (reason) {
    if (generation !== loadGeneration || requestedProject !== projectId.value || requestedObject !== objectId.value) return
    app.handleReadError(reason); error.value = reason instanceof Error ? reason.message : '数据对象读取失败'
  }
  finally { if (generation === loadGeneration) loading.value = false }
}
watch([projectId, objectId], load, { immediate: true })
</script>

<template>
  <main class="content-page detail-page">
    <button class="back-button" @click="goBack"><ChevronLeft :size="16" />{{ originFlowId ? '返回来源流程' : '数据设计' }}</button>
    <div class="loading-line" v-if="loading" /><p class="error-text" v-else-if="error" role="alert">{{ error }}</p>
    <template v-else-if="item">
      <div class="detail-heading"><div><p class="eyebrow">{{ item.kind }}</p><h1>{{ item.qualified_name }}</h1><p>{{ item.purpose || item.summary || '尚未生成职责说明' }}</p></div><div><RouterLink class="button" :to="{ path: `/projects/${projectId}/investigations`, query: { target_kind: 'data_object', target_id: objectId } }"><SearchCode :size="16" />调查</RouterLink><button v-if="app.isAdmin.value && item.understanding_status !== 'valid'" class="button" :disabled="app.isGeneratingDetail('data_object', objectId)" @click="app.generateDetail('data_object', objectId)"><Sparkles :size="16" />{{ app.isGeneratingDetail('data_object', objectId) ? '生成中' : '生成说明' }}</button><StatusBadge :status="item.definition_status" /><StatusBadge :status="item.understanding_status" /></div></div>
      <section class="data-graph-section" aria-labelledby="data-graph-title">
        <div class="data-graph-heading">
          <div><p class="guide-question">它与哪些流程和数据有关？</p><h2 id="data-graph-title">数据关系</h2></div>
          <div class="graph-mode-switch" aria-label="数据关系图类型">
            <button :class="{ active: activeGraphKind === 'data_lineage' }" :aria-pressed="activeGraphKind === 'data_lineage'" @click="activeGraphKind = 'data_lineage'"><Network :size="15" />数据流</button>
            <button :class="{ active: activeGraphKind === 'database_er' }" :aria-pressed="activeGraphKind === 'database_er'" @click="activeGraphKind = 'database_er'"><TableProperties :size="15" />ER 图</button>
          </div>
        </div>
        <p class="graph-inline-notice" v-if="graphError" role="status">{{ graphError }}</p>
        <GraphExplorer v-if="activeGraph" :document="activeGraph" @open-reference="openGraphReference" @open-evidence="openGraphEvidence" />
        <div v-else class="graph-unavailable" role="status">
          <strong>{{ activeGraphKind === 'data_lineage' ? '该版本尚未生成数据流图' : '该版本尚未生成 ER 图' }}</strong>
          <p>下方的字段、约束与代码使用信息仍完整保留。</p>
        </div>
      </section>
      <InsightClaims
        v-if="item.explanation && app.state.publicationSequence"
        :project-id="projectId"
        :publication-sequence="app.state.publicationSequence"
        target-kind="data_object"
        :target-id="objectId"
        :explanation="item.explanation"
        :evidence="claimEvidence"
        @evidence="selectedEvidence = $event"
      />
      <section class="content-section"><div class="section-heading"><div><h2>字段</h2><span>{{ item.columns.length }}</span></div></div><div class="data-table-wrap"><table><thead><tr><th>字段</th><th>类型</th><th>空值</th><th>默认值</th><th>含义</th></tr></thead><tbody><tr v-for="column in item.columns" :key="column.id"><td><strong>{{ column.name }}</strong></td><td><code>{{ column.native_type }}</code></td><td>{{ column.nullable ? '允许' : '不允许' }}</td><td><code>{{ column.generated_expression || column.default_expression || '—' }}</code></td><td>{{ column.meaning || column.comment || '—' }}</td></tr></tbody></table></div></section>
      <div class="two-column-sections">
        <section class="content-section"><div class="section-heading"><div><KeyRound :size="18" /><h2>约束</h2></div></div><div class="definition-list"><div v-for="constraint in item.constraints" :key="constraint.name"><strong>{{ constraint.name }}</strong><span>{{ constraint.kind }} · {{ constraint.columns.join(', ') }}</span><p v-if="constraint.target">指向 {{ constraint.target }}</p><code v-if="constraint.expression">{{ constraint.expression }}</code></div><p class="muted" v-if="item.constraints.length === 0">未采集到约束</p></div></section>
        <section class="content-section"><div class="section-heading"><div><Gauge :size="18" /><h2>索引</h2></div></div><div class="definition-list"><div v-for="index in item.indexes" :key="index.name"><strong>{{ index.name }}</strong><span>{{ index.unique ? '唯一' : '普通' }} · {{ index.parts.join(', ') }}</span><code v-if="index.predicate">{{ index.predicate }}</code></div><p class="muted" v-if="item.indexes.length === 0">未采集到索引</p></div></section>
      </div>
      <section class="content-section"><div class="section-heading"><div><Link2 :size="18" /><h2>代码使用</h2></div></div><div class="usage-list"><div v-for="usage in item.usages" :key="usage.evidence.id"><StatusBadge :status="usage.certainty" /><strong>{{ usage.access_kind }}</strong><span :title="(usage.fields ?? []).join('、')">{{ usageFieldsLabel(usage.fields) }}</span><div class="usage-actions"><button v-if="usage.flow_id" class="text-action" @click="openFlow(usage.flow_id)">查看流程<ArrowRight :size="14" /></button><button class="text-action" @click="selectedEvidence = usage.evidence"><FileCode2 :size="15" />{{ usage.evidence.label }}</button></div></div><p class="muted" v-if="item.usages.length === 0">未发现可确定的代码使用关系</p></div></section>
      <section class="content-section"><div class="section-heading"><div><h2>相关流程</h2></div></div><div class="summary-list"><button v-for="flow in item.related_flows" :key="flow.id" class="summary-row" @click="openFlow(flow.id)"><div><strong>{{ flow.title }}</strong><p>{{ flow.summary }}</p></div><ArrowRight :size="16" /></button><p class="muted" v-if="item.related_flows.length === 0">尚无相关流程</p></div></section>
      <div class="evidence-links"><button v-for="evidence in item.evidence" :key="evidence.id" class="button subtle" @click="selectedEvidence = evidence"><FileCode2 :size="15" />{{ evidence.label }}</button></div>
      <EvidenceDrawer :project-id="projectId" :evidence="selectedEvidence" @close="selectedEvidence = null" />
    </template>
  </main>
</template>
