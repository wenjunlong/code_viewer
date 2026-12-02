<script setup lang="ts">
import { nextTick, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { Plus, ArrowRight, FolderKanban, X } from 'lucide-vue-next'
import { api } from '../api'
import { useAppState } from '../state'
import type { Project } from '../types'
import EmptyState from '../components/EmptyState.vue'
import { activeElement, trapDialogFocus } from '../dialogFocus'

const router = useRouter()
const app = useAppState()
const projects = ref<Project[]>([])
const nextCursor = ref<string | null>(null)
const loading = ref(true)
const error = ref('')
const pageError = ref('')
const showCreate = ref(false)
const projectNameInput = ref<HTMLInputElement | null>(null)
let createTrigger: HTMLElement | null = null
const saving = ref(false)
const form = ref({ name: '', slug: '', default_view: 'data' as 'data' | 'flow' })

async function openCreate() {
  createTrigger = activeElement()
  showCreate.value = true
  await nextTick()
  projectNameInput.value?.focus()
}

async function closeCreate() {
  showCreate.value = false
  await nextTick()
  if (createTrigger && document.contains(createTrigger)) createTrigger.focus()
}

async function load(append = false) {
  loading.value = true
  if (append) pageError.value = ''; else error.value = ''
  try {
    const result = await api.projects(append ? nextCursor.value ?? undefined : undefined)
    projects.value = append ? [...projects.value, ...result.items] : result.items
    nextCursor.value = result.next_cursor
  }
  catch (reason) { const message = reason instanceof Error ? reason.message : '项目读取失败'; if (append) pageError.value = message; else error.value = message }
  finally { loading.value = false }
}

function slugFromName() {
  if (!form.value.slug) form.value.slug = form.value.name.toLowerCase().trim().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 63)
}

function projectStatus(project: Project): string {
  if (project.analysis_status?.status === 'queued') return '等待分析'
  if (project.analysis_status?.status === 'running') return '正在分析'
  if (project.analysis_status?.status === 'failed') return '分析失败'
  if (project.analysis_status?.status === 'cancelled') return '分析已取消'
  return project.current_publication || project.current_publication_id ? '已有分析结果' : '尚未分析'
}

function openProject(project: Project) {
  const defaultPath = project.default_view === 'flow' ? 'flows' : 'data'
  void router.push(`/projects/${project.id}/${defaultPath}`)
}

async function create() {
  saving.value = true
  error.value = ''
  try {
    const project = await api.createProject(form.value)
    await router.push(`/projects/${project.id}/settings`)
  } catch (reason) { error.value = reason instanceof Error ? reason.message : '项目创建失败' }
  finally { saving.value = false }
}

onMounted(load)
</script>

<template>
  <main class="page projects-page">
    <div class="page-heading">
      <div><p class="eyebrow">工作区</p><h1>项目</h1></div>
      <button v-if="app.isAdmin.value" class="button primary" @click="openCreate"><Plus :size="17" />新建项目</button>
    </div>
    <p class="error-text" v-if="pageError" role="alert">{{ pageError }}</p>
    <p class="error-text" v-if="error" role="alert">{{ error }}</p>
    <div class="loading-line" v-if="loading && projects.length === 0" />
    <EmptyState v-if="!loading && projects.length === 0" title="还没有项目" />
    <div v-if="projects.length" class="project-list">
      <button v-for="project in projects" :key="project.id" class="project-row" @click="openProject(project)">
        <span class="project-icon"><FolderKanban :size="20" /></span>
        <span class="project-copy"><strong>{{ project.name }}</strong><span>{{ project.slug }}</span></span>
        <span class="project-meta">{{ projectStatus(project) }}</span>
        <ArrowRight :size="17" />
      </button>
    </div>
    <div class="pagination-action" v-if="!loading && nextCursor"><button class="button" @click="load(true)">加载更多项目</button></div>

    <div class="modal-backdrop" v-if="showCreate" @click.self="closeCreate" @keydown.esc="closeCreate" @keydown="trapDialogFocus">
      <form class="modal" role="dialog" aria-modal="true" aria-label="新建项目" @submit.prevent="create">
        <header><h2>新建项目</h2><button type="button" class="icon-button" title="关闭" @click="closeCreate"><X :size="18" /></button></header>
        <p class="error-text" v-if="error" role="alert">{{ error }}</p>
        <label>项目名称<input ref="projectNameInput" v-model="form.name" required maxlength="200" @blur="slugFromName" /></label>
        <label>项目标识<input v-model="form.slug" required pattern="[a-z0-9][a-z0-9-]{1,62}" /></label>
        <fieldset><legend>默认入口</legend><div class="segmented"><label><input v-model="form.default_view" type="radio" value="data" /><span>数据设计</span></label><label><input v-model="form.default_view" type="radio" value="flow" /><span>执行流程</span></label></div></fieldset>
        <footer><button type="button" class="button" @click="closeCreate">取消</button><button class="button primary" :disabled="saving">{{ saving ? '创建中' : '创建' }}</button></footer>
      </form>
    </div>
  </main>
</template>
