<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { ChevronLeft, ChevronRight, FileCode2, ArrowDown, GitBranch, RotateCcw, Clock3, Database, SearchCode, Sparkles } from 'lucide-vue-next'
import { api, ApiError } from '../api'
import { useAppState } from '../state'
import type { EvidenceRef, FlowDetail, GraphDocument, GraphNode } from '../types'
import StatusBadge from '../components/StatusBadge.vue'
import EvidenceDrawer from '../components/EvidenceDrawer.vue'
import InsightClaims from '../components/InsightClaims.vue'
import GraphExplorer from '../components/graph/GraphExplorer.vue'

const route = useRoute(); const router = useRouter(); const app = useAppState()
const projectId = computed(() => Number(route.params.projectId)); const flowId = computed(() => Number(route.params.flowId))
const originObjectId = computed(() => route.query.from === 'data' ? Number(route.query.objectId) : null)
const flow = ref<FlowDetail | null>(null); const selectedEvidence = ref<EvidenceRef | null>(null); const loading = ref(true); const error = ref('')
const graph = ref<GraphDocument | null>(null); const graphError = ref('')
let loadGeneration = 0
const orderedNodes = computed(() => [...(flow.value?.nodes ?? [])].sort((a, b) => a.order - b.order))
const nodeLabels = computed(() => new Map(orderedNodes.value.map((node) => [node.id, `${node.order + 1}. ${node.title}`])))
const claimEvidence = computed(() => {
  const items = [...(flow.value?.evidence ?? []), ...orderedNodes.value.flatMap((node) => node.evidence ?? [])]
  return [...new Map(items.map((item) => [item.id, item])).values()]
})
function linkEndpoint(id: number) { return nodeLabels.value.get(id) ?? `未知节点 ${id}` }
function linkIcon(kind: string) { return kind === 'condition' ? GitBranch : kind === 'loop' ? RotateCcw : kind === 'async' ? Clock3 : kind === 'data_usage' ? Database : ArrowDown }
function openDataObject(dataObjectId: number) {
  void router.push({
    path: `/projects/${projectId.value}/data/${dataObjectId}`,
    query: {
      from: 'flow',
      flowId: flowId.value,
      ...(originObjectId.value ? { returnObjectId: originObjectId.value } : {}),
    },
  })
}
function goBack() {
  if (originObjectId.value) void router.push(`/projects/${projectId.value}/data/${originObjectId.value}`)
  else void router.push(`/projects/${projectId.value}/flows`)
}
function legacyGraph(item: FlowDetail): GraphDocument {
  const incoming = new Set(item.links.map((link) => link.to))
  return {
    schema_version: 1,
    id: `legacy-control-flow:${item.id}`,
    graph_kind: 'control_flow',
    title: `${item.title} 关系图`,
    subject_kind: 'flow',
    subject_id: item.id,
    roots: item.nodes.filter((node) => !incoming.has(node.id)).map((node) => `flow:${item.id}:node:${node.id}`),
    nodes: item.nodes.map((node) => ({
      id: `flow:${item.id}:node:${node.id}`,
      stable_key: `legacy:${item.id}:${node.id}`,
      kind: node.kind,
      title: node.title,
      summary: node.summary,
      reference_kind: node.data_object_id ? 'data_object' : 'flow',
      reference_id: node.data_object_id || item.id,
      certainty: node.certainty,
      evidence_ids: (node.evidence ?? []).map((evidence) => evidence.id),
      status: 'resolved',
      group_id: null,
      attributes: node.data_object_id ? { data_object_id: node.data_object_id } : {},
    })),
    edges: item.links.map((link, index) => ({
      id: `flow:${item.id}:edge:${link.from}:${link.to}:${link.kind}:${index}`,
      source: `flow:${item.id}:node:${link.from}`,
      target: `flow:${item.id}:node:${link.to}`,
      kind: link.kind,
      label: link.label,
      certainty: link.certainty,
      evidence_ids: [],
      direction: 'forward',
      attributes: {},
    })),
    coverage: {
      complete: true,
      included_node_count: item.nodes.length,
      total_node_count: item.nodes.length,
      included_edge_count: item.links.length,
      total_edge_count: item.links.length,
      truncated: false,
      truncation_reason: null,
      unresolved_edge_count: 0,
    },
    limitations: ['该历史版本未生成统一图文档；此图严格按已发布流程节点和关系回退展示。'],
  }
}
function openGraphReference(node: GraphNode) {
  const attributeDataObjectId = Number(node.attributes?.data_object_id)
  if (Number.isInteger(attributeDataObjectId) && attributeDataObjectId > 0) openDataObject(attributeDataObjectId)
  else if (node.reference_kind === 'data_object' && node.reference_id) openDataObject(node.reference_id)
  else if (node.reference_kind === 'flow' && node.reference_id !== flowId.value) void router.push(`/projects/${projectId.value}/flows/${node.reference_id}`)
}
function openGraphEvidence(evidenceId: number) {
  selectedEvidence.value = { id: evidenceId, kind: 'tool_output', label: `证据 #${evidenceId}` }
}
async function load() {
  const generation = ++loadGeneration; const requestedProject = projectId.value; const requestedFlow = flowId.value
  loading.value = true; error.value = ''; graphError.value = ''; flow.value = null; graph.value = null; selectedEvidence.value = null
  try {
    const graphRequest = api.graph(requestedProject, 'control_flow', requestedFlow, app.state.publicationSequence)
      .catch((reason: unknown): Error => reason instanceof Error ? reason : new Error('关系图读取失败'))
    const [result, graphResult] = await Promise.all([
      api.flow(requestedProject, requestedFlow, app.state.publicationSequence),
      graphRequest,
    ])
    if (generation !== loadGeneration || requestedProject !== projectId.value || requestedFlow !== flowId.value) return
    if (!app.acceptPublication(result.publication_sequence)) return
    flow.value = result.data
    if (!(graphResult instanceof Error) && app.acceptPublication(graphResult.publication_sequence)) graph.value = graphResult.data
    else {
      graph.value = legacyGraph(result.data)
      if (!(graphResult instanceof ApiError && graphResult.status === 404)) graphError.value = '统一关系图读取失败，当前展示历史兼容图。'
    }
  }
  catch (reason) {
    if (generation !== loadGeneration || requestedProject !== projectId.value || requestedFlow !== flowId.value) return
    app.handleReadError(reason); error.value = reason instanceof Error ? reason.message : '流程读取失败'
  }
  finally { if (generation === loadGeneration) loading.value = false }
}
watch([projectId, flowId], load, { immediate: true })
</script>

<template>
  <main class="content-page detail-page">
    <button class="back-button" @click="goBack"><ChevronLeft :size="16" />{{ originObjectId ? '返回来源数据对象' : '执行流程' }}</button>
    <div class="loading-line" v-if="loading" /><p class="error-text" v-else-if="error" role="alert">{{ error }}</p>
    <template v-else-if="flow">
      <div class="detail-heading"><div><p class="eyebrow">{{ flow.entry_kind }}</p><h1>{{ flow.title }}</h1><p class="detail-guide">这条流程包含 {{ orderedNodes.length }} 个步骤。先看全貌，再按顺序查看每一步的输入、输出与证据。</p></div><div><RouterLink class="button" :to="{ path: `/projects/${projectId}/investigations`, query: { target_kind: 'flow', target_id: flowId } }"><SearchCode :size="16" />调查</RouterLink><button v-if="app.isAdmin.value && flow.understanding_status !== 'valid'" class="button" :disabled="app.isGeneratingDetail('flow', flowId)" @click="app.generateDetail('flow', flowId)"><Sparkles :size="16" />{{ app.isGeneratingDetail('flow', flowId) ? '生成中' : '生成说明' }}</button><StatusBadge :status="flow.understanding_status" /></div></div>
      <p class="graph-inline-notice" v-if="graphError" role="status">{{ graphError }}</p>
      <GraphExplorer v-if="graph" :document="graph" @open-reference="openGraphReference" @open-evidence="openGraphEvidence" />
      <section class="completion-band" v-if="flow.completion_meaning"><strong>完成含义</strong><p>{{ flow.completion_meaning }}</p></section>
      <details class="flow-description-details" v-if="flow.purpose || flow.summary">
        <summary><span><strong>完整流程说明</strong><small>查看未经删减的目标与行为描述</small></span><ChevronRight :size="16" /></summary>
        <p>{{ flow.purpose || flow.summary }}</p>
      </details>
      <InsightClaims
        v-if="flow.explanation && app.state.publicationSequence"
        :project-id="projectId"
        :publication-sequence="app.state.publicationSequence"
        target-kind="flow"
        :target-id="flowId"
        :explanation="flow.explanation"
        :evidence="claimEvidence"
        @evidence="selectedEvidence = $event"
      />
      <div class="flow-workspace">
        <ol class="flow-timeline">
          <li v-for="node in orderedNodes" :id="`flow-node-${node.id}`" :key="node.id" :class="`node-${node.kind}`">
            <div class="node-marker">{{ node.order + 1 }}</div>
            <article><header><span>{{ node.kind }}</span><StatusBadge :status="node.certainty" /></header><h2>{{ node.title }}</h2><p v-if="node.summary">{{ node.summary }}</p><dl v-if="node.inputs?.length || node.outputs?.length"><template v-if="node.inputs?.length"><dt>输入</dt><dd>{{ node.inputs.join('；') }}</dd></template><template v-if="node.outputs?.length"><dt>输出</dt><dd>{{ node.outputs.join('；') }}</dd></template></dl><div class="evidence-links"><button v-if="node.data_object_id" class="text-action" @click="openDataObject(node.data_object_id)"><Database :size="14" />查看数据对象</button><button v-for="evidence in node.evidence" :key="evidence.id" class="text-action" @click="selectedEvidence = evidence"><FileCode2 :size="14" />{{ evidence.label }}</button></div></article>
          </li>
        </ol>
        <aside class="flow-relations"><h2>关系</h2><ol><li v-for="(link, index) in flow.links" :key="index"><component :is="linkIcon(link.kind)" :size="15" /><span>{{ linkEndpoint(link.from) }} → {{ linkEndpoint(link.to) }}</span><strong>{{ link.label || link.kind }}</strong><StatusBadge :status="link.certainty" /></li></ol></aside>
      </div>
      <EvidenceDrawer :project-id="projectId" :evidence="selectedEvidence" @close="selectedEvidence = null" />
    </template>
  </main>
</template>
