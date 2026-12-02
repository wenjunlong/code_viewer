<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Search, Database, ArrowRight, AlertTriangle } from 'lucide-vue-next'
import { api } from '../api'
import { useAppState } from '../state'
import type { DataObjectSummary } from '../types'
import EmptyState from '../components/EmptyState.vue'
import StatusBadge from '../components/StatusBadge.vue'

const route = useRoute(); const router = useRouter(); const app = useAppState()
const projectId = computed(() => Number(route.params.projectId)); const query = ref('')
const appliedQuery = ref(''); const items = ref<DataObjectSummary[]>([]); const limitation = ref(''); const loading = ref(true); const error = ref(''); const pageError = ref('')
const nextCursor = ref<string | null>(null)
let loadGeneration = 0

async function load(append = false) {
  const generation = ++loadGeneration
  const requestedProject = projectId.value
  if (!append) appliedQuery.value = query.value.trim()
  loading.value = true
  if (append) pageError.value = ''; else error.value = ''
  try {
    const result = await api.dataObjects(requestedProject, app.state.publicationSequence, appliedQuery.value, append ? nextCursor.value ?? undefined : undefined)
    if (generation !== loadGeneration || requestedProject !== projectId.value) return
    if (!app.acceptPublication(result.publication_sequence)) return
    items.value = append ? [...items.value, ...result.data.items] : result.data.items
    nextCursor.value = result.data.next_cursor; limitation.value = result.data.limitation || ''
  }
  catch (reason) {
    if (generation !== loadGeneration || requestedProject !== projectId.value) return
    app.handleReadError(reason)
    const message = reason instanceof Error ? reason.message : '数据对象读取失败'
    if (append) pageError.value = message; else error.value = message
  }
  finally { if (generation === loadGeneration) loading.value = false }
}
watch(projectId, () => { items.value = []; nextCursor.value = null; pageError.value = ''; void load(false) }, { immediate: true })
</script>

<template>
  <main class="content-page">
    <div class="content-heading"><div><p class="eyebrow">结构与使用</p><h1>数据设计</h1></div><form class="search-box" @submit.prevent="load(false)"><Search :size="16" /><input v-model="query" aria-label="搜索数据对象" placeholder="搜索表或视图" /></form></div>
    <div class="loading-line" v-if="loading && items.length === 0" />
    <p class="error-text" v-else-if="error" role="alert">{{ error }}</p>
    <div class="limitation-band" v-if="!loading && !error && limitation"><AlertTriangle :size="18" /><div><strong>数据范围受限</strong><p>{{ limitation }}</p></div></div>
    <EmptyState v-if="!loading && !error && items.length === 0" title="没有可显示的数据对象" />
    <div class="data-table-wrap" v-if="!error && items.length"><table><thead><tr><th>对象</th><th>类型</th><th>结构</th><th>说明</th><th></th></tr></thead><tbody><tr v-for="item in items" :key="item.id"><td><button class="table-link" @click="router.push(`/projects/${projectId}/data/${item.id}`)"><Database :size="16" /><strong>{{ item.qualified_name }}</strong></button><small>{{ item.summary }}</small></td><td>{{ item.kind }}</td><td><StatusBadge :status="item.definition_status" /></td><td><StatusBadge :status="item.understanding_status" /></td><td><ArrowRight :size="16" /></td></tr></tbody></table></div>
    <p class="error-text" v-if="pageError" role="alert">{{ pageError }}</p>
    <div class="pagination-action" v-if="!loading && !error && nextCursor"><button class="button" @click="load(true)">加载更多数据对象</button></div>
  </main>
</template>
