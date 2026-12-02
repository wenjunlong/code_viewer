<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Ban, Check, ChevronRight, FileSearch, Plus, SearchCode } from 'lucide-vue-next'
import { api } from '../api'
import EvidenceDrawer from '../components/EvidenceDrawer.vue'
import StatusBadge from '../components/StatusBadge.vue'
import { useAppState } from '../state'
import type { EvidenceRef, Investigation, InvestigationStep } from '../types'

const app = useAppState()
const route = useRoute()
const projectId = computed(() => app.state.project?.id ?? 0)
const target = computed(() => {
  const kind = route.query.target_kind
  const id = Number(route.query.target_id)
  if ((kind === 'flow' || kind === 'data_object') && Number.isInteger(id) && id > 0) {
    return { kind, id } as const
  }
  return undefined
})
const question = ref('')
const kind = ref<'question' | 'refinement'>('question')
const investigations = ref<Investigation[]>([])
const selected = ref<Investigation | null>(null)
const steps = ref<InvestigationStep[]>([])
const evidence = ref<EvidenceRef | null>(null)
const loading = ref(true)
const loadingMore = ref(false)
const creating = ref(false)
const cancelling = ref(false)
const applying = ref(false)
const applyComplete = ref(false)
const error = ref('')
const nextCursor = ref<number | null>(null)
let generation = 0
let pollTimer: number | undefined
let refinementPollTimer: number | undefined

const active = computed(() => selected.value?.status === 'queued' || selected.value?.status === 'running')

function formatTime(value: string) {
  return new Intl.DateTimeFormat('zh-CN', {
    dateStyle: 'short', timeStyle: 'short',
  }).format(new Date(value))
}

function evidenceRef(id: number): EvidenceRef {
  return { id, kind: 'source', label: `证据 #${id}` }
}

function schedulePoll() {
  if (pollTimer) window.clearTimeout(pollTimer)
  if (active.value) pollTimer = window.setTimeout(() => void refreshSelected(), 1200)
}

async function loadSteps(item: Investigation) {
  const response = await api.investigationSteps(projectId.value, item.id)
  if (selected.value?.id === item.id) steps.value = response.items
}

async function selectInvestigation(item: Investigation) {
  selected.value = item
  steps.value = []
  error.value = ''
  applyComplete.value = false
  try {
    const [detail] = await Promise.all([
      api.investigation(projectId.value, item.id),
      loadSteps(item),
    ])
    if (selected.value?.id !== item.id) return
    selected.value = detail
    const index = investigations.value.findIndex((candidate) => candidate.id === detail.id)
    if (index >= 0) investigations.value[index] = detail
    schedulePoll()
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '调查读取失败'
  }
}

async function refreshSelected() {
  const item = selected.value
  if (!item) return
  try {
    const detail = await api.investigation(projectId.value, item.id)
    if (selected.value?.id !== item.id) return
    selected.value = detail
    const index = investigations.value.findIndex((candidate) => candidate.id === detail.id)
    if (index >= 0) investigations.value[index] = detail
    await loadSteps(detail)
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '调查状态读取失败'
  } finally {
    schedulePoll()
  }
}

async function load() {
  const current = ++generation
  loading.value = true
  error.value = ''
  selected.value = null
  steps.value = []
  try {
    const response = await api.investigations(projectId.value)
    if (current !== generation) return
    investigations.value = response.items
    nextCursor.value = response.next_cursor
    if (response.items[0]) await selectInvestigation(response.items[0])
  } catch (reason) {
    if (current === generation) error.value = reason instanceof Error ? reason.message : '调查列表读取失败'
  } finally {
    if (current === generation) loading.value = false
  }
}

async function loadMore() {
  if (!nextCursor.value || loadingMore.value) return
  loadingMore.value = true
  try {
    const response = await api.investigations(projectId.value, nextCursor.value)
    const known = new Set(investigations.value.map((item) => item.id))
    investigations.value.push(...response.items.filter((item) => !known.has(item.id)))
    nextCursor.value = response.next_cursor
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '更多调查读取失败'
  } finally {
    loadingMore.value = false
  }
}

async function createInvestigation() {
  const text = question.value.trim()
  if (
    !text
    || !projectId.value
    || !app.state.publicationSequence
    || creating.value
    || (kind.value === 'refinement' && !target.value)
  ) return
  creating.value = true
  error.value = ''
  try {
    const item = await api.createInvestigation(projectId.value, {
      publication_sequence: app.state.publicationSequence,
      kind: kind.value,
      question: text,
      target: target.value,
    })
    investigations.value = [item, ...investigations.value.filter((value) => value.id !== item.id)]
    question.value = ''
    await selectInvestigation(item)
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '调查创建失败'
  } finally {
    creating.value = false
  }
}

function pollRefinementJob(jobId: number) {
  if (refinementPollTimer) window.clearTimeout(refinementPollTimer)
  refinementPollTimer = window.setTimeout(async () => {
    try {
      const job = await api.job(jobId)
      if (job.status === 'queued' || job.status === 'running') {
        pollRefinementJob(jobId)
        return
      }
      applying.value = false
      if (job.status === 'succeeded') {
        applyComplete.value = true
        if (app.state.project) await app.loadProject(app.state.project.id)
      } else {
        error.value = job.error?.message || '精修发布失败'
      }
    } catch (reason) {
      applying.value = false
      error.value = reason instanceof Error ? reason.message : '精修任务读取失败'
    }
  }, 800)
}

async function applyRefinement() {
  const item = selected.value
  if (
    !item
    || item.investigation_kind !== 'refinement'
    || item.status !== 'succeeded'
    || applying.value
  ) return
  applying.value = true
  applyComplete.value = false
  error.value = ''
  try {
    const job = await api.applyRefinement(projectId.value, item.id, item.publication_sequence)
    pollRefinementJob(job.id)
  } catch (reason) {
    applying.value = false
    error.value = reason instanceof Error ? reason.message : '精修应用失败'
  }
}

async function cancel() {
  if (!selected.value || cancelling.value) return
  cancelling.value = true
  error.value = ''
  try {
    await api.cancelInvestigation(projectId.value, selected.value.id)
    await refreshSelected()
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '调查取消失败'
  } finally {
    cancelling.value = false
  }
}

watch(projectId, (id) => { if (id) void load() }, { immediate: true })
onUnmounted(() => {
  if (pollTimer) window.clearTimeout(pollTimer)
  if (refinementPollTimer) window.clearTimeout(refinementPollTimer)
})
</script>

<template>
  <main class="content-page investigations-page">
    <div class="content-heading">
      <div><p class="eyebrow">只读调查</p><h1>项目调查</h1></div>
      <StatusBadge v-if="selected" :status="selected.status" />
    </div>
    <form class="investigation-compose" @submit.prevent="createInvestigation">
      <label v-if="app.isAdmin.value" for="investigation-kind">类型</label>
      <select v-if="app.isAdmin.value" id="investigation-kind" v-model="kind">
        <option value="question">问题调查</option>
        <option value="refinement" :disabled="!target">解释精修</option>
      </select>
      <label for="investigation-question">问题</label>
      <textarea
        id="investigation-question"
        v-model="question"
        maxlength="4000"
        rows="3"
        required
        placeholder="例如：修改 refund.status 会影响哪些流程？"
      />
      <span v-if="target" class="investigation-target">{{ target.kind === 'flow' ? '流程' : '数据对象' }} #{{ target.id }}</span>
      <button class="button primary" :disabled="creating || !question.trim() || !app.state.publicationSequence || (kind === 'refinement' && !target)">
        <Plus :size="16" />{{ creating ? '创建中' : '发起调查' }}
      </button>
    </form>
    <p v-if="error" class="error-text" role="alert">{{ error }}</p>
    <div v-if="loading" class="loading-line" />
    <div v-else-if="investigations.length === 0" class="empty-state">
      <SearchCode :size="34" /><h2>暂无调查</h2>
    </div>
    <div v-else class="investigation-workspace">
      <ol class="investigation-list" aria-label="调查列表">
        <li v-for="item in investigations" :key="item.id">
          <button :class="{ selected: selected?.id === item.id }" @click="selectInvestigation(item)">
            <FileSearch :size="17" />
            <span><strong>{{ item.question }}</strong><small>发布版本 {{ item.publication_sequence }} · {{ formatTime(item.created_at) }}</small></span>
            <StatusBadge :status="item.status" /><ChevronRight :size="15" />
          </button>
        </li>
        <li v-if="nextCursor" class="investigation-more">
          <button :disabled="loadingMore" @click="loadMore">{{ loadingMore ? '加载中' : '加载更多' }}</button>
        </li>
      </ol>
      <section v-if="selected" class="investigation-detail" aria-live="polite">
        <header>
          <div><p class="eyebrow">发布版本 {{ selected.publication_sequence }}</p><h2>{{ selected.question }}</h2></div>
          <div class="investigation-commands">
            <button v-if="active" class="button subtle small" :disabled="cancelling" @click="cancel"><Ban :size="14" />取消</button>
            <button
              v-if="app.isAdmin.value && selected.investigation_kind === 'refinement' && selected.status === 'succeeded'"
              class="button primary small"
              :disabled="applying || applyComplete"
              @click="applyRefinement"
            ><Check :size="14" />{{ applyComplete ? '已应用' : applying ? '应用中' : '应用精修' }}</button>
          </div>
        </header>
        <p v-if="selected.result?.summary" class="investigation-summary">{{ selected.result.summary }}</p>
        <div v-if="selected.stop_reason" class="investigation-stop"><strong>停止原因</strong><code>{{ selected.stop_reason.code }}</code></div>
        <section class="investigation-claims">
          <h3>调查结论</h3>
          <p v-if="selected.claims.length === 0" class="muted">尚无结论</p>
          <article v-for="claim in selected.claims" :key="claim.id" class="investigation-claim">
            <div><strong>{{ claim.claim_kind }}</strong><StatusBadge :status="claim.support_level" /></div>
            <p>{{ claim.statement }}</p>
            <div v-if="claim.evidence_ids.length" class="evidence-links">
              <button v-for="id in claim.evidence_ids" :key="id" class="text-action" @click="evidence = evidenceRef(id)">证据 #{{ id }}</button>
            </div>
            <ul v-if="claim.limitations.length"><li v-for="item in claim.limitations" :key="item">{{ item }}</li></ul>
          </article>
        </section>
        <section class="investigation-steps">
          <h3>执行步骤</h3>
          <ol><li v-for="step in steps" :key="step.id"><span>{{ step.sequence }}</span><div><strong>{{ step.tool_name ?? '生成结论' }}</strong><small>{{ step.item_count }} 项{{ step.truncated ? ' · 已截断' : '' }}</small></div><StatusBadge :status="step.status" /></li></ol>
        </section>
      </section>
    </div>
    <EvidenceDrawer
      :project-id="projectId"
      :evidence="evidence"
      :publication-sequence="selected?.publication_sequence"
      @close="evidence = null"
    />
  </main>
</template>
