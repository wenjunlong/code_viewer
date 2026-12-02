<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink, RouterView, useRoute } from 'vue-router'
import { LayoutDashboard, Database, Workflow, History, SearchCode, MessageSquareWarning, Settings, Play, ChevronLeft } from 'lucide-vue-next'
import { useAppState } from '../state'
import JobBanner from '../components/JobBanner.vue'

const route = useRoute()
const app = useAppState()
const projectId = computed(() => Number(route.params.projectId))
const loadError = ref('')

async function load() {
  if (!projectId.value) return
  loadError.value = ''
  try { await app.loadProject(projectId.value) }
  catch (reason) { loadError.value = reason instanceof Error ? reason.message : '项目读取失败' }
}
watch(projectId, (id) => {
  app.prepareProject(id)
  void load()
}, { immediate: true, flush: 'sync' })
</script>

<template>
  <div class="project-shell" v-if="app.state.project">
    <aside class="project-sidebar">
      <RouterLink class="back-link" to="/projects"><ChevronLeft :size="16" />项目</RouterLink>
      <div class="project-title"><strong>{{ app.state.project.name }}</strong><span>{{ app.state.project.slug }}</span></div>
      <nav aria-label="项目导航">
        <RouterLink :to="`/projects/${projectId}/overview`"><LayoutDashboard :size="17" />总览</RouterLink>
        <RouterLink :to="`/projects/${projectId}/data`"><Database :size="17" />数据设计</RouterLink>
        <RouterLink :to="`/projects/${projectId}/flows`"><Workflow :size="17" />执行流程</RouterLink>
        <RouterLink :to="`/projects/${projectId}/changes`"><History :size="17" />变化记录</RouterLink>
        <RouterLink :to="`/projects/${projectId}/investigations`"><SearchCode :size="17" />调查</RouterLink>
        <RouterLink :to="`/projects/${projectId}/issues`"><MessageSquareWarning :size="17" />说明问题</RouterLink>
        <RouterLink v-if="app.isAdmin.value" :to="`/projects/${projectId}/settings`"><Settings :size="17" />设置</RouterLink>
      </nav>
      <button
        v-if="app.isAdmin.value"
        class="button primary analyze-button"
        :disabled="app.state.startingAnalysis || app.state.job?.status === 'queued' || app.state.job?.status === 'running'"
        @click="app.startAnalysis"
      ><Play :size="16" />{{ app.state.startingAnalysis ? '启动中' : '开始分析' }}</button>
    </aside>
    <section class="project-content">
      <div class="publication-bar">
        <span v-if="app.state.publicationSequence">发布版本 {{ app.state.publicationSequence }}</span>
        <span v-else>尚无发布结果</span>
      </div>
      <JobBanner />
      <div v-if="app.state.actionError" class="action-error" role="alert">
        <span>{{ app.state.actionError }}</span>
        <button class="button subtle small" @click="app.clearActionError">关闭</button>
      </div>
      <RouterView />
    </section>
  </div>
  <main class="page" v-else>
    <p v-if="loadError" class="error-text" role="alert">{{ loadError }}</p>
    <div v-else class="loading-line" />
  </main>
</template>
