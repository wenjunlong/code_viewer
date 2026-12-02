<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { CheckCircle2, Flag, MessageCircle, RefreshCw, RotateCcw } from 'lucide-vue-next'
import { api } from '../api'
import { useAppState } from '../state'
import type { InsightIssue, InsightIssueEvent, InsightIssueSummary } from '../types'
import StatusBadge from '../components/StatusBadge.vue'

const route = useRoute()
const router = useRouter()
const app = useAppState()
const projectId = computed(() => Number(route.params.projectId))
const status = ref<'open' | 'resolved'>('open')
const issues = ref<InsightIssueSummary[]>([])
const selected = ref<InsightIssue | null>(null)
const loading = ref(true)
const loadingDetail = ref(false)
const loadingMoreIssues = ref(false)
const loadingMoreEvents = ref(false)
const error = ref('')
const comment = ref('')
const statusNote = ref('')
const saving = ref(false)
let generation = 0
let detailGeneration = 0
const ISSUE_PAGE_SIZE = 100
const issueCursor = ref<number | null>(null)

const eventLabels: Record<InsightIssueEvent['event_kind'], string> = {
  reported: '已报告', commented: '补充说明', resolved: '已解决', reopened: '重新打开',
}

function formatTime(value: string) {
  return new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value))
}

async function selectIssue(issue: InsightIssueSummary) {
  const current = ++detailGeneration
  const requestedProject = projectId.value
  selected.value = null
  loadingDetail.value = true
  loadingMoreEvents.value = false
  error.value = ''
  try {
    const result = await api.insightIssue(requestedProject, issue.id)
    if (
      current !== detailGeneration
      || projectId.value !== requestedProject
      || result.project_id !== requestedProject
      || result.id !== issue.id
    ) return
    selected.value = result
  } catch (reason) {
    if (current === detailGeneration && projectId.value === requestedProject) {
      error.value = reason instanceof Error ? reason.message : '问题详情读取失败'
    }
  } finally {
    if (current === detailGeneration) loadingDetail.value = false
  }
}

async function load() {
  const current = ++generation
  ++detailGeneration
  const requestedProject = projectId.value
  loading.value = true
  loadingDetail.value = false
  loadingMoreIssues.value = false
  loadingMoreEvents.value = false
  issueCursor.value = null
  error.value = ''
  selected.value = null
  try {
    const result = await api.insightIssues(requestedProject, {
      status: status.value,
      limit: ISSUE_PAGE_SIZE + 1,
    })
    if (current !== generation || projectId.value !== requestedProject) return
    const page = result.slice(0, ISSUE_PAGE_SIZE)
    issues.value = page
    issueCursor.value = result.length > ISSUE_PAGE_SIZE ? page.at(-1)?.id ?? null : null
    if (page[0]) await selectIssue(page[0])
  } catch (reason) {
    if (current === generation) error.value = reason instanceof Error ? reason.message : '问题列表读取失败'
  } finally {
    if (current === generation) loading.value = false
  }
}

async function loadMoreIssuesPage() {
  if (!issueCursor.value || loadingMoreIssues.value) return
  const current = generation
  const requestedProject = projectId.value
  const requestedStatus = status.value
  const cursor = issueCursor.value
  loadingMoreIssues.value = true
  error.value = ''
  try {
    const result = await api.insightIssues(requestedProject, {
      status: requestedStatus,
      cursor,
      limit: ISSUE_PAGE_SIZE + 1,
    })
    if (
      current !== generation
      || projectId.value !== requestedProject
      || status.value !== requestedStatus
    ) return
    const page = result.slice(0, ISSUE_PAGE_SIZE)
    const known = new Set(issues.value.map((issue) => issue.id))
    issues.value.push(...page.filter((issue) => !known.has(issue.id)))
    issueCursor.value = result.length > ISSUE_PAGE_SIZE ? page.at(-1)?.id ?? null : null
  } catch (reason) {
    if (current === generation) error.value = reason instanceof Error ? reason.message : '更多问题读取失败'
  } finally {
    if (current === generation) loadingMoreIssues.value = false
  }
}

async function loadMoreEventsPage() {
  const issue = selected.value
  if (!issue?.events_next_cursor || loadingMoreEvents.value) return
  const current = detailGeneration
  const requestedProject = projectId.value
  const cursor = issue.events_next_cursor
  loadingMoreEvents.value = true
  error.value = ''
  try {
    const result = await api.insightIssue(requestedProject, issue.id, cursor)
    if (
      current !== detailGeneration
      || projectId.value !== requestedProject
      || selected.value?.id !== issue.id
      || result.project_id !== requestedProject
      || result.id !== issue.id
    ) return
    const known = new Set(selected.value.events.map((event) => event.id))
    selected.value = {
      ...result,
      events: [...result.events.filter((event) => !known.has(event.id)), ...selected.value.events],
    }
  } catch (reason) {
    if (current === detailGeneration) error.value = reason instanceof Error ? reason.message : '更多事件读取失败'
  } finally {
    if (current === detailGeneration) loadingMoreEvents.value = false
  }
}

async function addComment() {
  if (!selected.value || !comment.value.trim() || saving.value) return
  saving.value = true
  error.value = ''
  try {
    selected.value = await api.commentInsightIssue(
      projectId.value, selected.value.id, comment.value.trim(),
    )
    comment.value = ''
  } catch (reason) { error.value = reason instanceof Error ? reason.message : '评论提交失败' }
  finally { saving.value = false }
}

async function changeStatus() {
  if (!selected.value || !statusNote.value.trim() || saving.value) return
  saving.value = true
  error.value = ''
  const next = selected.value.status === 'open' ? 'resolved' : 'open'
  try {
    await api.updateInsightIssue(
      projectId.value, selected.value.id, selected.value.revision, next, statusNote.value.trim(),
    )
    statusNote.value = ''
    await load()
  } catch (reason) { error.value = reason instanceof Error ? reason.message : '状态更新失败' }
  finally { saving.value = false }
}

function openTarget(issue: InsightIssueSummary) {
  if (!issue.current_target_id) return
  const section = issue.target_kind === 'flow' ? 'flows' : 'data'
  void router.push(`/projects/${projectId.value}/${section}/${issue.current_target_id}`)
}

watch([projectId, status], load, { immediate: true })
</script>

<template>
  <main class="content-page issues-page">
    <div class="content-heading">
      <div><p class="eyebrow">持续反馈</p><h1>说明问题</h1></div>
      <div class="issue-filters" aria-label="问题状态筛选">
        <button :class="{ active: status === 'open' }" @click="status = 'open'">待处理</button>
        <button :class="{ active: status === 'resolved' }" @click="status = 'resolved'">已解决</button>
      </div>
    </div>
    <p v-if="error" class="error-text" role="alert">{{ error }}</p>
    <div v-if="loading" class="loading-line" />
    <div v-else-if="issues.length === 0" class="empty-state">
      <CheckCircle2 :size="34" /><h2>{{ status === 'open' ? '没有待处理问题' : '还没有已解决问题' }}</h2>
    </div>
    <div v-else class="issues-workspace">
      <ol class="issue-list" aria-label="问题列表">
        <li v-for="issue in issues" :key="issue.id">
          <button :class="{ selected: selected?.id === issue.id }" @click="selectIssue(issue)">
            <Flag :size="15" /><span><strong>{{ issue.source_snapshot.target_title }}</strong><small>{{ issue.source_snapshot.claim.text }}</small></span><StatusBadge :status="issue.status" />
          </button>
        </li>
        <li v-if="issueCursor" class="load-more-row"><button :disabled="loadingMoreIssues" @click="loadMoreIssuesPage">{{ loadingMoreIssues ? '加载中' : '加载更多问题' }}</button></li>
      </ol>
      <section class="issue-detail" aria-live="polite">
        <div v-if="loadingDetail" class="loading-line" />
        <template v-else-if="selected">
          <header>
            <div><p class="eyebrow">问题 #{{ selected.id }}</p><h2>{{ selected.source_snapshot.target_title }}</h2></div>
            <button class="text-action" :disabled="!selected.current_target_id" :title="selected.current_target_id ? undefined : '当前发布中已无此说明'" @click="openTarget(selected)">查看当前说明</button>
          </header>
          <div class="issue-claim"><StatusBadge :status="selected.source_snapshot.claim.support_level" /><p>{{ selected.source_snapshot.claim.text }}</p></div>
          <div class="issue-evidence" v-if="selected.source_snapshot.evidence.length"><strong>原始依据</strong><span v-for="item in selected.source_snapshot.evidence" :key="item.id">{{ item.label }}</span></div>
          <section class="event-timeline">
            <h3>事件记录</h3>
            <button v-if="selected.events_next_cursor" class="button subtle timeline-more" :disabled="loadingMoreEvents" @click="loadMoreEventsPage">{{ loadingMoreEvents ? '加载中' : '加载更早事件' }}</button>
            <ol><li v-for="event in selected.events" :key="event.id"><span class="event-dot" /><div><strong>{{ eventLabels[event.event_kind] }}</strong><time>{{ formatTime(event.created_at) }}</time><p v-if="event.note">{{ event.note }}</p><small>{{ event.actor }}</small></div></li></ol>
          </section>
          <form class="issue-action-form" @submit.prevent="addComment">
            <label for="issue-comment"><MessageCircle :size="15" />补充说明</label>
            <textarea id="issue-comment" v-model="comment" maxlength="4000" rows="3" required />
            <button class="button" :disabled="saving || !comment.trim()">提交评论</button>
          </form>
          <form v-if="app.isAdmin.value" class="issue-action-form admin-action" @submit.prevent="changeStatus">
            <label for="status-note"><component :is="selected.status === 'open' ? CheckCircle2 : RotateCcw" :size="15" />{{ selected.status === 'open' ? '解决问题' : '重新打开' }}</label>
            <textarea id="status-note" v-model="statusNote" maxlength="4000" rows="3" required :placeholder="selected.status === 'open' ? '说明修复或处理结果' : '说明重新打开原因'" />
            <button class="button primary" :disabled="saving || !statusNote.trim()"><RefreshCw v-if="saving" class="spin" :size="14" />{{ selected.status === 'open' ? '标记为已解决' : '重新打开' }}</button>
          </form>
        </template>
      </section>
    </div>
  </main>
</template>
