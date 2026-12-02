<script setup lang="ts">
import { computed } from 'vue'
import { LoaderCircle, OctagonX, CircleCheck, X } from 'lucide-vue-next'
import { api } from '../api'
import { useAppState } from '../state'

const app = useAppState()
const job = computed(() => app.state.job)
const progress = computed(() => {
  const current = job.value?.progress.completed_units ?? 0
  const total = job.value?.progress.total_units
  return total ? Math.min(100, Math.round((current / total) * 100)) : undefined
})

async function cancel() {
  if (!job.value) return
  app.state.actionError = ''
  try {
    app.state.job = await api.cancelJob(job.value.id)
  } catch (reason) {
    app.state.actionError = reason instanceof Error ? reason.message : '取消分析失败'
  }
}
</script>

<template>
  <div v-if="job" class="job-banner" :class="`job-${job.status}`" role="status">
    <LoaderCircle v-if="job.status === 'queued' || job.status === 'running'" class="spin" :size="18" />
    <CircleCheck v-else-if="job.status === 'succeeded'" :size="18" />
    <OctagonX v-else :size="18" />
    <div class="job-copy">
      <strong>{{ job.status === 'queued' ? '等待分析' : job.status === 'running' ? '正在分析' : job.status === 'succeeded' ? '分析已发布' : '分析未完成' }}</strong>
      <span>{{ job.error?.message || job.progress.message || job.progress.stage }}</span>
      <small v-if="job.error?.failed_scope?.length">失败范围：{{ job.error.failed_scope.join('、') }}</small>
      <div class="progress-track" v-if="job.status === 'running'">
        <div class="progress-value" :class="{ indeterminate: progress === undefined }" :style="progress !== undefined ? { width: `${progress}%` } : undefined" />
      </div>
    </div>
    <button v-if="job.status === 'queued' || job.status === 'running'" class="icon-button" title="取消分析" @click="cancel"><X :size="17" /></button>
  </div>
</template>
