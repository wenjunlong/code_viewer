<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import { Database, FolderGit2, Plus, PlugZap, RefreshCw, Server, X } from 'lucide-vue-next'
import { useRoute } from 'vue-router'
import { api } from '../api'
import { useAppState } from '../state'
import { activeElement, trapDialogFocus } from '../dialogFocus'
import type { WorkerHeartbeat } from '../types'

const route = useRoute(); const app = useAppState(); const projectId = computed(() => Number(route.params.projectId))
const modal = ref<'repository' | 'database' | null>(null); const saving = ref(false); const error = ref('')
const testingConnection = ref<number | null>(null); const connectionMessage = ref('')
const bindingRepositoryId = ref<number | null>(null)
const workers = ref<WorkerHeartbeat[]>([]); const loadingWorkers = ref(false)
const repositoryNameInput = ref<HTMLInputElement | null>(null)
const databaseNameInput = ref<HTMLInputElement | null>(null)
let modalTrigger: HTMLElement | null = null
const repository = ref({ name: '', local_path: '', include_globs: ['**/*'], exclude_globs: ['**/target/**', '**/.git/**'] })
const database = ref({ name: '', host: '127.0.0.1', port: 5432, database_name: '', environment: 'development', credential_ref: '', allowed_schemas: 'public' })
async function openModal(kind: 'repository' | 'database') {
  modalTrigger = activeElement(); error.value = ''; modal.value = kind
  await nextTick()
  if (kind === 'repository') repositoryNameInput.value?.focus()
  else databaseNameInput.value?.focus()
}
async function closeModal() { modal.value = null; await nextTick(); if (modalTrigger && document.contains(modalTrigger)) modalTrigger.focus() }
async function saveRepository() { saving.value = true; error.value = ''; try { await api.createRepository(projectId.value, repository.value); await closeModal(); await app.loadProject(projectId.value) } catch (reason) { error.value = reason instanceof Error ? reason.message : '仓库保存失败' } finally { saving.value = false } }
async function saveDatabase() { saving.value = true; error.value = ''; try { await api.createDatabase(projectId.value, { ...database.value, allowed_schemas: database.value.allowed_schemas.split(',').map(v => v.trim()).filter(Boolean) }); await closeModal(); await app.loadProject(projectId.value) } catch (reason) { error.value = reason instanceof Error ? reason.message : '连接保存失败' } finally { saving.value = false } }
async function testDatabase(connectionId: number) {
  testingConnection.value = connectionId; connectionMessage.value = ''; error.value = ''
  try {
    const result = await api.testDatabase(projectId.value, connectionId)
    const incompleteScopes = result.scopes.filter(scope => !scope.visible || !scope.complete)
    connectionMessage.value = result.authenticated
      ? incompleteScopes.length
        ? `连接成功，但 ${incompleteScopes.length} 个 Schema 的结构范围不完整`
        : '连接成功，结构范围可读取'
      : result.reachable ? '连接可达，但认证未通过' : '数据库不可达'
  } catch (reason) { error.value = reason instanceof Error ? reason.message : '连接测试失败' }
  finally { testingConnection.value = null }
}
async function bindRepository(repositoryId: number, rawValue: string) {
  const item = app.state.project?.repositories.find(repository => repository.id === repositoryId)
  if (!item) return
  bindingRepositoryId.value = repositoryId; error.value = ''
  try {
    await api.updateRepositoryBinding(projectId.value, item, rawValue ? Number(rawValue) : null)
    await app.loadProject(projectId.value)
  } catch (reason) { error.value = reason instanceof Error ? reason.message : '数据源绑定失败' }
  finally { bindingRepositoryId.value = null }
}
async function loadWorkers() {
  loadingWorkers.value = true; error.value = ''
  try { workers.value = await api.workers() }
  catch (reason) { error.value = reason instanceof Error ? reason.message : 'Worker 状态加载失败' }
  finally { loadingWorkers.value = false }
}
function formatHeartbeat(value: string) { return new Date(value).toLocaleString('zh-CN') }
onMounted(loadWorkers)
</script>

<template>
  <main class="content-page"><div class="content-heading"><div><p class="eyebrow">输入与范围</p><h1>项目设置</h1></div></div><p class="error-text" v-if="error" role="alert">{{ error }}</p>
    <section class="settings-section"><div class="section-heading"><div><FolderGit2 :size="18" /><h2>源码仓库</h2></div><button v-if="app.isAdmin.value" class="button" @click="openModal('repository')"><Plus :size="16" />添加仓库</button></div><div class="config-list"><div class="repository-config" v-for="item in app.state.project?.repositories" :key="item.id"><span class="config-icon"><FolderGit2 :size="17" /></span><div><strong>{{ item.name }}</strong><code>{{ item.local_path }}</code></div><label class="binding-select"><span>数据库连接</span><select :value="item.database_connection_id ?? ''" :disabled="!app.isAdmin.value || bindingRepositoryId === item.id" @change="bindRepository(item.id, ($event.target as HTMLSelectElement).value)"><option value="">不绑定</option><option v-for="connection in app.state.project?.database_connections" :key="connection.id" :value="connection.id">{{ connection.name }} · {{ connection.environment }}</option></select></label><span :class="item.enabled ? 'enabled-dot' : 'disabled-dot'">{{ bindingRepositoryId === item.id ? '保存中' : item.enabled ? '已启用' : '已停用' }}</span></div><p class="muted" v-if="!app.state.project?.repositories.length">尚未配置源码仓库</p></div></section>
    <section class="settings-section"><div class="section-heading"><div><Database :size="18" /><h2>数据库结构</h2></div><button v-if="app.isAdmin.value" class="button" @click="openModal('database')"><Plus :size="16" />添加连接</button></div><div class="config-list"><div class="database-config" v-for="item in app.state.project?.database_connections" :key="item.id"><span class="config-icon"><Database :size="17" /></span><div><strong>{{ item.name }} · {{ item.environment }}</strong><code>{{ item.host }}:{{ item.port }}/{{ item.database_name }}</code></div><button v-if="app.isAdmin.value" class="button subtle small" :disabled="testingConnection === item.id" @click="testDatabase(item.id)"><PlugZap :size="15" />{{ testingConnection === item.id ? '测试中' : '测试' }}</button></div><p class="muted" v-if="connectionMessage" role="status">{{ connectionMessage }}</p><p class="muted" v-if="!app.state.project?.database_connections.length">未配置数据库时仍可分析代码</p></div></section>
    <section class="settings-section"><div class="section-heading"><div><Server :size="18" /><h2>Worker 状态</h2><span>{{ workers.length }}</span></div><button class="icon-button" title="刷新 Worker 状态" aria-label="刷新 Worker 状态" :disabled="loadingWorkers" @click="loadWorkers"><RefreshCw :size="17" :class="{ spin: loadingWorkers }" /></button></div><div class="config-list"><div class="worker-config" v-for="worker in workers" :key="worker.worker_id"><span class="config-icon"><Server :size="17" /></span><div><strong>{{ worker.worker_id }}</strong><code>版本 {{ worker.version }} · 最后心跳 {{ formatHeartbeat(worker.last_heartbeat) }}</code></div><span>{{ worker.current_job_id ? `任务 #${worker.current_job_id}` : '空闲' }}</span><span :class="worker.stale ? 'disabled-dot' : 'enabled-dot'">{{ worker.stale ? '失联' : '健康' }}</span></div><p class="muted" v-if="!loadingWorkers && workers.length === 0">尚无 Worker 心跳</p></div></section>

    <div class="modal-backdrop" v-if="modal" @click.self="closeModal" @keydown.esc="closeModal" @keydown="trapDialogFocus"><form class="modal wide" v-if="modal === 'repository'" role="dialog" aria-modal="true" aria-label="添加源码仓库" @submit.prevent="saveRepository"><header><h2>添加源码仓库</h2><button type="button" class="icon-button" title="关闭" @click="closeModal"><X :size="18" /></button></header><p class="error-text" v-if="error" role="alert">{{ error }}</p><label>名称<input ref="repositoryNameInput" v-model="repository.name" required /></label><label>服务端本地路径<input v-model="repository.local_path" required /></label><footer><button type="button" class="button" @click="closeModal">取消</button><button class="button primary" :disabled="saving">{{ saving ? '保存中' : '保存' }}</button></footer></form>
      <form class="modal wide" v-else role="dialog" aria-modal="true" aria-label="添加 PostgreSQL" @submit.prevent="saveDatabase"><header><h2>添加 PostgreSQL</h2><button type="button" class="icon-button" title="关闭" @click="closeModal"><X :size="18" /></button></header><p class="error-text" v-if="error" role="alert">{{ error }}</p><div class="form-grid"><label>名称<input ref="databaseNameInput" v-model="database.name" required /></label><label>环境<input v-model="database.environment" required /></label><label class="span-2">主机<input v-model="database.host" required /></label><label>端口<input v-model.number="database.port" type="number" min="1" max="65535" required /></label><label>数据库<input v-model="database.database_name" required /></label><label class="span-2">凭据引用<input v-model="database.credential_ref" required /></label><label class="span-2">Schema（逗号分隔）<input v-model="database.allowed_schemas" required /></label></div><footer><button type="button" class="button" @click="closeModal">取消</button><button class="button primary" :disabled="saving">{{ saving ? '保存中' : '保存' }}</button></footer></form></div>
  </main>
</template>
