import { computed, reactive } from 'vue'
import { api, ApiError } from './api'
import type { Job, ProjectDetail, SessionUser } from './types'

const state = reactive<{
  user: SessionUser | null
  project: ProjectDetail | null
  publicationSequence: number | undefined
  job: Job | null
  startingAnalysis: boolean
  generatingTarget: string | null
  actionError: string
  versionChanged: boolean
}>({
  user: null,
  project: null,
  publicationSequence: undefined,
  job: null,
  startingAnalysis: false,
  generatingTarget: null,
  actionError: '',
  versionChanged: false,
})

let pollTimer: number | undefined
let pollGeneration = 0
let projectLoadGeneration = 0
let activeProjectId: number | null = null

export function useAppState() {
  async function loadSession() {
    state.user = await api.session()
  }

  function prepareProject(id: number) {
    if (activeProjectId === id) return
    activeProjectId = id
    projectLoadGeneration += 1
    if (pollTimer) window.clearTimeout(pollTimer)
    pollGeneration += 1
    state.project = null
    state.publicationSequence = undefined
    state.job = null
    state.generatingTarget = null
    state.actionError = ''
    state.versionChanged = false
  }

  async function loadProject(id: number) {
    prepareProject(id)
    const loadGeneration = ++projectLoadGeneration
    const project = await api.project(id)
    if (loadGeneration !== projectLoadGeneration || activeProjectId !== id) return
    state.project = project
    const current = project.current_publication
    if (current?.sequence !== undefined) acceptPublication(current.sequence)
    const activeJob = project.analysis_status
    if (
      activeJob
      && activeJob.status !== 'succeeded'
      && state.job?.id !== activeJob.id
    ) watchJob(activeJob.id)
  }

  function acceptPublication(sequence: number): boolean {
    if (state.publicationSequence !== undefined && state.publicationSequence !== sequence) {
      state.versionChanged = true
      return false
    }
    state.publicationSequence = sequence
    return true
  }

  function handleReadError(error: unknown) {
    if (error instanceof ApiError && error.code === 'publication_changed') state.versionChanged = true
  }

  async function startAnalysis() {
    if (!state.project || state.startingAnalysis) return
    state.startingAnalysis = true
    state.actionError = ''
    try {
      state.job = await api.startAnalysis(state.project.id)
      watchJob(state.job.id)
    } catch (reason) {
      state.actionError = reason instanceof Error ? reason.message : '分析启动失败'
    } finally {
      state.startingAnalysis = false
    }
  }

  async function generateDetail(targetKind: 'flow' | 'data_object', targetId: number) {
    if (!state.project || !state.publicationSequence) return
    const target = `${targetKind}:${targetId}`
    if (
      state.generatingTarget === target
      || state.job?.status === 'queued'
      || state.job?.status === 'running'
    ) return
    state.generatingTarget = target
    state.actionError = ''
    try {
      state.job = await api.generateDetail(
        state.project.id,
        targetKind,
        targetId,
        state.publicationSequence,
      )
      watchJob(state.job.id, target)
    } catch (reason) {
      if (state.generatingTarget === target) state.generatingTarget = null
      state.actionError = reason instanceof Error ? reason.message : '说明生成失败'
    }
  }

  function watchJob(id: number, generatingTarget?: string) {
    if (pollTimer) window.clearTimeout(pollTimer)
    const generation = ++pollGeneration
    let retries = 0
    let pollError = ''
    const schedule = (delay: number) => {
      if (generation === pollGeneration) pollTimer = window.setTimeout(tick, delay)
    }
    async function tick() {
      if (generation !== pollGeneration) return
      try {
        const job = await api.job(id)
        if (generation !== pollGeneration) return
        state.job = job
        if (pollError && state.actionError === pollError) state.actionError = ''
        pollError = ''
        retries = 0
        if (state.job.status === 'queued' || state.job.status === 'running') {
          schedule(1200)
        } else {
          if (generatingTarget && state.generatingTarget === generatingTarget) {
            state.generatingTarget = null
          }
          if (state.job.status === 'succeeded' && state.project) {
            await loadProject(state.project.id)
            window.location.reload()
          }
        }
      } catch (reason) {
        if (generation !== pollGeneration) return
        pollError = reason instanceof Error ? reason.message : '任务状态读取失败'
        state.actionError = pollError
        if (retries < 5) {
          retries += 1
          schedule(Math.min(1200 * 2 ** (retries - 1), 10_000))
        }
      }
    }
    void tick()
  }

  async function refreshVersion() {
    if (!state.project) return
    state.actionError = ''
    try {
      await loadProject(state.project.id)
      state.versionChanged = false
      window.location.reload()
    } catch (reason) {
      state.actionError = reason instanceof Error ? reason.message : '版本刷新失败'
    }
  }

  function clearActionError() {
    state.actionError = ''
  }

  function isGeneratingDetail(targetKind: 'flow' | 'data_object', targetId: number) {
    const target = `${targetKind}:${targetId}`
    return state.generatingTarget === target
      || state.job?.status === 'queued'
      || state.job?.status === 'running'
  }

  return {
    state,
    isAdmin: computed(() => state.user?.role === 'admin'),
    loadSession,
    prepareProject,
    loadProject,
    acceptPublication,
    handleReadError,
    startAnalysis,
    generateDetail,
    isGeneratingDetail,
    watchJob,
    refreshVersion,
    clearActionError,
  }
}
