<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref } from 'vue'
import { useRouter } from 'vue-router'
import { Flag, FileCode2, X } from 'lucide-vue-next'
import { api, ApiError } from '../api'
import { activeElement, trapDialogFocus } from '../dialogFocus'
import type { EvidenceRef, Explanation, ExplanationClaim } from '../types'
import StatusBadge from './StatusBadge.vue'

const props = defineProps<{
  projectId: number
  publicationSequence: number
  targetKind: 'flow' | 'data_object'
  targetId: number
  explanation: Explanation
  evidence: EvidenceRef[]
}>()
const emit = defineEmits<{ evidence: [value: EvidenceRef] }>()
const router = useRouter()
const selected = ref<{ claim: ExplanationClaim; index: number } | null>(null)
const note = ref('')
const submitting = ref(false)
const error = ref('')
const recorded = ref<number | null>(null)
const duplicate = ref(false)
const noteInput = ref<HTMLTextAreaElement | null>(null)
const doneButton = ref<HTMLButtonElement | null>(null)
let opener: HTMLElement | null = null

const kindLabels: Record<ExplanationClaim['kind'], string> = {
  input: '输入', output: '输出', responsibility: '职责', condition: '条件',
  state: '状态', exception: '异常', issue: '问题',
}

function evidenceFor(claim: ExplanationClaim) {
  const ids = new Set(claim.evidence_ids)
  return props.evidence.filter((item) => ids.has(item.id))
}

function open(claim: ExplanationClaim, index: number) {
  opener = activeElement()
  selected.value = { claim, index }
  note.value = ''
  error.value = ''
  recorded.value = null
  duplicate.value = false
  void nextTick(() => noteInput.value?.focus())
}

function close() {
  if (submitting.value) return
  selected.value = null
  const target = opener
  opener = null
  void nextTick(() => target?.focus())
}

function openIssueList() {
  selected.value = null
  opener = null
  void router.push(`/projects/${props.projectId}/issues`)
}

async function submit() {
  if (!selected.value || submitting.value) return
  submitting.value = true
  error.value = ''
  try {
    const issue = await api.createInsightIssue(props.projectId, {
      publication_sequence: props.publicationSequence,
      target_kind: props.targetKind,
      target_id: props.targetId,
      claim_index: selected.value.index,
      ...(note.value.trim() ? { note: note.value.trim() } : {}),
    })
    recorded.value = issue.id
    void nextTick(() => doneButton.value?.focus())
  } catch (reason) {
    if (reason instanceof ApiError && reason.code === 'insight_issue_exists') {
      duplicate.value = true
      try {
        const existing = await api.insightIssues(props.projectId, {
          targetKind: props.targetKind,
          targetId: props.targetId,
          limit: 100,
        })
        recorded.value = existing.find((issue) => (
          issue.source_snapshot.claim_index === selected.value?.index
        ))?.id ?? null
      } catch {
        // The duplicate response is still actionable through the project issue list.
      }
      void nextTick(() => doneButton.value?.focus())
    } else {
      error.value = reason instanceof Error ? reason.message : '问题记录失败'
    }
  } finally {
    submitting.value = false
  }
}

onBeforeUnmount(() => opener?.focus())
</script>

<template>
  <section class="content-section insight-section">
    <div class="section-heading"><div><h2>说明与依据</h2><span>{{ explanation.claims.length }}</span></div></div>
    <p class="insight-summary">{{ explanation.summary }}</p>
    <div class="claim-list">
      <article v-for="(claim, index) in explanation.claims" :key="`${claim.kind}-${index}`" class="claim-row">
        <div class="claim-main">
          <div class="claim-meta"><strong>{{ kindLabels[claim.kind] }}</strong><StatusBadge :status="claim.support_level" /></div>
          <p>{{ claim.text }}</p>
          <div class="evidence-links" v-if="evidenceFor(claim).length">
            <button v-for="item in evidenceFor(claim)" :key="item.id" class="text-action" @click="emit('evidence', item)">
              <FileCode2 :size="14" />{{ item.label }}
            </button>
          </div>
        </div>
        <button class="icon-button flag-action" title="标记问题" :aria-label="`标记问题：${claim.text}`" @click="open(claim, index)">
          <Flag :size="16" />
        </button>
      </article>
    </div>
    <div class="limitation-band" v-if="explanation.limitations.length">
      <strong>限制</strong><ul><li v-for="item in explanation.limitations" :key="item">{{ item }}</li></ul>
    </div>
  </section>

  <div v-if="selected" class="modal-backdrop" @click.self="close" @keydown.esc.prevent.stop="close" @keydown="trapDialogFocus">
    <section class="modal" role="dialog" aria-modal="true" aria-labelledby="feedback-title">
      <header><h2 id="feedback-title">标记说明问题</h2><button type="button" class="icon-button" title="关闭" @click="close"><X :size="18" /></button></header>
      <blockquote>{{ selected.claim.text }}</blockquote>
      <template v-if="recorded || duplicate">
        <p class="success-text" role="status">{{ duplicate ? '这条说明已经被记录' : `已记录为问题 #${recorded}` }}</p>
        <footer><button type="button" class="button subtle" @click="openIssueList">查看问题列表</button><button ref="doneButton" type="button" class="button primary" @click="close">完成</button></footer>
      </template>
      <form v-else @submit.prevent="submit">
        <label for="feedback-note">补充说明（可选）</label>
        <textarea id="feedback-note" ref="noteInput" v-model="note" maxlength="4000" rows="5" placeholder="描述哪里不准确，或补充你掌握的上下文" />
        <p v-if="error" class="error-text" role="alert">{{ error }}</p>
        <footer><button type="button" class="button subtle" @click="close">取消</button><button class="button primary" :disabled="submitting">{{ submitting ? '提交中' : '记录问题' }}</button></footer>
      </form>
    </section>
  </div>
</template>
