<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import { Close, Refresh } from '@element-plus/icons-vue'
import { useRouter } from 'vue-router'

import type { ScheduledTask } from '@/api/types'
import { useChatStore } from '@/stores/chat'
import { useTasksStore } from '@/stores/tasks'

const visible = defineModel<boolean>({ required: true })
const router = useRouter()
const store = useTasksStore()
const chatStore = useChatStore()

type FilterKey = 'all' | 'active' | 'failed' | 'done'
type TaskState = 'running' | 'failed' | 'success' | 'idle'

const filter = ref<FilterKey>('all')
const loading = ref(false)
const refreshing = ref(false)
const error = ref('')
let loadSeq = 0
let pollTimer: number | undefined

async function refresh(options: { silent?: boolean } = {}): Promise<void> {
  const seq = ++loadSeq
  if (!options.silent) {
    loading.value = true
    refreshing.value = true
  }
  const ok = await store.refreshQuiet()
  if (seq !== loadSeq) return
  error.value = ok ? '' : '刷新失败，显示的是上次状态'
  loading.value = false
  refreshing.value = false
}

function stopPolling(): void {
  if (pollTimer) {
    window.clearInterval(pollTimer)
    pollTimer = undefined
  }
}

function startPolling(): void {
  stopPolling()
  pollTimer = window.setInterval(() => {
    if (visible.value) void refresh({ silent: true })
  }, 5000)
}

watch(
  visible,
  (open) => {
    if (open) {
      filter.value = 'all'
      error.value = ''
      void refresh()
      startPolling()
    } else {
      stopPolling()
    }
  },
  { immediate: true },
)

onBeforeUnmount(stopPolling)

function taskState(task: ScheduledTask): TaskState {
  if (store.runningId === task.id || task.last_status === 'running') return 'running'
  if (task.last_status === 'failed') return 'failed'
  if (task.last_status === 'success') return 'success'
  return 'idle'
}

function statusLabel(task: ScheduledTask): string {
  return (
    {
      running: '运行中',
      failed: '上次失败',
      success: '已完成',
      idle: '未运行',
    } as Record<TaskState, string>
  )[taskState(task)]
}

function channelLabel(task: ScheduledTask): string {
  if (task.execution_mode === 'sync' || task.sync) return '数据同步'
  if (task.execution_mode === 'script' || task.script) return '脚本'
  if (task.frequency === 'weekdays') return '工作日定时'
  if (task.frequency === 'weekly') return '每周定时'
  return '每日定时'
}

function timeValue(value: string): number {
  if (!value) return 0
  const parsed = Date.parse(value.replace(' ', 'T'))
  return Number.isNaN(parsed) ? 0 : parsed
}

function formatTime(value: string): string {
  if (!value) return ''
  const parsed = value.replace('T', ' ')
  return parsed.length >= 16 ? parsed.slice(5, 16) : parsed
}

function formatLatency(ms: number): string {
  const value = Number(ms) || 0
  if (!value) return ''
  return value >= 1000 ? `${(value / 1000).toFixed(1)} 秒` : `${Math.round(value)} 毫秒`
}

const activeCount = computed(
  () =>
    store.tasks.filter((task) => taskState(task) === 'running').length +
    (chatStore.loading ? 1 : 0),
)
const failedCount = computed(
  () => store.tasks.filter((task) => taskState(task) === 'failed').length,
)
const doneCount = computed(
  () => store.tasks.filter((task) => taskState(task) === 'success').length,
)

const filters = computed(() => [
  { key: 'all' as const, label: '全部', count: store.tasks.length + (chatStore.loading ? 1 : 0) },
  { key: 'active' as const, label: '进行中', count: activeCount.value },
  { key: 'failed' as const, label: '失败', count: failedCount.value },
  { key: 'done' as const, label: '已完成', count: doneCount.value },
])

const showChatItem = computed(
  () => chatStore.loading && (filter.value === 'all' || filter.value === 'active'),
)

const activeConversationTitle = computed(() => {
  const conversation = chatStore.sortedConversations.find(
    (item) => item.id === chatStore.activeConversationId,
  )
  return conversation?.title || '当前对话'
})

const sortedTasks = computed(() =>
  [...store.tasks].sort((a, b) => {
    const rank: Record<TaskState, number> = { running: 0, failed: 1, success: 2, idle: 3 }
    const diff = rank[taskState(a)] - rank[taskState(b)]
    if (diff !== 0) return diff
    return timeValue(b.last_run_at) - timeValue(a.last_run_at)
  }),
)

const filteredTasks = computed(() => {
  if (filter.value === 'all') return sortedTasks.value
  const stateMap: Record<Exclude<FilterKey, 'all'>, TaskState> = {
    active: 'running',
    failed: 'failed',
    done: 'success',
  }
  const target = stateMap[filter.value]
  return sortedTasks.value.filter((task) => taskState(task) === target)
})

async function runTaskInChat(task: ScheduledTask): Promise<void> {
  if (store.runningId) return
  chatStore.openTaskRun(task)
  visible.value = false
  await router.push('/chat')
  const result = await store.run(task)
  chatStore.completeTaskRun(result.task, result)
}

function viewReport(task: ScheduledTask): void {
  chatStore.openTaskReport(task)
  visible.value = false
  void router.push('/chat')
}

function goChat(): void {
  visible.value = false
  void router.push('/chat')
}

function goTasks(): void {
  visible.value = false
  void router.push('/tasks')
}
</script>

<template>
  <el-drawer
    v-model="visible"
    direction="rtl"
    size="420px"
    :with-header="false"
    append-to-body
    class="task-center-drawer"
  >
    <div class="task-center">
      <header class="tc-head">
        <div>
          <p class="tc-eyebrow">任务中心</p>
          <h2 class="tc-title">运行状态与结果</h2>
        </div>
        <div class="tc-head-actions">
          <button
            type="button"
            class="tc-icon-btn"
            title="刷新任务状态"
            aria-label="刷新任务状态"
            :disabled="refreshing"
            @click="refresh()"
          >
            <el-icon :size="16" :class="{ 'is-loading': refreshing }"><Refresh /></el-icon>
          </button>
          <button type="button" class="tc-icon-btn" title="关闭" aria-label="关闭任务中心" @click="visible = false">
            <el-icon :size="16"><Close /></el-icon>
          </button>
        </div>
      </header>

      <div class="tc-summary" aria-live="polite">
        <span class="tc-summary-item is-running"><i />运行中 {{ activeCount }}</span>
        <span class="tc-summary-item is-failed"><i />失败 {{ failedCount }}</span>
        <span class="tc-summary-item is-done"><i />已完成 {{ doneCount }}</span>
      </div>

      <div class="tc-filters" role="tablist" aria-label="任务状态筛选">
        <button
          v-for="item in filters"
          :key="item.key"
          type="button"
          role="tab"
          class="tc-filter"
          :class="{ active: filter === item.key }"
          :aria-selected="filter === item.key"
          @click="filter = item.key"
        >
          {{ item.label }} <span>{{ item.count }}</span>
        </button>
      </div>

      <div class="tc-body">
        <div v-if="loading && !store.tasks.length" class="tc-skeleton" aria-busy="true" aria-label="正在加载任务">
          <el-skeleton :rows="5" animated />
        </div>
        <div v-else-if="error && !store.tasks.length" class="tc-state" role="alert">
          <p class="tc-state-title">任务状态加载失败</p>
          <p class="tc-state-desc">可能是后端暂时不可用，请稍后重试。</p>
          <el-button size="small" type="primary" plain @click="refresh()">重试</el-button>
        </div>
        <template v-else>
          <p v-if="error" class="tc-stale" role="status">{{ error }}</p>

          <div v-if="showChatItem" class="tc-card is-running">
            <div class="tc-card-top">
              <span class="tc-status-pill running"><i class="tc-spinner" />生成中</span>
              <span class="tc-channel">智能问数</span>
            </div>
            <p class="tc-name">{{ activeConversationTitle }}</p>
            <p class="tc-meta">
              回答正在生成，完成后会自动保存在当前对话
              <template v-if="chatStore.queueCount"> · 排队 {{ chatStore.queueCount }} 条</template>
            </p>
            <div class="tc-actions">
              <el-button size="small" @click="goChat">查看对话</el-button>
            </div>
          </div>

          <div
            v-for="task in filteredTasks"
            :key="task.id"
            class="tc-card"
            :class="`is-${taskState(task)}`"
          >
            <div class="tc-card-top">
              <span class="tc-status-pill" :class="taskState(task)">
                <i v-if="taskState(task) === 'running'" class="tc-spinner" />
                {{ statusLabel(task) }}
              </span>
              <span class="tc-channel">{{ channelLabel(task) }}</span>
            </div>
            <p class="tc-name">
              <span class="tc-code">{{ task.code }}</span>
              {{ task.name }}
            </p>
            <p class="tc-meta">
              <template v-if="taskState(task) === 'running'">
                <span>正在执行，完成后会更新这里和任务对话</span>
              </template>
              <template v-else>
                <span v-if="task.last_run_at">上次 {{ formatTime(task.last_run_at) }}</span>
                <span v-else-if="task.next_run_at">下次 {{ formatTime(task.next_run_at) }}</span>
                <span v-else>尚未运行</span>
              </template>
              <span v-if="task.last_latency_ms">耗时 {{ formatLatency(task.last_latency_ms) }}</span>
              <span v-if="task.sync_last_date">水位 {{ task.sync_last_date }}</span>
            </p>
            <p v-if="taskState(task) === 'failed' && task.last_error" class="tc-error">
              {{ task.last_error }}
            </p>
            <div class="tc-actions">
              <template v-if="taskState(task) === 'running'">
                <el-button size="small" disabled loading>运行中</el-button>
              </template>
              <template v-else-if="taskState(task) === 'failed'">
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :loading="store.runningId === task.id"
                  :disabled="!!store.runningId"
                  @click="runTaskInChat(task)"
                >
                  重试
                </el-button>
              </template>
              <template v-else>
                <el-button
                  v-if="task.last_status === 'success' && task.last_report"
                  size="small"
                  @click="viewReport(task)"
                >
                  查看报告
                </el-button>
                <el-button
                  v-else
                  size="small"
                  :loading="store.runningId === task.id"
                  :disabled="!!store.runningId"
                  @click="runTaskInChat(task)"
                >
                  立即运行
                </el-button>
              </template>
            </div>
          </div>

          <div v-if="!filteredTasks.length && !showChatItem" class="tc-state">
            <p class="tc-state-title">
              {{ filter === 'all' ? '还没有定时任务' : '当前筛选下没有任务' }}
            </p>
            <p class="tc-state-desc">
              {{
                filter === 'all'
                  ? '创建定时任务后，可以在这里查看运行状态、失败原因和最近报告。'
                  : '切换到「全部」查看其它状态的任务。'
              }}
            </p>
            <el-button v-if="filter === 'all'" size="small" type="primary" @click="goTasks">
              去创建任务
            </el-button>
            <el-button v-else size="small" @click="filter = 'all'">查看全部</el-button>
          </div>
        </template>
      </div>

      <footer class="tc-foot">
        <span class="tc-foot-hint">打开时每 5 秒自动刷新</span>
        <el-button text type="primary" size="small" @click="goTasks">管理全部任务</el-button>
      </footer>
    </div>
  </el-drawer>
</template>

<style scoped>
.task-center {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  color: var(--text);
}

.tc-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 0 2px 12px;
}

.tc-eyebrow {
  margin: 0 0 2px;
  color: var(--brand);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.06em;
  text-transform: uppercase;
}

.tc-title {
  margin: 0;
  font-size: 18px;
  font-weight: 650;
  letter-spacing: -0.2px;
}

.tc-head-actions {
  display: flex;
  gap: 4px;
}

.tc-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  padding: 0;
  border: none;
  border-radius: 7px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}

.tc-icon-btn:hover:not(:disabled) {
  background: var(--app-bg);
  color: var(--text);
}

.tc-icon-btn:disabled {
  opacity: 0.55;
  cursor: default;
}

.tc-icon-btn:focus-visible,
.tc-filter:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 2px;
}

.tc-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}

.tc-summary-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: var(--app-bg);
  color: var(--muted);
  font-size: 12px;
}

.tc-summary-item i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--muted);
}

.tc-summary-item.is-running i {
  background: var(--brand);
  animation: tc-pulse 1.2s ease-in-out infinite;
}

.tc-summary-item.is-failed i {
  background: var(--danger, #dc2626);
}

.tc-summary-item.is-done i {
  background: var(--success, #16a34a);
}

.tc-filters {
  display: flex;
  gap: 4px;
  padding: 3px;
  margin-bottom: 12px;
  border: 1px solid var(--border);
  border-radius: 9px;
  background: var(--app-bg);
}

.tc-filter {
  flex: 1;
  min-width: 0;
  padding: 6px 4px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  transition: background 0.16s ease, color 0.16s ease;
}

.tc-filter span {
  margin-left: 2px;
  opacity: 0.8;
  font-variant-numeric: tabular-nums;
}

.tc-filter.active {
  background: var(--panel);
  color: var(--text);
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.12);
}

.tc-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 1px 2px 6px;
}

.tc-skeleton {
  padding: 6px 4px;
}

.tc-stale {
  margin: 0 0 8px;
  padding: 6px 10px;
  border: 1px solid color-mix(in srgb, var(--warning) 35%, var(--border));
  border-radius: 7px;
  background: color-mix(in srgb, var(--warning) 10%, transparent);
  color: var(--warning);
  font-size: 12px;
}

.tc-card {
  margin-bottom: 10px;
  padding: 11px 12px;
  border: 1px solid var(--border);
  border-left: 3px solid var(--border);
  border-radius: 10px;
  background: color-mix(in srgb, var(--panel) 76%, var(--app-bg));
}

.tc-card.is-running {
  border-left-color: var(--brand);
}

.tc-card.is-failed {
  border-left-color: var(--danger, #dc2626);
}

.tc-card.is-success {
  border-left-color: var(--success, #16a34a);
}

.tc-card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}

.tc-status-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--app-bg);
  color: var(--muted);
  font-size: 11px;
  font-weight: 600;
}

.tc-status-pill.running {
  color: var(--brand);
  background: color-mix(in srgb, var(--brand) 12%, transparent);
}

.tc-status-pill.failed {
  color: var(--danger, #dc2626);
  background: color-mix(in srgb, var(--danger, #dc2626) 12%, transparent);
}

.tc-status-pill.success {
  color: var(--success, #16a34a);
  background: color-mix(in srgb, var(--success, #16a34a) 12%, transparent);
}

.tc-spinner {
  width: 8px;
  height: 8px;
  border: 1.5px solid currentColor;
  border-top-color: transparent;
  border-radius: 50%;
  animation: tc-spin 0.8s linear infinite;
}

.tc-channel {
  color: var(--muted);
  font-size: 11px;
  white-space: nowrap;
}

.tc-name {
  margin: 0 0 5px;
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.tc-code {
  margin-right: 6px;
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--app-bg);
  color: var(--muted);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11px;
  font-weight: 500;
}

.tc-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 3px 10px;
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}

.tc-error {
  margin: 7px 0 0;
  padding: 6px 8px;
  border-radius: 6px;
  background: color-mix(in srgb, var(--danger, #dc2626) 9%, transparent);
  color: var(--danger, #dc2626);
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.tc-actions {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
  margin-top: 9px;
}

.tc-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 30px 16px;
  text-align: center;
}

.tc-state-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
}

.tc-state-desc {
  margin: 0 0 4px;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.tc-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--border);
}

.tc-foot-hint {
  color: var(--muted);
  font-size: 11px;
}

@keyframes tc-spin {
  to {
    transform: rotate(360deg);
  }
}

@keyframes tc-pulse {
  0%,
  100% {
    opacity: 0.45;
  }
  50% {
    opacity: 1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .tc-spinner,
  .tc-summary-item.is-running i {
    animation: none;
  }
}
</style>