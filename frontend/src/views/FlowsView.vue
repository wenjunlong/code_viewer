<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowRight, Workflow, AlertTriangle } from 'lucide-vue-next'
import { api } from '../api'
import { useAppState } from '../state'
import type { FlowSummary } from '../types'
import EmptyState from '../components/EmptyState.vue'
import StatusBadge from '../components/StatusBadge.vue'

const route = useRoute(); const router = useRouter(); const app = useAppState()
const projectId = computed(() => Number(route.params.projectId)); const items = ref<FlowSummary[]>([]); const limitation = ref(''); const loading = ref(true); const error = ref(''); const pageError = ref(''); const nextCursor = ref<string | null>(null)
let loadGeneration = 0
async function load(append = false) {
  const generation = ++loadGeneration; const requestedProject = projectId.value
  loading.value = true; if (append) pageError.value = ''; else error.value = ''
  try {
    const result = await api.flows(requestedProject, app.state.publicationSequence, append ? nextCursor.value ?? undefined : undefined)
    if (generation !== loadGeneration || requestedProject !== projectId.value) return
    if (!app.acceptPublication(result.publication_sequence)) return
    items.value = append ? [...items.value, ...result.data.items] : result.data.items; nextCursor.value = result.data.next_cursor; limitation.value = result.data.limitation || ''
  } catch (reason) {
    if (generation !== loadGeneration || requestedProject !== projectId.value) return
    app.handleReadError(reason); const message = reason instanceof Error ? reason.message : '流程读取失败'; if (append) pageError.value = message; else error.value = message
  } finally { if (generation === loadGeneration) loading.value = false }
}
watch(projectId, () => { items.value = []; nextCursor.value = null; pageError.value = ''; void load(false) }, { immediate: true })
</script>

<template>
  <main class="content-page">
    <div class="content-heading"><div><p class="eyebrow">入口与执行</p><h1>执行流程</h1></div></div>
    <div class="loading-line" v-if="loading && items.length === 0" /><p class="error-text" v-else-if="error" role="alert">{{ error }}</p>
    <div class="limitation-band" v-if="!loading && !error && limitation"><AlertTriangle :size="18" /><div><strong>流程范围受限</strong><p>{{ limitation }}</p></div></div>
    <EmptyState v-if="!loading && !error && items.length === 0" title="没有已识别的主要流程" />
    <div class="flow-list" v-if="!error && items.length"><button class="flow-row" v-for="item in items" :key="item.id" @click="router.push(`/projects/${projectId}/flows/${item.id}`)"><span class="flow-icon"><Workflow :size="18" /></span><div><strong>{{ item.title }}</strong><p>{{ item.summary || item.entry_kind }}</p></div><span class="entry-kind">{{ item.entry_kind }}</span><StatusBadge :status="item.understanding_status" /><ArrowRight :size="16" /></button></div>
    <p class="error-text" v-if="pageError" role="alert">{{ pageError }}</p>
    <div class="pagination-action" v-if="!loading && !error && nextCursor"><button class="button" @click="load(true)">加载更多流程</button></div>
  </main>
</template>
