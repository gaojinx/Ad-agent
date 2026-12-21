<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'

import {
  ArrowRight,
  CircleCheckFilled,
  Clock,
  Close,
  DataLine,
  Document,
  MagicStick,
  Refresh,
  RefreshRight,
  VideoPlay,
  View as ViewIcon,
  WarningFilled,
} from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { useRouter } from 'vue-router'

import type { ScheduledTask, TaskFixResult } from '@/api/types'
import { useCapsuleIndicator } from '@/composables/useCapsuleIndicator'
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
const fixDialogVisible = ref(false)
const fixResult = ref<TaskFixResult | null>(null)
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

/* 状态筛选滑块：与输入框「回答模式」同款胶囊滑块，按选中项实际位置与宽度滑动 */
const tabsCapsule = ref<HTMLElement | null>(null)
const {
  indicator: tabIndicator,
  pulse: tabPulse,
  measure: measureTabIndicator,
  pulseIndicator: pulseTabIndicator,
  observe: observeTabCapsule,
} = useCapsuleIndicator(tabsCapsule, '.tc-tab.active')

watch(
  visible,
  (open) => {
    if (open) {
      filter.value = 'all'
      error.value = ''
      void refresh()
      startPolling()
      nextTick(() => {
        measureTabIndicator()
        observeTabCapsule()
        document.fonts?.ready.then(() => measureTabIndicator()).catch(() => {})
      })
    } else {
      stopPolling()
    }
  },
  { immediate: true },
)

onBeforeUnmount(stopPolling)

function setFilter(key: FilterKey): void {
  if (filter.value === key) return
  filter.value = key
  nextTick(() => {
    measureTabIndicator()
    pulseTabIndicator()
  })
}

watch(filter, () => {
  nextTick(() => measureTabIndicator())
})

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

function channelIcon(task: ScheduledTask) {
  if (task.execution_mode === 'sync' || task.sync) return DataLine
  if (task.execution_mode === 'script' || task.script) return Document
  return Clock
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

const failedTasks = computed(() =>
  sortedTasks.value.filter((task) => taskState(task) === 'failed'),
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
  if (store.runningId || store.retryingAll || store.fixingId) return
  chatStore.openTaskRun(task)
  visible.value = false
  await router.push('/chat')
  const result = await store.run(task)
  chatStore.completeTaskRun(result.task, result)
}

async function retryAllFailed(): Promise<void> {
  if (store.retryingAll || store.runningId || store.fixingId) return
  const targets = failedTasks.value
  if (!targets.length) return
  await store.runFailed(targets)
  await refresh({ silent: true })
}

async function aiFixTask(task: ScheduledTask): Promise<void> {
  if (store.fixingId || store.runningId || store.retryingAll) return
  const result = await store.fixWithAi(task)
  if (!result) return
  fixResult.value = result
  fixDialogVisible.value = true
  if (result.fixed) ElMessage.success('AI 修复完成，任务已恢复')
  else if (result.retried) ElMessage.warning('已尝试修复并重试，但任务仍未成功')
}

function viewFixReport(): void {
  const task = fixResult.value?.task
  if (!task) return
  fixDialogVisible.value = false
  viewReport(task)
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
    size="448px"
    :with-header="false"
    append-to-body
    class="task-center-drawer"
  >
    <div class="task-center">
      <header class="tc-head">
        <div class="tc-head-copy">
          <p class="tc-eyebrow"><span class="tc-eyebrow-dot" />任务中心</p>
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

      <div ref="tabsCapsule" class="tc-tabs" role="tablist" aria-label="任务状态筛选">
        <span
          class="tc-tab-indicator"
          :class="{ ready: tabIndicator.ready, moving: tabPulse }"
          aria-hidden="true"
          :style="{
            width: `${tabIndicator.width}px`,
            height: `${tabIndicator.height}px`,
            transform: `translate(${tabIndicator.left}px, ${tabIndicator.top}px)`,
          }"
        ></span>
        <button
          v-for="item in filters"
          :key="item.key"
          type="button"
          role="tab"
          class="tc-tab"
          :class="[`is-${item.key}`, { active: filter === item.key }]"
          :aria-selected="filter === item.key"
          @click="setFilter(item.key)"
        >
          <span class="tc-tab-label"><i class="tc-tab-dot" />{{ item.label }}</span>
          <span class="tc-tab-count" :class="{ nonzero: item.count > 0 }">{{ item.count }}</span>
        </button>
      </div>

      <div v-if="failedCount" class="tc-bulk-bar">
        <span class="tc-bulk-icon"><el-icon :size="15"><WarningFilled /></el-icon></span>
        <div class="tc-bulk-copy">
          <strong>{{ failedCount }} 个失败任务</strong>
          <span>可单独重试，或让 AI 读取报错修复</span>
        </div>
        <el-button
          size="small"
          type="primary"
          :icon="RefreshRight"
          :loading="store.retryingAll"
          :disabled="!!store.runningId || !!store.fixingId"
          @click="retryAllFailed"
        >
          {{ store.retryingAll ? '重试中…' : '一键重试' }}
        </el-button>
      </div>

      <div class="tc-body">
        <div v-if="loading && !store.tasks.length" class="tc-skeleton" aria-busy="true" aria-label="正在加载任务">
          <el-skeleton :rows="5" animated />
        </div>
        <div v-else-if="error && !store.tasks.length" class="tc-state" role="alert">
          <span class="tc-state-badge is-error"><el-icon :size="20"><WarningFilled /></el-icon></span>
          <p class="tc-state-title">任务状态加载失败</p>
          <p class="tc-state-desc">可能是后端暂时不可用，请稍后重试。</p>
          <el-button size="small" type="primary" plain :icon="Refresh" @click="refresh()">重试</el-button>
        </div>
        <template v-else>
          <p v-if="error" class="tc-stale" role="status">
            <el-icon :size="13"><WarningFilled /></el-icon>{{ error }}
          </p>

          <div v-if="showChatItem" class="tc-card is-running">
            <div class="tc-card-head">
              <div class="tc-card-main">
                <span class="tc-state-icon"><el-icon :size="15"><MagicStick /></el-icon></span>
                <div class="tc-title-stack">
                  <div class="tc-name-line">
                    <span class="tc-name">{{ activeConversationTitle }}</span>
                  </div>
                  <div class="tc-meta-row">
                    <span class="tc-channel"><el-icon :size="11"><MagicStick /></el-icon>智能问数</span>
                    <span class="tc-note">
                      回答正在生成，完成后会自动保存在当前对话
                      <template v-if="chatStore.queueCount"> · 排队 {{ chatStore.queueCount }} 条</template>
                    </span>
                  </div>
                </div>
              </div>
              <span class="tc-status-pill running"><i class="tc-spinner" />生成中</span>
            </div>
            <div class="tc-actions">
              <el-button size="small" :icon="ArrowRight" @click="goChat">查看对话</el-button>
            </div>
          </div>

          <article
            v-for="task in filteredTasks"
            :key="task.id"
            class="tc-card"
            :class="`is-${taskState(task)}`"
          >
            <div class="tc-card-head">
              <div class="tc-card-main">
                <span class="tc-state-icon">
                  <i v-if="taskState(task) === 'running'" class="tc-spinner" />
                  <el-icon v-else-if="taskState(task) === 'failed'" :size="15"><WarningFilled /></el-icon>
                  <el-icon v-else-if="taskState(task) === 'success'" :size="15"><CircleCheckFilled /></el-icon>
                  <el-icon v-else :size="15"><Clock /></el-icon>
                </span>
                <div class="tc-title-stack">
                  <div class="tc-name-line">
                    <span class="tc-code">{{ task.code }}</span>
                    <span class="tc-name">{{ task.name }}</span>
                  </div>
                  <div class="tc-meta-row">
                    <span class="tc-channel">
                      <el-icon :size="11"><component :is="channelIcon(task)" /></el-icon>
                      {{ channelLabel(task) }}
                    </span>
                    <template v-if="taskState(task) === 'running'">
                      <span class="tc-meta-item">正在执行，完成后会更新这里和任务对话</span>
                    </template>
                    <template v-else>
                      <span v-if="task.last_run_at" class="tc-meta-item">
                        上次 {{ formatTime(task.last_run_at) }}
                      </span>
                      <span v-else-if="task.next_run_at" class="tc-meta-item">
                        下次 {{ formatTime(task.next_run_at) }}
                      </span>
                      <span v-else class="tc-meta-item">尚未运行</span>
                    </template>
                    <span v-if="task.last_latency_ms" class="tc-meta-item">
                      耗时 {{ formatLatency(task.last_latency_ms) }}
                    </span>
                    <span v-if="task.sync_last_date" class="tc-meta-item">
                      水位 {{ task.sync_last_date }}
                    </span>
                  </div>
                </div>
              </div>
              <span class="tc-status-pill" :class="taskState(task)">
                <i v-if="taskState(task) === 'running'" class="tc-spinner" />
                <i v-else class="tc-status-dot" />
                {{ statusLabel(task) }}
              </span>
            </div>
            <p v-if="taskState(task) === 'failed' && task.last_error" class="tc-error">
              <el-icon :size="14"><WarningFilled /></el-icon>
              <span>{{ task.last_error }}</span>
            </p>
            <div class="tc-actions">
              <template v-if="taskState(task) === 'running'">
                <el-button size="small" disabled class="tc-running-btn">
                  <i class="tc-spinner" />运行中
                </el-button>
              </template>
              <template v-else-if="taskState(task) === 'failed'">
                <el-button
                  size="small"
                  :icon="RefreshRight"
                  :loading="store.runningId === task.id"
                  :disabled="!!store.runningId || !!store.fixingId || store.retryingAll"
                  @click="runTaskInChat(task)"
                >
                  单独重试
                </el-button>
                <el-button
                  size="small"
                  class="tc-ai-fix-btn"
                  :icon="MagicStick"
                  :loading="store.fixingId === task.id"
                  :disabled="
                    !!store.runningId ||
                    store.retryingAll ||
                    (!!store.fixingId && store.fixingId !== task.id)
                  "
                  @click="aiFixTask(task)"
                >
                  {{ store.fixingId === task.id ? 'AI 修复中…' : 'AI 修复' }}
                </el-button>
              </template>
              <template v-else>
                <el-button
                  v-if="task.last_status === 'success' && task.last_report"
                  size="small"
                  :icon="ViewIcon"
                  @click="viewReport(task)"
                >
                  查看报告
                </el-button>
                <el-button
                  v-else
                  size="small"
                  :icon="VideoPlay"
                  :loading="store.runningId === task.id"
                  :disabled="!!store.runningId"
                  @click="runTaskInChat(task)"
                >
                  立即运行
                </el-button>
              </template>
            </div>
          </article>

          <div v-if="!filteredTasks.length && !showChatItem" class="tc-state">
            <span class="tc-state-badge"><el-icon :size="20"><Document /></el-icon></span>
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
        <span class="tc-foot-hint"><i class="tc-live-dot" />每 5 秒自动刷新</span>
        <el-button text type="primary" size="small" @click="goTasks">
          管理全部任务<el-icon><ArrowRight /></el-icon>
        </el-button>
      </footer>
    </div>

    <el-dialog
      v-model="fixDialogVisible"
      title="AI 修复结果"
      width="520px"
      append-to-body
      class="task-fix-dialog"
    >
      <div v-if="fixResult" class="fix-result">
        <div class="fix-head">
          <div class="fix-title">
            <span class="tc-code">{{ fixResult.task.code }}</span>
            <strong>{{ fixResult.task.name }}</strong>
          </div>
          <span class="fix-status" :class="fixResult.fixed ? 'is-fixed' : 'is-pending'">
            {{ fixResult.fixed ? '已修复' : fixResult.retried ? '仍失败' : '需人工处理' }}
          </span>
        </div>
        <section class="fix-section">
          <h4>问题诊断</h4>
          <p>{{ fixResult.diagnosis || '暂无诊断结果' }}</p>
        </section>
        <section v-if="fixResult.fix_summary" class="fix-section">
          <h4>AI 修复方案</h4>
          <p>{{ fixResult.fix_summary }}</p>
        </section>
        <section v-if="fixResult.actions.length" class="fix-section">
          <h4>执行记录</h4>
          <ul class="fix-actions">
            <li v-for="(item, index) in fixResult.actions" :key="index">{{ item }}</li>
          </ul>
        </section>
        <section v-if="fixResult.suggestion" class="fix-section">
          <h4>下一步建议</h4>
          <p>{{ fixResult.suggestion }}</p>
        </section>
        <p
          v-if="fixResult.task.last_status === 'failed' && fixResult.task.last_error"
          class="fix-latest-error"
        >
          最新错误：{{ fixResult.task.last_error }}
        </p>
      </div>
      <template #footer>
        <el-button @click="fixDialogVisible = false">关闭</el-button>
        <el-button
          v-if="
            fixResult?.task.last_status === 'success' && fixResult.task.last_report
          "
          type="primary"
          @click="viewFixReport"
        >
          查看报告
        </el-button>
      </template>
    </el-dialog>
  </el-drawer>
</template>

<style scoped>
.task-center {
  position: relative;
  isolation: isolate;
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  color: var(--text);
}

.task-center::before {
  content: '';
  position: absolute;
  z-index: -1;
  top: -100px;
  right: -80px;
  width: 260px;
  height: 220px;
  border-radius: 50%;
  background: radial-gradient(
    circle,
    color-mix(in srgb, var(--brand) 13%, transparent) 0%,
    transparent 68%
  );
  pointer-events: none;
}

.tc-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 0 2px 14px;
}

.tc-head-copy {
  min-width: 0;
}

.tc-eyebrow {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0 0 5px;
  color: var(--brand);
  font-size: 10.5px;
  font-weight: 700;
  letter-spacing: 0.12em;
  text-transform: uppercase;
}

.tc-eyebrow-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--brand) 14%, transparent);
}

.tc-title {
  margin: 0;
  font-size: 19px;
  font-weight: 680;
  letter-spacing: -0.3px;
  line-height: 1.25;
}

.tc-head-actions {
  display: flex;
  flex: none;
  gap: 4px;
}

.tc-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  padding: 0;
  border: 1px solid transparent;
  border-radius: 9px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  transition:
    background-color 0.16s ease,
    border-color 0.16s ease,
    color 0.16s ease;
}

.tc-icon-btn:hover:not(:disabled) {
  border-color: var(--border-muted);
  background: var(--app-bg);
  color: var(--text);
}

.tc-icon-btn:disabled {
  opacity: 0.55;
  cursor: default;
}

.tc-icon-btn:focus-visible,
.tc-tab:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 2px;
}

/* 状态筛选：与输入框「回答模式」同款胶囊滑块设计 */
.tc-tabs {
  position: relative;
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  align-items: center;
  gap: 2px;
  margin-bottom: 12px;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: color-mix(in srgb, var(--muted) 8%, transparent);
}

/* 选中底色做成滑块：切换筛选时从旧选项位置平滑滑到新选项 */
.tc-tab-indicator {
  position: absolute;
  top: 0;
  left: 0;
  border-radius: 999px;
  background: var(--brand-soft);
  box-shadow:
    0 1px 5px color-mix(in srgb, var(--brand) 20%, transparent),
    inset 0 0 0 1px color-mix(in srgb, var(--brand) 16%, transparent);
  pointer-events: none;
  z-index: 0;
  opacity: 0;
  will-change: transform, width;
  transform-origin: center;
  transition: none;
}

.tc-tab-indicator.ready {
  opacity: 1;
  transition:
    transform 0.42s cubic-bezier(0.3, 1.45, 0.45, 1),
    width 0.36s cubic-bezier(0.3, 1.45, 0.45, 1),
    opacity 0.16s ease;
}

.tc-tab-indicator.ready.moving {
  animation: tc-tab-indicator-stretch 0.42s cubic-bezier(0.3, 1.2, 0.4, 1);
}

@keyframes tc-tab-indicator-stretch {
  0% {
    scale: 0.94 1;
  }
  38% {
    scale: 1.08 1.06;
  }
  72% {
    scale: 1.02 1;
  }
  100% {
    scale: 1 1;
  }
}

.tc-tab {
  position: relative;
  z-index: 1;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-width: 0;
  padding: 7px 6px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  line-height: 1;
  cursor: pointer;
  white-space: nowrap;
  transition: color 0.22s ease;
}

.tc-tab:hover {
  color: var(--text);
}

.tc-tab.active {
  color: var(--brand);
  font-weight: 500;
}

.tc-tab-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  line-height: 1.25;
  white-space: nowrap;
}

.tc-tab.active .tc-tab-label {
  animation: tc-tab-label-pop 0.38s cubic-bezier(0.34, 1.56, 0.64, 1);
}

@keyframes tc-tab-label-pop {
  0% {
    transform: scale(0.86);
    opacity: 0.45;
  }
  58% {
    transform: scale(1.1);
    opacity: 1;
  }
  100% {
    transform: scale(1);
    opacity: 1;
  }
}

.tc-tab-dot {
  flex: none;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.5;
}

.tc-tab.is-all .tc-tab-dot {
  display: none;
}

.tc-tab.is-failed .tc-tab-dot {
  background: var(--danger, #dc2626);
  opacity: 1;
}

.tc-tab.is-done .tc-tab-dot {
  background: var(--success, #16a34a);
  opacity: 1;
}

.tc-tab.is-active.active .tc-tab-dot {
  background: var(--brand);
  opacity: 1;
}

.tc-tab-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  padding: 1px 5px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--muted) 12%, transparent);
  color: var(--muted);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.35;
  font-variant-numeric: tabular-nums;
  transition:
    background-color 0.22s ease,
    color 0.22s ease;
}

.tc-tab.active .tc-tab-count {
  background: color-mix(in srgb, var(--brand) 14%, transparent);
  color: var(--brand);
}

.tc-tab.is-failed .tc-tab-count.nonzero {
  color: var(--danger, #dc2626);
}

.tc-tab.is-done .tc-tab-count.nonzero {
  color: var(--success, #16a34a);
}

.tc-tab.is-failed.active .tc-tab-count.nonzero {
  background: color-mix(in srgb, var(--danger, #dc2626) 14%, transparent);
  color: var(--danger, #dc2626);
}

.tc-tab.is-done.active .tc-tab-count.nonzero {
  background: color-mix(in srgb, var(--success, #16a34a) 14%, transparent);
  color: var(--success, #16a34a);
}

@media (prefers-reduced-motion: reduce) {
  .tc-tab-indicator.ready {
    transition: opacity 0.12s ease;
  }

  .tc-tab-indicator.ready.moving,
  .tc-tab.active .tc-tab-label {
    animation: none;
  }
}

.tc-bulk-bar {
  display: flex;
  align-items: center;
  gap: 9px;
  margin-bottom: 12px;
  padding: 9px 10px;
  border: 1px solid color-mix(in srgb, var(--danger, #dc2626) 24%, var(--border-muted));
  border-radius: 12px;
  background: linear-gradient(
    135deg,
    color-mix(in srgb, var(--danger, #dc2626) 8%, var(--panel)),
    var(--panel) 78%
  );
}

.tc-bulk-icon {
  display: grid;
  flex: none;
  place-items: center;
  width: 27px;
  height: 27px;
  border-radius: 8px;
  background: color-mix(in srgb, var(--danger, #dc2626) 13%, transparent);
  color: var(--danger, #dc2626);
}

.tc-bulk-copy {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.tc-bulk-copy strong {
  color: var(--text);
  font-size: 12px;
  font-weight: 650;
  line-height: 1.4;
}

.tc-bulk-copy span {
  color: var(--muted);
  font-size: 11px;
  line-height: 1.4;
}

.tc-bulk-bar :deep(.el-button) {
  flex: none;
  height: 28px;
  padding: 0 10px;
  border-radius: 8px;
  font-size: 12px;
}

.tc-body {
  flex: 1;
  min-height: 0;
  margin-right: -4px;
  padding: 1px 4px 8px 1px;
  overflow-y: auto;
  scrollbar-width: thin;
  scrollbar-color: color-mix(in srgb, var(--muted) 32%, transparent) transparent;
}

.tc-body::-webkit-scrollbar {
  width: 6px;
}

.tc-body::-webkit-scrollbar-thumb {
  border-radius: 999px;
  background: color-mix(in srgb, var(--muted) 28%, transparent);
}

.tc-body::-webkit-scrollbar-track {
  background: transparent;
}

.tc-skeleton {
  padding: 14px;
  border: 1px solid var(--border-muted);
  border-radius: 14px;
  background: var(--app-bg);
}

.tc-stale {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0 0 9px;
  padding: 7px 10px;
  border: 1px solid color-mix(in srgb, var(--warning) 30%, var(--border-muted));
  border-radius: 9px;
  background: color-mix(in srgb, var(--warning) 9%, transparent);
  color: var(--warning);
  font-size: 11.5px;
  line-height: 1.45;
}

.tc-stale .el-icon {
  flex: none;
}

.tc-card {
  position: relative;
  margin-bottom: 10px;
  padding: 14px 16px;
  overflow: hidden;
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--panel);
  box-shadow: 0 1px 2px rgba(31, 35, 40, 0.04);
  transition:
    border-color 0.18s ease,
    transform 0.45s cubic-bezier(0.34, 1.56, 0.64, 1),
    box-shadow 0.45s cubic-bezier(0.34, 1.56, 0.64, 1);
}

/* 与设置页卡片统一的微悬浮：hover 上浮 + 弹簧回弹阴影，不再使用左侧状态色边框 */
.tc-card:hover {
  border-color: color-mix(in srgb, var(--border) 62%, var(--brand));
  transform: translateY(-4px);
  box-shadow: 0 14px 30px rgba(31, 35, 40, 0.12);
}

.tc-card.is-running::after {
  content: '';
  position: absolute;
  inset: 0 0 auto 0;
  height: 2px;
  background: linear-gradient(
    90deg,
    transparent,
    color-mix(in srgb, var(--brand) 78%, transparent),
    transparent
  );
  background-size: 200% 100%;
  opacity: 0.8;
  animation: tc-scan 1.8s linear infinite;
}

.tc-card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.tc-card-main {
  display: flex;
  flex: 1;
  align-items: flex-start;
  gap: 9px;
  min-width: 0;
}

.tc-state-icon {
  display: grid;
  flex: none;
  place-items: center;
  width: 28px;
  height: 28px;
  margin-top: 1px;
  border: 1px solid var(--border-muted);
  border-radius: 9px;
  background: var(--app-bg);
  color: var(--muted);
}

.tc-state-icon .tc-spinner {
  width: 12px;
  height: 12px;
  border-width: 2px;
}

.tc-card.is-running .tc-state-icon {
  border-color: color-mix(in srgb, var(--brand) 22%, transparent);
  background: color-mix(in srgb, var(--brand) 12%, transparent);
  color: var(--brand);
}

.tc-card.is-failed .tc-state-icon {
  border-color: color-mix(in srgb, var(--danger, #dc2626) 24%, transparent);
  background: color-mix(in srgb, var(--danger, #dc2626) 12%, transparent);
  color: var(--danger, #dc2626);
}

.tc-card.is-success .tc-state-icon {
  border-color: color-mix(in srgb, var(--success, #16a34a) 20%, transparent);
  background: color-mix(in srgb, var(--success, #16a34a) 10%, transparent);
  color: var(--success, #16a34a);
}

.tc-title-stack {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.tc-name-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 3px 6px;
  min-width: 0;
}

.tc-name {
  min-width: 0;
  font-size: 13.5px;
  font-weight: 650;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.tc-code {
  flex: none;
  padding: 1px 5px;
  border: 1px solid var(--border-muted);
  border-radius: 5px;
  background: var(--app-bg);
  color: var(--muted);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 10.5px;
  font-weight: 600;
  line-height: 1.45;
  letter-spacing: 0.01em;
}

.tc-meta-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 7px;
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.45;
}

.tc-channel {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 6px;
  border: 1px solid var(--border-muted);
  border-radius: 5px;
  background: color-mix(in srgb, var(--app-bg) 70%, transparent);
  color: var(--muted);
  font-size: 10.5px;
  font-weight: 500;
  white-space: nowrap;
}

.tc-meta-item {
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}

.tc-note {
  color: var(--muted);
  line-height: 1.5;
}

.tc-status-pill {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 5px;
  padding: 3px 8px;
  border: 1px solid transparent;
  border-radius: 999px;
  background: var(--app-bg);
  color: var(--muted);
  font-size: 10.5px;
  font-weight: 650;
  line-height: 1.3;
  white-space: nowrap;
}

.tc-status-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
}

.tc-status-pill.running {
  border-color: color-mix(in srgb, var(--brand) 18%, transparent);
  background: color-mix(in srgb, var(--brand) 11%, transparent);
  color: var(--brand);
}

.tc-status-pill.failed {
  border-color: color-mix(in srgb, var(--danger, #dc2626) 18%, transparent);
  background: color-mix(in srgb, var(--danger, #dc2626) 10%, transparent);
  color: var(--danger, #dc2626);
}

.tc-status-pill.success {
  border-color: color-mix(in srgb, var(--success, #16a34a) 18%, transparent);
  background: color-mix(in srgb, var(--success, #16a34a) 10%, transparent);
  color: var(--success, #16a34a);
}

.tc-spinner {
  width: 8px;
  height: 8px;
  border: 1.5px solid currentColor;
  border-top-color: transparent;
  border-radius: 50%;
  animation: tc-spin 0.8s linear infinite;
}

.tc-error {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  margin: 9px 0 0;
  padding: 8px 9px;
  border: 1px solid color-mix(in srgb, var(--danger, #dc2626) 18%, transparent);
  border-radius: 9px;
  background: color-mix(in srgb, var(--danger, #dc2626) 7%, transparent);
  color: var(--danger, #dc2626);
  font-size: 11.5px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.tc-error .el-icon {
  flex: none;
  margin-top: 2px;
}

.tc-error span {
  min-width: 0;
}

.tc-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
  margin-top: 10px;
  padding-top: 9px;
  border-top: 1px dashed var(--border-muted);
}

.tc-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.tc-actions :deep(.el-button) {
  height: 28px;
  padding: 0 10px;
  border-radius: 8px;
  font-size: 12px;
  font-weight: 550;
}

.tc-running-btn {
  gap: 6px;
  cursor: default;
}

.tc-running-btn .tc-spinner {
  width: 9px;
  height: 9px;
  flex: 0 0 auto;
}

.tc-ai-fix-btn {
  --el-button-text-color: var(--brand);
  --el-button-border-color: color-mix(in srgb, var(--brand) 35%, var(--border-muted));
  --el-button-bg-color: color-mix(in srgb, var(--brand) 9%, var(--panel));
  --el-button-hover-text-color: var(--brand);
  --el-button-hover-border-color: color-mix(in srgb, var(--brand) 62%, var(--border));
  --el-button-hover-bg-color: var(--brand-soft);
  --el-button-active-text-color: var(--brand);
  --el-button-active-border-color: var(--brand);
  --el-button-active-bg-color: var(--brand-soft);
  font-weight: 600;
}

.tc-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  margin-top: 4px;
  padding: 32px 18px;
  border: 1px dashed var(--border);
  border-radius: 14px;
  background: color-mix(in srgb, var(--app-bg) 65%, transparent);
  text-align: center;
}

.tc-state-badge {
  display: grid;
  place-items: center;
  width: 42px;
  height: 42px;
  margin-bottom: 2px;
  border: 1px solid var(--border-muted);
  border-radius: 13px;
  background: var(--panel);
  color: var(--muted);
}

.tc-state-badge.is-error {
  border-color: color-mix(in srgb, var(--danger, #dc2626) 22%, transparent);
  background: color-mix(in srgb, var(--danger, #dc2626) 9%, transparent);
  color: var(--danger, #dc2626);
}

.tc-state-title {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
}

.tc-state-desc {
  max-width: 280px;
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
  margin-top: 2px;
  padding: 10px 2px 0;
  border-top: 1px solid var(--border-muted);
}

.tc-foot-hint {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--muted);
  font-size: 11px;
}

.tc-live-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--success, #16a34a);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--success, #16a34a) 14%, transparent);
  animation: tc-pulse 2.4s ease-in-out infinite;
}

.tc-foot :deep(.el-button) {
  height: auto;
  padding: 0;
  font-size: 12px;
  font-weight: 550;
}

.tc-foot :deep(.el-icon) {
  margin-left: 2px;
}

/* AI 修复结果弹窗 */
.fix-result {
  display: flex;
  flex-direction: column;
  gap: 10px;
  color: var(--text);
}

.fix-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--border-muted);
  border-radius: 12px;
  background: var(--app-bg);
}

.fix-title {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-size: 13.5px;
}

.fix-title strong {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.fix-status {
  flex: none;
  padding: 3px 9px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 650;
}

.fix-status.is-fixed {
  background: color-mix(in srgb, var(--success, #16a34a) 12%, transparent);
  color: var(--success, #16a34a);
}

.fix-status.is-pending {
  background: color-mix(in srgb, var(--warning) 12%, transparent);
  color: var(--warning);
}

.fix-section {
  padding: 10px 12px;
  border: 1px solid var(--border-muted);
  border-radius: 11px;
  background: color-mix(in srgb, var(--panel) 82%, var(--app-bg));
}

.fix-section:first-of-type {
  border-color: color-mix(in srgb, var(--brand) 20%, var(--border-muted));
  background: color-mix(in srgb, var(--brand) 5%, var(--panel));
}

.fix-section h4 {
  margin: 0 0 5px;
  color: var(--muted);
  font-size: 11px;
  font-weight: 650;
  letter-spacing: 0.04em;
}

.fix-section p {
  margin: 0;
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.fix-actions {
  display: flex;
  flex-direction: column;
  gap: 3px;
  margin: 0;
  padding-left: 18px;
  font-size: 13px;
  line-height: 1.6;
}

.fix-actions li::marker {
  color: var(--brand);
}

.fix-latest-error {
  margin: 0;
  padding: 8px 10px;
  border: 1px solid color-mix(in srgb, var(--danger, #dc2626) 18%, transparent);
  border-radius: 9px;
  background: color-mix(in srgb, var(--danger, #dc2626) 8%, transparent);
  color: var(--danger, #dc2626);
  font-size: 12px;
  line-height: 1.55;
  overflow-wrap: anywhere;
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

@keyframes tc-scan {
  from {
    background-position: 200% 0;
  }
  to {
    background-position: -200% 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .tc-spinner,
  .tc-live-dot {
    animation: none;
  }

  .tc-card.is-running::after {
    animation: none;
    opacity: 0.35;
  }
}
</style>
