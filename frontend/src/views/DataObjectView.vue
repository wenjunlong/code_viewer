<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { ChevronLeft, FileCode2, ArrowRight, KeyRound, Link2, Gauge, SearchCode, Sparkles } from 'lucide-vue-next'
import { api } from '../api'
import { useAppState } from '../state'
import type { DataObjectDetail, EvidenceRef } from '../types'
import StatusBadge from '../components/StatusBadge.vue'
import EvidenceDrawer from '../components/EvidenceDrawer.vue'
import InsightClaims from '../components/InsightClaims.vue'

const route = useRoute(); const router = useRouter(); const app = useAppState()
const projectId = computed(() => Number(route.params.projectId)); const objectId = computed(() => Number(route.params.objectId))
const originFlowId = computed(() => route.query.from === 'flow' ? Number(route.query.flowId) : null)
const returnObjectId = computed(() => route.query.returnObjectId ? Number(route.query.returnObjectId) : null)
const item = ref<DataObjectDetail | null>(null); const selectedEvidence = ref<EvidenceRef | null>(null); const loading = ref(true); const error = ref('')
const claimEvidence = computed(() => {
  const refs = [...(item.value?.evidence ?? []), ...(item.value?.usages ?? []).map((usage) => usage.evidence)]
  return [...new Map(refs.map((entry) => [entry.id, entry])).values()]
})
let loadGeneration = 0
function openFlow(flowId: number) {
  void router.push({ path: `/projects/${projectId.value}/flows/${flowId}`, query: { from: 'data', objectId: objectId.value } })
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
  loading.value = true; error.value = ''; item.value = null; selectedEvidence.value = null
  try {
    const result = await api.dataObject(requestedProject, requestedObject, app.state.publicationSequence)
    if (generation !== loadGeneration || requestedProject !== projectId.value || requestedObject !== objectId.value) return
    if (app.acceptPublication(result.publication_sequence)) item.value = result.data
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
      <section class="content-section"><div class="section-heading"><div><Link2 :size="18" /><h2>代码使用</h2></div></div><div class="usage-list"><div v-for="usage in item.usages" :key="usage.evidence.id"><StatusBadge :status="usage.certainty" /><strong>{{ usage.access_kind }}</strong><span>{{ (usage.fields ?? []).join(', ') || '表级操作' }}</span><div class="usage-actions"><button v-if="usage.flow_id" class="text-action" @click="openFlow(usage.flow_id)">查看流程<ArrowRight :size="14" /></button><button class="text-action" @click="selectedEvidence = usage.evidence"><FileCode2 :size="15" />{{ usage.evidence.label }}</button></div></div><p class="muted" v-if="item.usages.length === 0">未发现可确定的代码使用关系</p></div></section>
      <section class="content-section"><div class="section-heading"><div><h2>相关流程</h2></div></div><div class="summary-list"><button v-for="flow in item.related_flows" :key="flow.id" class="summary-row" @click="openFlow(flow.id)"><div><strong>{{ flow.title }}</strong><p>{{ flow.summary }}</p></div><ArrowRight :size="16" /></button><p class="muted" v-if="item.related_flows.length === 0">尚无相关流程</p></div></section>
      <div class="evidence-links"><button v-for="evidence in item.evidence" :key="evidence.id" class="button subtle" @click="selectedEvidence = evidence"><FileCode2 :size="15" />{{ evidence.label }}</button></div>
      <EvidenceDrawer :project-id="projectId" :evidence="selectedEvidence" @close="selectedEvidence = null" />
    </template>
  </main>
</template>
