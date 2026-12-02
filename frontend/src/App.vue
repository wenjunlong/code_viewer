<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { RouterLink, RouterView } from 'vue-router'
import { Blocks, RefreshCw } from 'lucide-vue-next'
import { ApiError } from './api'
import { useAppState } from './state'

const app = useAppState()
const sessionStatus = ref<'loading' | 'ready' | 'error'>('loading')
const sessionError = ref('')

async function loadSession() {
  sessionStatus.value = 'loading'
  sessionError.value = ''
  try {
    await app.loadSession()
    sessionStatus.value = 'ready'
  } catch (reason) {
    if (reason instanceof ApiError && reason.status === 401) {
      const next = `${window.location.pathname}${window.location.search}`
      window.location.assign(`/auth/login?next=${encodeURIComponent(next)}`)
      return
    }
    sessionError.value = reason instanceof Error ? reason.message : '会话读取失败'
    sessionStatus.value = 'error'
  }
}

onMounted(loadSession)
</script>

<template>
  <div class="app-frame">
    <header class="global-header">
      <RouterLink class="brand" to="/projects" aria-label="A System 项目列表">
        <span class="brand-mark"><Blocks :size="18" /></span>
        <span>A System</span>
      </RouterLink>
      <div class="user-summary" v-if="app.state.user">
        <span>{{ app.state.user.display_name }}</span>
        <span class="role-label">{{ app.state.user.role === 'admin' ? '管理员' : '读者' }}</span>
      </div>
    </header>
    <div class="version-alert" v-if="app.state.versionChanged" role="status">
      <span>分析结果已有新版本</span>
      <button class="button subtle small" @click="app.refreshVersion">
        <RefreshCw :size="15" />刷新
      </button>
    </div>
    <main v-if="sessionStatus === 'error'" class="page session-error">
      <div class="error-text" role="alert">{{ sessionError }}</div>
      <button class="button" @click="loadSession"><RefreshCw :size="15" />重试</button>
    </main>
    <main v-else-if="sessionStatus === 'loading'" class="page" aria-busy="true">
      <div class="loading-line" />
    </main>
    <RouterView v-else />
  </div>
</template>
