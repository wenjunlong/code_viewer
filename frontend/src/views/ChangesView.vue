<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Plus, Pencil, Trash2, RefreshCw, ShieldAlert } from 'lucide-vue-next'
import { api } from '../api'
import { useAppState } from '../state'
import type { ChangeSummary } from '../types'
import EmptyState from '../components/EmptyState.vue'

const route = useRoute(); const app = useAppState(); const projectId = computed(() => Number(route.params.projectId))
const changes = ref<ChangeSummary | null>(null); const loading = ref(true); const error = ref('')
const icons = { added: Plus, changed: Pencil, removed: Trash2, invalidated: ShieldAlert, regenerated: RefreshCw }
const labels = { added: '新增', changed: '变更', removed: '移除', invalidated: '已失效', regenerated: '已重建' }
let loadGeneration = 0
async function load() {
  const generation = ++loadGeneration; const requestedProject = projectId.value
  changes.value = null; error.value = ''; loading.value = true
  try {
    const result = await api.changes(requestedProject, app.state.publicationSequence)
    if (generation !== loadGeneration || requestedProject !== projectId.value) return
    if (app.acceptPublication(result.publication_sequence)) changes.value = result.data
  } catch (reason) {
    if (generation !== loadGeneration || requestedProject !== projectId.value) return
    app.handleReadError(reason); error.value = reason instanceof Error ? reason.message : '变化记录读取失败'
  } finally { if (generation === loadGeneration) loading.value = false }
}
watch(projectId, load, { immediate: true })
</script>

<template>
  <main class="content-page"><div class="content-heading"><div><p class="eyebrow">发布对比</p><h1>变化记录</h1></div><span class="base-version" v-if="changes?.base_publication_sequence">相对版本 {{ changes.base_publication_sequence }}</span></div><div class="loading-line" v-if="loading" /><p class="error-text" v-else-if="error" role="alert">{{ error }}</p><EmptyState v-else-if="!changes || changes.items.length === 0" title="本次发布没有变化记录" /><ol v-else class="change-list"><li v-for="(item, index) in changes.items" :key="index"><span class="change-icon" :class="`change-${item.change_kind}`"><component :is="icons[item.change_kind]" :size="16" /></span><div><strong>{{ item.target_kind }}</strong><p>{{ item.description }}</p></div><span>{{ labels[item.change_kind] }}</span></li></ol></main>
</template>
