<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { ChevronLeft, FileCode2, ArrowDown, GitBranch, RotateCcw, Clock3, Database, SearchCode, Sparkles } from 'lucide-vue-next'
import { api } from '../api'
import { useAppState } from '../state'
import type { EvidenceRef, FlowDetail } from '../types'
import StatusBadge from '../components/StatusBadge.vue'
import EvidenceDrawer from '../components/EvidenceDrawer.vue'
import InsightClaims from '../components/InsightClaims.vue'

const route = useRoute(); const router = useRouter(); const app = useAppState()
const projectId = computed(() => Number(route.params.projectId)); const flowId = computed(() => Number(route.params.flowId))
const originObjectId = computed(() => route.query.from === 'data' ? Number(route.query.objectId) : null)
const flow = ref<FlowDetail | null>(null); const selectedEvidence = ref<EvidenceRef | null>(null); const loading = ref(true); const error = ref('')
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
async function load() {
  const generation = ++loadGeneration; const requestedProject = projectId.value; const requestedFlow = flowId.value
  loading.value = true; error.value = ''; flow.value = null; selectedEvidence.value = null
  try {
    const result = await api.flow(requestedProject, requestedFlow, app.state.publicationSequence)
    if (generation !== loadGeneration || requestedProject !== projectId.value || requestedFlow !== flowId.value) return
    if (app.acceptPublication(result.publication_sequence)) flow.value = result.data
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
      <div class="detail-heading"><div><p class="eyebrow">{{ flow.entry_kind }}</p><h1>{{ flow.title }}</h1><p>{{ flow.purpose || flow.summary || '尚未生成流程说明' }}</p></div><div><RouterLink class="button" :to="{ path: `/projects/${projectId}/investigations`, query: { target_kind: 'flow', target_id: flowId } }"><SearchCode :size="16" />调查</RouterLink><button v-if="app.isAdmin.value && flow.understanding_status !== 'valid'" class="button" :disabled="app.isGeneratingDetail('flow', flowId)" @click="app.generateDetail('flow', flowId)"><Sparkles :size="16" />{{ app.isGeneratingDetail('flow', flowId) ? '生成中' : '生成说明' }}</button><StatusBadge :status="flow.understanding_status" /></div></div>
      <section class="completion-band" v-if="flow.completion_meaning"><strong>完成含义</strong><p>{{ flow.completion_meaning }}</p></section>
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
          <li v-for="node in orderedNodes" :key="node.id" :class="`node-${node.kind}`">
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
