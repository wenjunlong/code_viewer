<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowRight, Database, Workflow, AlertTriangle } from 'lucide-vue-next'
import { api, ApiError } from '../api'
import { useAppState } from '../state'
import type { Overview } from '../types'
import EmptyState from '../components/EmptyState.vue'
import StatusBadge from '../components/StatusBadge.vue'

const route = useRoute(); const router = useRouter(); const app = useAppState()
const projectId = computed(() => Number(route.params.projectId))
const overview = ref<Overview | null>(null); const error = ref(''); const loading = ref(true)
let loadGeneration = 0

async function load() {
  const generation = ++loadGeneration; const requestedProject = projectId.value
  overview.value = null; error.value = ''; loading.value = true
  try {
    const result = await api.overview(requestedProject, app.state.publicationSequence)
    if (generation !== loadGeneration || requestedProject !== projectId.value) return
    if (app.acceptPublication(result.publication_sequence)) overview.value = result.data
  } catch (reason) {
    if (generation !== loadGeneration || requestedProject !== projectId.value) return
    app.handleReadError(reason)
    if (!(reason instanceof ApiError && reason.status === 404 && reason.code === 'not_published')) error.value = reason instanceof Error ? reason.message : '总览读取失败'
  } finally { if (generation === loadGeneration) loading.value = false }
}
watch(projectId, load, { immediate: true })
</script>

<template>
  <main class="content-page">
    <div class="content-heading"><div><p class="eyebrow">系统视图</p><h1>总览</h1></div><StatusBadge v-if="overview?.analysis_status" :status="overview.analysis_status" /></div>
    <div class="loading-line" v-if="loading" />
    <p class="error-text" v-else-if="error" role="alert">{{ error }}</p>
    <EmptyState v-else-if="!overview" title="尚无分析结果" detail="完成首次分析后，总览会显示核心数据和主要流程。" />
    <template v-else>
      <p class="overview-summary">{{ overview.summary }}</p>
      <section class="content-section" v-if="overview.capabilities.length">
        <div class="section-heading"><div><h2>分析能力</h2></div></div>
        <div class="capability-list">
          <div v-for="capability in overview.capabilities" :key="capability.key">
            <strong>{{ capability.title }}</strong>
            <StatusBadge :status="capability.summary" />
          </div>
        </div>
      </section>
      <section class="content-section">
        <div class="section-heading"><div><Database :size="18" /><h2>核心数据</h2></div><button class="text-action" @click="router.push(`/projects/${projectId}/data`)">查看全部<ArrowRight :size="15" /></button></div>
        <div class="summary-list">
          <button v-for="item in overview.core_data_objects" :key="item.id" class="summary-row" @click="router.push(`/projects/${projectId}/data/${item.id}`)">
            <div><strong>{{ item.qualified_name }}</strong><p>{{ item.summary || '尚未生成说明' }}</p></div><StatusBadge :status="item.understanding_status" /><ArrowRight :size="16" />
          </button>
        </div>
      </section>
      <section class="content-section">
        <div class="section-heading"><div><Workflow :size="18" /><h2>主要流程</h2></div><button class="text-action" @click="router.push(`/projects/${projectId}/flows`)">查看全部<ArrowRight :size="15" /></button></div>
        <div class="summary-list">
          <button v-for="item in overview.main_flows" :key="item.id" class="summary-row" @click="router.push(`/projects/${projectId}/flows/${item.id}`)">
            <div><strong>{{ item.title }}</strong><p>{{ item.summary || item.entry_kind }}</p></div><StatusBadge :status="item.understanding_status" /><ArrowRight :size="16" />
          </button>
        </div>
      </section>
      <section class="limitation-band" v-if="overview.limitations.length"><AlertTriangle :size="18" /><div><strong>当前边界</strong><ul><li v-for="item in overview.limitations" :key="item">{{ item }}</li></ul></div></section>
    </template>
  </main>
</template>
