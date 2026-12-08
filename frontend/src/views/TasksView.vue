<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  Delete,
  EditPen,
  Loading,
  Plus,
  Refresh,
  Search,
  VideoPause,
  VideoPlay,
  View,
} from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import type { ScheduledTask, ScheduledTaskPayload } from '@/api/types'
import ReportMarkdown from '@/components/chat/ReportMarkdown.vue'
import { useChatStore } from '@/stores/chat'
import { useTasksStore } from '@/stores/tasks'

const store = useTasksStore()
const chatStore = useChatStore()

/** 常用执行问题预设，点击填入输入框 */
const QUESTION_PRESETS = [
  { label: '昨日投放日报', question: '生成昨日投放日报' },
  { label: '异常巡检', question: '最近 7 天有没有线索成本异常的计划' },
  { label: '渠道对比', question: '最近 7 天各渠道的消耗和线索成本对比' },
]

const TASK_DRAFT_KEY = 'ad-agent:task-draft'
const FAILED_NOTICE_KEY = 'ad-agent:notified-task-failures'

const keyword = ref('')
const statusFilter = ref<'all' | 'enabled' | 'disabled'>('all')
const frequencyFilter = ref<'all' | 'daily' | 'weekdays'>('all')

const filteredTasks = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  return store.tasks.filter((task) => {
    const matchKeyword =
      !kw || task.name.toLowerCase().includes(kw) || task.question.toLowerCase().includes(kw)
    const matchStatus =
      statusFilter.value === 'all' ||
      (statusFilter.value === 'enabled' ? task.enabled : !task.enabled)
    const matchFrequency =
      frequencyFilter.value === 'all' || task.frequency === frequencyFilter.value
    return matchKeyword && matchStatus && matchFrequency
  })
})

const reportVisible = ref(false)
const reportTitle = ref('')
const reportText = ref('')
/** 任务运行失败时的错误信息，随报告弹窗展示 */
const reportError = ref('')

const editorVisible = ref(false)
const editingId = ref('')
const saving = ref(false)

const draft = reactive<ScheduledTaskPayload>({
  name: '',
  question: '',
  frequency: 'daily',
  time: '09:00',
  enabled: true,
})

function frequencyLabel(frequency: ScheduledTask['frequency']): string {
  return frequency === 'weekdays' ? '工作日' : '每天'
}

function splitTime(value: string): { date: string; clock: string } {
  if (!value) return { date: '-', clock: '' }
  const [date, clock] = value.replace('T', ' ').split(' ')
  return { date: date || '-', clock: (clock ?? '').slice(0, 5) }
}

function lastStatusLabel(status: string): string {
  if (status === 'success') return '成功'
  if (status === 'failed') return '失败'
  return status
}

function resetDraft(): void {
  draft.name = ''
  draft.question = ''
  draft.frequency = 'daily'
  draft.time = '09:00'
  draft.enabled = true
}

function openCreate(): void {
  editingId.value = ''
  resetDraft()
  editorVisible.value = true
}

function openEdit(task: ScheduledTask): void {
  editingId.value = task.id
  draft.name = task.name
  draft.question = task.question
  draft.frequency = task.frequency
  draft.time = task.time
  draft.enabled = task.enabled
  editorVisible.value = true
}

function validateDraft(): string | null {
  if (!draft.name.trim()) return '任务名称不能为空'
  if (!draft.question.trim()) return '执行问题不能为空'
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(draft.time)) return '执行时间格式应为 HH:MM'
  return null
}

async function saveTask(): Promise<void> {
  const message = validateDraft()
  if (message) {
    ElMessage.warning(message)
    return
  }
  saving.value = true
  try {
    const payload: ScheduledTaskPayload = {
      name: draft.name.trim(),
      question: draft.question.trim(),
      frequency: draft.frequency,
      time: draft.time,
      enabled: draft.enabled,
    }
    if (editingId.value) {
      const task = store.tasks.find((item) => item.id === editingId.value)
      if (!task) return
      Object.assign(task, payload)
      if (await store.update(task)) editorVisible.value = false
    } else if (await store.create(payload)) {
      editorVisible.value = false
    }
  } finally {
    saving.value = false
  }
}

function viewReport(task: ScheduledTask): void {
  if (!task.last_report && task.last_status !== 'failed') {
    ElMessage.info('该任务还没有运行报告，可点击「运行」立即执行')
    return
  }
  reportTitle.value = task.name
  reportText.value = task.last_report
  reportError.value = task.last_status === 'failed' ? task.last_error : ''
  reportVisible.value = true
}

async function runTaskNow(task: ScheduledTask): Promise<void> {
  const result = await store.run(task)
  reportError.value = result.ok ? '' : result.error
  if (result.ok) {
    reportTitle.value = result.name
    reportText.value = result.report
    reportVisible.value = true
  }
}

/** 读取问数页「设为定时任务」带入的草稿，打开即预填 */
function consumeTaskDraft(): boolean {
  try {
    const raw = window.localStorage.getItem(TASK_DRAFT_KEY)
    if (!raw) return false
    window.localStorage.removeItem(TASK_DRAFT_KEY)
    const draftData = JSON.parse(raw) as { name?: string; question?: string }
    if (draftData.question?.trim()) {
      resetDraft()
      draft.name = (draftData.name ?? '').slice(0, 64) || '定时分析任务'
      draft.question = draftData.question.trim().slice(0, 500)
      return true
    }
  } catch {
    /* 草稿解析失败按普通新建处理 */
  }
  return false
}

/** 调度产生的失败任务推入通知中心；同一任务只提醒一次，直到它再次成功 */
function notifyFailedTasks(): void {
  const failed = store.tasks.filter((task) => task.last_status === 'failed')
  if (!failed.length) return
  let seen: string[] = []
  try {
    seen = JSON.parse(window.localStorage.getItem(FAILED_NOTICE_KEY) ?? '[]') as string[]
  } catch {
    seen = []
  }
  const fresh = failed.filter((task) => !seen.includes(task.id))
  for (const task of fresh) {
    chatStore.pushNotice(
      'error',
      `定时任务「${task.name}」运行失败`,
      task.last_error || '执行失败，请查看任务详情',
    )
  }
  // 仍失败的保留已提醒标记，已恢复成功的不保留（下次再失败会重新提醒）
  const stillFailed = failed.map((task) => task.id)
  const next = [...new Set([...seen.filter((id) => stillFailed.includes(id)), ...stillFailed])]
  try {
    window.localStorage.setItem(FAILED_NOTICE_KEY, JSON.stringify(next))
  } catch {
    /* localStorage 不可用时忽略 */
  }
}

onMounted(() => {
  const hasDraft = consumeTaskDraft()
  void store.load().then(notifyFailedTasks)
  if (hasDraft) {
    editingId.value = ''
    editorVisible.value = true
  }
})
</script>

<template>
  <div class="tasks-view" v-loading="store.loading">
    <div class="tasks-inner">
      <header class="tasks-head">
        <div>
          <h1>定时任务</h1>
          <p>按天或工作日自动执行投放问题并生成日报，共 {{ store.activeCount }} 个启用中。</p>
        </div>
        <el-button type="primary" :icon="Plus" @click="openCreate">新建任务</el-button>
      </header>

      <div class="list-toolbar">
        <el-input
          v-model="keyword"
          clearable
          placeholder="搜索任务名称或执行问题"
          class="list-search"
        >
          <template #prefix><el-icon><Search /></el-icon></template>
        </el-input>
        <el-select v-model="statusFilter" class="list-filter">
          <el-option label="全部状态" value="all" />
          <el-option label="启用中" value="enabled" />
          <el-option label="已停用" value="disabled" />
        </el-select>
        <el-select v-model="frequencyFilter" class="list-filter">
          <el-option label="全部频率" value="all" />
          <el-option label="每天" value="daily" />
          <el-option label="工作日" value="weekdays" />
        </el-select>
        <el-button class="toolbar-end" :icon="Refresh" :loading="store.loading" @click="store.load()">
          刷新
        </el-button>
      </div>

      <div class="list-panel">
        <div class="list-panel-scroll">
          <div class="list-head task-head">
            <span>任务</span>
            <span>频率</span>
            <span>状态</span>
            <span>上次运行</span>
            <span>下次运行</span>
            <span>操作</span>
          </div>

          <div v-for="task in filteredTasks" :key="task.id" class="list-row task-row">
            <div class="list-cell task-main">
              <div class="task-name-line">
                <span class="task-name" :title="task.name">{{ task.name }}</span>
              </div>
              <p class="task-question" :title="task.question">{{ task.question }}</p>
            </div>

            <div class="list-cell">
              <div class="list-cell-strong">{{ frequencyLabel(task.frequency) }}</div>
              <div class="list-cell-sub">{{ task.time }}</div>
            </div>

            <div class="list-cell">
              <span class="state-badge" :class="{ off: !task.enabled }">
                <span>{{ task.enabled ? '启' : '停' }}</span>
                <span>用</span>
              </span>
            </div>

            <div class="list-cell">
              <div class="list-cell-strong">{{ splitTime(task.last_run_at).date }}</div>
              <div class="list-cell-sub">{{ splitTime(task.last_run_at).clock }}</div>
              <el-tooltip
                v-if="task.last_status === 'failed' && task.last_error"
                :content="task.last_error"
                placement="top"
                :show-after="150"
              >
                <el-tag size="small" effect="light" type="danger" class="task-status-tag">
                  失败
                </el-tag>
              </el-tooltip>
              <el-tag
                v-else-if="task.last_status"
                size="small"
                effect="light"
                :type="task.last_status === 'failed' ? 'danger' : 'success'"
                class="task-status-tag"
              >
                {{ lastStatusLabel(task.last_status) }}
              </el-tag>
            </div>

            <div class="list-cell">
              <div class="list-cell-strong">{{ splitTime(task.next_run_at).date }}</div>
              <div class="list-cell-sub">{{ splitTime(task.next_run_at).clock }}</div>
            </div>

            <div class="list-cell list-actions">
              <button class="row-action" type="button" @click="viewReport(task)">
                <el-icon :size="14"><View /></el-icon>查看
              </button>
              <button class="row-action pill" type="button" @click="store.toggle(task)">
                <el-icon :size="14">
                  <VideoPause v-if="task.enabled" />
                  <VideoPlay v-else />
                </el-icon>
                {{ task.enabled ? '停用' : '启用' }}
              </button>
              <button
                class="row-action pill"
                type="button"
                :disabled="!!store.runningId"
                @click="runTaskNow(task)"
              >
                <el-icon :size="14" :class="{ 'is-loading': store.runningId === task.id }">
                  <Loading v-if="store.runningId === task.id" />
                  <VideoPlay v-else />
                </el-icon>
                {{ store.runningId === task.id ? '运行中' : '运行' }}
              </button>
              <button class="row-action" type="button" @click="openEdit(task)">
                <el-icon :size="14"><EditPen /></el-icon>编辑
              </button>
              <button
                class="row-action danger"
                type="button"
                title="删除任务"
                @click="store.remove(task)"
              >
                <el-icon :size="14"><Delete /></el-icon>
              </button>
            </div>
          </div>

          <p v-if="!filteredTasks.length" class="list-empty">
            {{ store.tasks.length ? '没有匹配的任务，试试调整筛选条件' : '暂无定时任务，点击右上角「新建任务」创建。' }}
          </p>
        </div>
      </div>
    </div>

    <el-dialog
      v-model="editorVisible"
      :title="editingId ? '编辑任务' : '新建任务'"
      width="560px"
    >
      <el-form label-position="top" class="task-editor">
        <el-form-item label="任务名称">
          <el-input v-model="draft.name" maxlength="64" placeholder="例如：每日投放日报" />
        </el-form-item>
        <el-form-item label="执行问题">
          <div class="preset-row">
            <el-tag
              v-for="preset in QUESTION_PRESETS"
              :key="preset.question"
              size="small"
              effect="plain"
              class="preset-tag"
              @click="draft.question = preset.question"
            >
              {{ preset.label }}
            </el-tag>
          </div>
          <el-input
            v-model="draft.question"
            type="textarea"
            :rows="3"
            maxlength="500"
            placeholder="例如：生成昨日投放日报"
          />
        </el-form-item>
        <div class="form-grid">
          <el-form-item label="频率">
            <el-select v-model="draft.frequency" class="full-width">
              <el-option label="每天" value="daily" />
              <el-option label="工作日" value="weekdays" />
            </el-select>
          </el-form-item>
          <el-form-item label="执行时间">
            <el-time-select
              v-model="draft.time"
              start="00:00"
              end="23:45"
              step="00:15"
              placeholder="选择时间"
              class="full-width"
            />
          </el-form-item>
        </div>
        <el-form-item>
          <el-switch v-model="draft.enabled" active-text="启用任务" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editorVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveTask">
          {{ editingId ? '保存' : '创建' }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="reportVisible" :title="reportTitle" width="720px">
      <div class="report-dialog-body">
        <el-alert
          v-if="reportError"
          type="error"
          :closable="false"
          show-icon
          :title="`任务运行失败：${reportError}`"
          class="report-error"
        />
        <ReportMarkdown v-if="reportText" :markdown="reportText" />
        <el-empty v-else-if="!reportError" description="该任务暂无可用报告" />
      </div>
    </el-dialog>
  </div>
</template>
