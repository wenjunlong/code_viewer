<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import { X, FileCode2 } from 'lucide-vue-next'
import { api } from '../api'
import { useAppState } from '../state'
import type { EvidenceRef, Evidence } from '../types'
import { activeElement, trapDialogFocus } from '../dialogFocus'

const props = defineProps<{
  projectId: number
  evidence: EvidenceRef | null
  publicationSequence?: number
}>()
const emit = defineEmits<{ close: [] }>()
const app = useAppState()
const item = ref<Evidence | null>(null)
const error = ref('')
const closeButton = ref<HTMLButtonElement | null>(null)
let loadGeneration = 0
let evidenceTrigger: HTMLElement | null = null

async function close() {
  emit('close')
  await nextTick()
  if (evidenceTrigger && document.contains(evidenceTrigger)) evidenceTrigger.focus()
}

watch(
  () => [props.projectId, props.evidence?.id, props.publicationSequence] as const,
  async ([requestedProject, requestedEvidence, requestedSequence]) => {
    const generation = ++loadGeneration
    item.value = null
    error.value = ''
    const sequence = requestedSequence ?? app.state.publicationSequence
    if (!requestedEvidence || !sequence) return
    evidenceTrigger = activeElement()
    await nextTick()
    if (generation !== loadGeneration) return
    closeButton.value?.focus()
    try {
      const result = await api.evidence(requestedProject, requestedEvidence, sequence)
      if (generation !== loadGeneration || requestedProject !== props.projectId || requestedEvidence !== props.evidence?.id) return
      item.value = result
    } catch (reason) {
      if (generation !== loadGeneration || requestedProject !== props.projectId || requestedEvidence !== props.evidence?.id) return
      app.handleReadError(reason)
      error.value = reason instanceof Error ? reason.message : '证据读取失败'
    }
  },
  { immediate: true },
)
</script>

<template>
  <div class="drawer-backdrop" v-if="evidence" @click.self="close" @keydown.esc="close" @keydown="trapDialogFocus">
    <aside class="evidence-drawer" role="dialog" aria-modal="true" aria-label="证据详情">
      <header>
        <div><FileCode2 :size="18" /><strong>{{ evidence.label }}</strong></div>
        <button ref="closeButton" class="icon-button" title="关闭" @click="close"><X :size="18" /></button>
      </header>
      <div class="drawer-body">
        <p class="error-text" v-if="error" role="alert">{{ error }}</p>
        <div class="loading-line" v-else-if="!item" />
        <template v-else>
          <dl class="locator-list">
            <template v-for="(value, key) in item.locator" :key="key">
              <dt>{{ key }}</dt><dd>{{ value }}</dd>
            </template>
          </dl>
          <pre><code>{{ item.content }}</code></pre>
          <p class="muted" v-if="item.truncated">内容已按安全长度截断</p>
        </template>
      </div>
    </aside>
  </div>
</template>
