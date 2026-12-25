<script setup lang="ts">
import { computed, onActivated, onMounted, reactive, ref, watch } from 'vue'

import {
  Delete,
  Document,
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
import { useRoute, useRouter } from 'vue-router'

import type { ImportedTableItem, ScheduledTask, ScheduledTaskPayload } from '@/api/types'
import { getImportedTables } from '@/api'
import AsyncState from '@/components/common/AsyncState.vue'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import { can } from '@/utils/permissions'
import { usePreferencesStore } from '@/stores/preferences'
import { useTasksStore } from '@/stores/tasks'

const store = useTasksStore()
const chatStore = useChatStore()
const authStore = useAuthStore()
const preferences = usePreferencesStore()
const router = useRouter()
const route = useRoute()
/** 任务脚本通道会在服务端执行 Python，仅超级管理员可用（与后端 403 校验保持一致） */
const canUseScript = computed(() => authStore.isSuperAdmin || !authStore.authEnabled)

/** 常用执行问题预设，点击填入输入框 */
const QUESTION_PRESETS = [
  { label: '昨日投放日报', question: '生成昨日投放日报' },
  { label: '异常巡检', question: '最近 7 天有没有线索成本异常的计划' },
  { label: '渠道对比', question: '最近 7 天各渠道的消耗和线索成本对比' },
]

const TASK_DRAFT_KEY = 'ad-agent:task-draft'

const keyword = ref('')
const statusFilter = ref<'all' | 'enabled' | 'disabled'>('all')
const frequencyFilter = ref<'all' | 'daily' | 'weekdays' | 'weekly'>('all')

/** 管理员能看到全部账号任务：归属账号列 + 筛选让「谁的任务」一目了然（M05） */
const seesAllTasks = computed(() => can(authStore, 'seeAllTasks'))
const ownerFilter = ref('all')

/** 归属账号下拉：来自当前任务列表里出现过的账号（按 owner_id 去重） */
const ownerOptions = computed(() => {
  const seen = new Map<string, { value: string; label: string }>()
  for (const task of store.tasks) {
    const name = (task.owner_name || '').trim()
    const key = task.owner_id || name || '-'
    if (!seen.has(key)) seen.set(key, { value: key, label: name || key || '未归属' })
  }
  return [...seen.values()]
})

function ownerLabelOf(task: ScheduledTask): string {
  const name = (task.owner_name || '').trim()
  return name || task.owner_id || '本机'
}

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
    const matchOwner =
      !seesAllTasks.value ||
      ownerFilter.value === 'all' ||
      (task.owner_id || '') === ownerFilter.value
    return matchKeyword && matchStatus && matchFrequency && matchOwner
  })
})

const headerSummary = computed(() => {
  if (store.loaded) return `共 ${store.activeCount} 个启用中。`
  if (store.loadError) return '任务列表加载失败'
  return '正在加载任务…'
})

const editorVisible = ref(false)
const editingId = ref('')
const saving = ref(false)

const scriptVisible = ref(false)
const scriptTaskId = ref('')
const scriptTask = computed(
  () => store.tasks.find((item) => item.id === scriptTaskId.value) ?? null,
)

function openScript(task: ScheduledTask): void {
  scriptTaskId.value = task.id
  scriptVisible.value = true
}

/** 没有脚本：跳到任务对话，让 AI 按任务问题生成；已有草稿：打开预览。 */
function scriptizeTask(task: ScheduledTask): void {
  if (!canUseScript.value) {
    ElMessage.warning('任务脚本通道仅超级管理员可用')
    return
  }
  if (task.script) {
    openScript(task)
    return
  }
  chatStore.navigateTaskScriptize(task)
}

async function confirmScriptMode(): Promise<void> {
  if (!scriptTask.value) return
  if (await store.changeMode(scriptTask.value, 'script')) scriptVisible.value = false
}

async function switchSmartMode(): Promise<void> {
  if (!scriptTask.value) return
  if (await store.changeMode(scriptTask.value, 'smart')) scriptVisible.value = false
}

async function regenerateScript(): Promise<void> {
  if (!scriptTask.value) return
  const updated = await store.generateScript(scriptTask.value)
  if (updated) scriptTaskId.value = updated.id
}

const draft = reactive<ScheduledTaskPayload>({
  name: '',
  question: '',
  frequency: 'daily',
  weekday: 0,
  time: '09:00',
  enabled: true,
  sync: null,
})

/** 数据源同步配置（创建后需在任务卡切到「数据同步」通道才会按 sync 执行） */
const SYNC_SOURCES = [
  { value: 'mock_oceanengine', label: '巨量引擎（模拟契约）' },
  { value: 'oceanengine', label: '巨量引擎（真实 API）' },
  { value: 'bilibili', label: '哔哩哔哩 MAPI' },
]

/** 已导入的表，作为同步任务目标表的候选 */
const syncTables = ref<ImportedTableItem[]>([])

async function loadSyncTables(): Promise<void> {
  try {
    syncTables.value = (await getImportedTables()).items
  } catch {
    syncTables.value = []
  }
}

/** 选表时把展示名、回看天数一起带出来，表名仍可手输 */
function onSyncTableChange(tableName: string): void {
  if (!draft.sync) return
  const target = syncTables.value.find((item) => item.table_name === tableName)
  if (target && !(draft.sync.display_name ?? '').trim()) {
    draft.sync.display_name = target.display_name || target.table_name
  }
}

const WEEKDAY_OPTIONS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']

function frequencyLabel(frequency: ScheduledTask['frequency'], weekday?: number): string {
  if (frequency === 'weekdays') return '工作日'
  if (frequency === 'weekly') return `每周${WEEKDAY_OPTIONS[weekday ?? 0]}`
  return '每天'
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
  draft.sync = null
  draft.name = ''
  draft.question = ''
  draft.frequency = 'daily'
  draft.weekday = 0
  draft.time = '09:00'
  draft.enabled = true
}

/** 从问题里去掉客套动词，作为任务名默认值。 */
function autoNameFromQuestion(question: string): string {
  const text = question
    .trim()
    .replace(/^(帮我|请|麻烦|给我|看看|看下|看一下|生成|做一份|出一份|输出)+/g, '')
    .replace(/[。！？，、,.!?；;]+$/g, '')
    .replace(/\s+/g, ' ')
  return text.length > 20 ? text.slice(0, 20) : text
}

/** 问题描述里带了节奏（日报/周报/工作日），就顺手把频率与时间改对。 */
function autoScheduleFromQuestion(question: string): void {
  if (editingId.value) return
  if (draft.frequency !== 'daily' || draft.time !== '09:00') return
  if (/周报|每周|按周/.test(question)) {
    draft.frequency = 'weekly'
    draft.weekday = 0
  } else if (/工作日/.test(question)) {
    draft.frequency = 'weekdays'
  }
}

/** 只在用户还没手填名称时补默认名，不覆盖已有输入。 */
function onQuestionBlur(): void {
  const question = draft.question.trim()
  if (!question) return
  if (!draft.name.trim() || draft.name === '定时分析任务') {
    draft.name = autoNameFromQuestion(question)
  }
  autoScheduleFromQuestion(question)
}

function applyPreset(preset: { label: string; question: string }): void {
  draft.question = preset.question
  if (!draft.name.trim()) draft.name = preset.label
  autoScheduleFromQuestion(preset.question)
}

function openCreate(): void {
  editingId.value = ''
  resetDraft()
  void loadSyncTables()
  editorVisible.value = true
}

function openEdit(task: ScheduledTask): void {
  editingId.value = task.id
  // 深拷贝同步配置：引用赋值会让弹窗里的编辑直接改 store，取消保存也留下脏数据
  draft.sync = task.sync ? JSON.parse(JSON.stringify(task.sync)) : null
  draft.name = task.name
  draft.question = task.question
  draft.frequency = task.frequency
  draft.weekday = task.weekday ?? 0
  draft.time = task.time
  draft.enabled = task.enabled
  if (draft.sync) void loadSyncTables()
  editorVisible.value = true
}

function onSyncToggle(checked: boolean | string | number): void {
  draft.sync = checked
    ? { source: SYNC_SOURCES[0].value, table_name: '', display_name: '', lookback_days: 7 }
    : null
  if (draft.sync && !syncTables.value.length) void loadSyncTables()
}

function onSyncSourceChange(source: string | number | boolean): void {
  if (!draft.sync) return
  if (source === 'bilibili' && !draft.sync.table_name.trim()) {
    draft.sync.table_name = 'imp_bilibili'
    if (!(draft.sync.display_name ?? '').trim()) draft.sync.display_name = '哔哩哔哩投放日报'
  }
}

function validateDraft(): string | null {
  if (!draft.name.trim()) return '任务名称不能为空'
  if (!draft.question.trim()) return '执行问题不能为空'
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(draft.time)) return '执行时间格式应为 HH:MM'
  if (draft.sync && !draft.sync.table_name.trim()) return '数据同步任务需要填写目标表名'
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
      weekday: draft.weekday ?? 0,
      time: draft.time,
      enabled: draft.enabled,
      sync: draft.sync,
    }
    if (editingId.value) {
      const task = store.tasks.find((item) => item.id === editingId.value)
      if (!task) return
      // 不预先 Object.assign 改 store：保存失败/校验失败时列表不留下未保存的脏数据
      if (await store.update({ ...task, ...payload })) editorVisible.value = false
    } else if (await store.create(payload)) {
      editorVisible.value = false
    }
  } finally {
    saving.value = false
  }
}

function taskCodeOf(task: ScheduledTask): string {
  return task.code || '#-'
}

async function copyTaskCode(task: ScheduledTask): Promise<void> {
  const code = taskCodeOf(task)
  try {
    await navigator.clipboard.writeText(code)
    ElMessage.success(`任务标识 ${code} 已复制，可在对话里直接引用`)
  } catch {
    ElMessage.error('复制失败，请手动选择任务标识')
  }
}

/** 查看：进入该任务专属对话，展示最近一次运行报告。 */
function viewTaskConversation(task: ScheduledTask): void {
  const latest = store.tasks.find((item) => item.id === task.id) ?? task
  chatStore.openTaskReport(latest)
  void router.push('/chat')
}

/** 运行：先进入任务对话显示运行中，执行结束后原地刷新报告。 */
async function runTaskNow(
  task: ScheduledTask,
  options?: { date_start: string; date_end: string },
): Promise<void> {
  chatStore.openTaskRun(task)
  void router.push('/chat')
  const result = await store.run(task, options)
  chatStore.completeTaskRun(result.task, result)
}

/** 本地日期字符串（YYYY-MM-DD），用于补数默认区间 */
function localDateText(daysAgo: number): string {
  const d = new Date()
  d.setHours(12, 0, 0, 0)
  d.setDate(d.getDate() - daysAgo)
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

function disableFutureDate(value: Date): boolean {
  const today = new Date()
  today.setHours(23, 59, 59, 999)
  return value.getTime() > today.getTime()
}

const backfillVisible = ref(false)
const backfillTaskId = ref('')
const backfillStart = ref('')
const backfillEnd = ref('')
const backfillTask = computed(
  () => store.tasks.find((item) => item.id === backfillTaskId.value) ?? null,
)

const BACKFILL_PRESETS = [
  { days: 3, label: '最近 3 天' },
  { days: 7, label: '最近 7 天' },
  { days: 30, label: '最近 30 天' },
]

/** 补数区间按自然日计算（含起止两天）；报表通常 T+1，默认补到昨天 */
const backfillDays = computed(() => {
  if (!backfillStart.value || !backfillEnd.value || backfillStart.value > backfillEnd.value) return 0
  const start = new Date(`${backfillStart.value}T00:00:00`).getTime()
  const end = new Date(`${backfillEnd.value}T00:00:00`).getTime()
  if (!Number.isFinite(start) || !Number.isFinite(end)) return 0
  return Math.round((end - start) / 86400000) + 1
})

const backfillError = computed(() => {
  if (!backfillStart.value || !backfillEnd.value) return '请选择补数的开始日期和结束日期'
  if (backfillStart.value > backfillEnd.value) return '开始日期不能晚于结束日期'
  if (backfillDays.value > 90) return '单次补数最多 90 天，请分段补数'
  return ''
})

const activeBackfillPreset = computed(() => {
  if (!backfillStart.value || !backfillEnd.value) return 0
  return (
    BACKFILL_PRESETS.find(
      (preset) =>
        backfillStart.value === localDateText(preset.days) &&
        backfillEnd.value === localDateText(1),
    )?.days ?? 0
  )
})

function setBackfillPreset(days: number): void {
  backfillStart.value = localDateText(days)
  backfillEnd.value = localDateText(1)
}

function openBackfill(task: ScheduledTask): void {
  backfillTaskId.value = task.id
  setBackfillPreset(7)
  backfillVisible.value = true
}

async function submitBackfill(): Promise<void> {
  if (!backfillTask.value || backfillError.value) {
    if (backfillError.value) ElMessage.warning(backfillError.value)
    return
  }
  const task = backfillTask.value
  const options = { date_start: backfillStart.value, date_end: backfillEnd.value }
  backfillVisible.value = false
  await runTaskNow(task, options)
}

/** 读取问数页「设为定时任务」带入的草稿，打开即预填 */
function consumeTaskDraft(): boolean {
  try {
    const raw = window.sessionStorage.getItem(TASK_DRAFT_KEY)
    if (!raw) return false
    window.sessionStorage.removeItem(TASK_DRAFT_KEY)
    const draftData = JSON.parse(raw) as {
      name?: string
      question?: string
      frequency?: string
      time?: string
      weekday?: number
    }
    if (draftData.question?.trim()) {
      resetDraft()
      draft.name = (draftData.name ?? '').slice(0, 64) || '定时分析任务'
      draft.question = draftData.question.trim().slice(0, 500)
      // 自动化内置模板（M06）：带上频率 / 时间 / 星期，建任务时直接沿用
      if (
        draftData.frequency === 'daily' ||
        draftData.frequency === 'weekdays' ||
        draftData.frequency === 'weekly'
      ) {
        draft.frequency = draftData.frequency
      }
      if (draftData.time && /^([01]\d|2[0-3]):[0-5]\d$/.test(draftData.time)) {
        draft.time = draftData.time
      }
      if (typeof draftData.weekday === 'number' && draftData.weekday >= 0 && draftData.weekday <= 6) {
        draft.weekday = draftData.weekday
      }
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
  const seen = Array.isArray(preferences.prefs.notified_task_failures)
    ? preferences.prefs.notified_task_failures
    : []
  const fresh = failed.filter((task) => !seen.includes(task.id))
  for (const task of fresh) {
    // M06：点击任务失败通知直达任务报告（TasksView?report=<taskId>）
    chatStore.pushNotice(
      'error',
      `定时任务「${task.name}」运行失败`,
      task.last_error || '执行失败，请查看任务详情',
      {
        entityType: 'task',
        entityId: task.id,
        route: `/tasks?report=${encodeURIComponent(task.id)}`,
        actions: [
          { key: 'handle', label: '查看报告' },
          { key: 'snooze', label: '稍后提醒' },
          { key: 'dismiss', label: '忽略' },
        ],
      },
    )
  }
  // 仍失败的保留已提醒标记，已恢复成功的不保留（下次再失败会重新提醒）
  const stillFailed = failed.map((task) => task.id)
  const next = [...new Set([...seen.filter((id) => stillFailed.includes(id)), ...stillFailed])]
  if (JSON.stringify(next) !== JSON.stringify(seen)) {
    preferences.set({ notified_task_failures: next })
  }
}

/** 从通知跳转：?report=<taskId> 加载完成后打开对应任务报告（M06） */
async function openNotificationReport(): Promise<void> {
  const wanted = typeof route.query.report === 'string' ? route.query.report : ''
  if (!wanted) return
  if (!store.loaded) await store.load()
  const task = store.tasks.find((item) => item.id === wanted)
  if (task) viewTaskConversation(task)
}

onMounted(() => {
  const hasDraft = consumeTaskDraft()
  void store.load().then(notifyFailedTasks).then(() => openNotificationReport())
  if (hasDraft) {
    editingId.value = ''
    editorVisible.value = true
  }
})

watch(
  () => route.query.report,
  () => void openNotificationReport(),
)

// 从任务对话脚本化后返回，重新拉取草稿状态
onActivated(() => {
  if (store.loaded) void store.load()
})
</script>

<template>
  <div class="tasks-view" v-loading="store.loading && store.loaded">
    <div class="tasks-inner">
      <header class="page-head">
        <div class="page-title">
          <h1>定时任务</h1>
          <p>{{ headerSummary }}</p>
        </div>
        <div class="page-actions">
          <el-button type="primary" :icon="Plus" @click="openCreate">新建任务</el-button>
        </div>
      </header>

      <div v-if="store.loading && !store.loaded" class="list-panel">
        <AsyncState variant="loading" title="正在加载定时任务…" />
      </div>
      <div v-else-if="store.loadError && !store.loaded" class="list-panel">
        <AsyncState
          variant="error"
          title="定时任务加载失败"
          :description="store.loadError"
          @retry="store.load()"
        />
      </div>
      <template v-else>
      <div class="list-toolbar">
        <el-input
          v-model="keyword"
          clearable
          placeholder="搜索任务名称或执行问题"
          class="list-search"
        >
          <template #prefix><el-icon><Search /></el-icon></template>
        </el-input>
        <el-select
          v-if="seesAllTasks && ownerOptions.length > 1"
          v-model="ownerFilter"
          class="list-filter"
          title="按归属账号筛选任务"
        >
          <el-option label="全部账号" value="all" />
          <el-option
            v-for="item in ownerOptions"
            :key="item.value"
            :label="`账号：${item.label}`"
            :value="item.value"
          />
        </el-select>
        <el-select v-model="statusFilter" class="list-filter">
          <el-option label="全部状态" value="all" />
          <el-option label="启用中" value="enabled" />
          <el-option label="已停用" value="disabled" />
        </el-select>
        <el-select v-model="frequencyFilter" class="list-filter">
          <el-option label="全部频率" value="all" />
          <el-option label="每天" value="daily" />
          <el-option label="工作日" value="weekdays" />
          <el-option label="每周" value="weekly" />
        </el-select>
        <el-button class="toolbar-end" :loading="store.loading" @click="store.load()">
          <el-icon><Refresh /></el-icon>刷新
        </el-button>
      </div>

      <AsyncState
        v-if="store.loadError"
        inline
        variant="error"
        title="刷新失败，显示的是上次加载的任务"
        :description="store.loadError"
        @retry="store.load()"
      />

      <div class="list-panel">
        <div class="list-panel-scroll">
          <div class="list-head task-head" :class="{ 'task-owner-cols': seesAllTasks }">
            <span>任务</span>
            <span v-if="seesAllTasks" class="task-owner-col">归属账号</span>
            <span>频率</span>
            <span>状态</span>
            <span>上次运行</span>
            <span>下次运行</span>
            <span>操作</span>
          </div>

          <div
            v-for="task in filteredTasks"
            :key="task.id"
            class="list-row task-row"
            :class="{ 'task-owner-cols': seesAllTasks }"
          >
            <div class="list-cell task-main">
              <div class="task-name-line">
                <el-tooltip
                  content="复制任务标识，可在对话里直接引用"
                  placement="top"
                  :show-after="0"
                  :enterable="false"
                  :hide-after="0"
                >
                  <button
                    class="task-code"
                    type="button"
                    :aria-label="`复制任务标识 ${taskCodeOf(task)}`"
                    @click.stop="copyTaskCode(task)"
                  >
                    {{ taskCodeOf(task) }}
                  </button>
                </el-tooltip>
                <span class="task-name" :title="task.name">{{ task.name }}</span>
                <span
                  v-if="task.execution_mode === 'script'"
                  class="task-script-badge active"
                  title="始终执行固定 Python 脚本"
                >
                  Python
                </span>
                <span
                  v-else-if="task.script"
                  class="task-script-badge"
                  title="Python 脚本草稿待确认"
                >
                  Python 草稿
                </span>
                <span
                  v-if="task.last_execution === 'script_fallback'"
                  class="task-script-badge warn"
                  title="上次脚本执行失败，已自动回退智能模式"
                >
                  已回退
                </span>
              </div>
              <p class="task-question" :title="task.question">{{ task.question }}</p>
            </div>

            <div v-if="seesAllTasks" class="list-cell task-owner-cell" data-label="归属账号">
              <span class="task-owner-name" :title="`任务归属：${ownerLabelOf(task)}`">
                {{ ownerLabelOf(task) }}
              </span>
            </div>

            <div class="list-cell" data-label="频率">
              <div class="list-cell-strong">{{ frequencyLabel(task.frequency, task.weekday) }}</div>
              <div class="list-cell-sub">{{ task.time }}</div>
            </div>

            <div class="list-cell" data-label="状态">
              <span class="state-badge" :class="{ off: !task.enabled }">
                {{ task.enabled ? '启用' : '停用' }}
              </span>
            </div>

            <div class="list-cell" data-label="上次运行">
              <div class="list-cell-strong">{{ splitTime(task.last_run_at).date }}</div>
              <div class="list-cell-sub">{{ splitTime(task.last_run_at).clock }}</div>
              <el-tooltip
                v-if="task.last_status === 'failed' && task.last_error"
                :content="task.last_error"
                placement="top"
                :show-after="0"
                :enterable="false"
                :hide-after="0"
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

            <div class="list-cell" data-label="下次运行">
              <div class="list-cell-strong">{{ splitTime(task.next_run_at).date }}</div>
              <div class="list-cell-sub">{{ splitTime(task.next_run_at).clock }}</div>
            </div>

            <div class="list-cell list-actions">
              <button
                v-if="canUseScript"
                class="row-action script"
                type="button"
                :title="task.script ? '查看并确认 Python 脚本' : '在对话里把任务固化成 Python 脚本'"
                :disabled="store.scriptingId === task.id"
                @click="scriptizeTask(task)"
              >
                <el-icon :size="14" :class="{ 'is-loading': store.scriptingId === task.id }">
                  <Loading v-if="store.scriptingId === task.id" />
                  <Document v-else />
                </el-icon>
                {{ task.script ? '脚本' : '脚本化' }}
              </button>
              <button
                v-if="task.sync"
                class="row-action"
                type="button"
                :class="{ sync: task.execution_mode !== 'sync' }"
                :title="task.execution_mode === 'sync'
                  ? `数据同步任务（已同步到 ${task.sync_last_date || '尚未同步'}），点击切回智能模式`
                  : '已配置数据源同步，点击启用同步通道'"
                :disabled="store.modeBusy === task.id"
                @click="store.changeMode(task, task.execution_mode === 'sync' ? 'smart' : 'sync')"
              >
                <el-icon :size="14"><Refresh /></el-icon>
                {{ task.execution_mode === 'sync' ? `同步·${task.sync_last_date?.slice(5) || '待跑'}` : '启用同步' }}
              </button>
              <button
                v-if="task.sync"
                class="row-action"
                type="button"
                title="指定日期区间重新拉取并写回（不改变同步水位）"
                :disabled="!!store.runningId || store.modeBusy === task.id"
                @click="openBackfill(task)"
              >
                <el-icon :size="14"><Refresh /></el-icon>补数
              </button>
              <button
                class="row-action"
                type="button"
                title="在对话中查看任务报告"
                @click="viewTaskConversation(task)"
              >
                <el-icon :size="14"><View /></el-icon>查看
              </button>
              <button
                class="row-action pill"
                type="button"
                :disabled="store.togglingId === task.id"
                @click="store.toggle(task)"
              >
                <el-icon :size="14">
                  <Loading v-if="store.togglingId === task.id" class="is-loading" />
                  <VideoPause v-else-if="task.enabled" />
                  <VideoPlay v-else />
                </el-icon>
                {{
                  store.togglingId === task.id
                    ? '处理中'
                    : task.enabled
                      ? '停用'
                      : '启用'
                }}
              </button>
              <button
                class="row-action pill"
                type="button"
                title="立即运行并进入任务对话"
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

          <AsyncState
            v-if="!filteredTasks.length"
            variant="empty"
            :title="store.tasks.length ? '没有匹配的任务' : '暂无定时任务'"
            :description="
              store.tasks.length
                ? '换个关键词，或调整状态与频率筛选试试。'
                : '点击右上角「新建任务」，让常用分析每天自动生成报告。'
            "
          />
        </div>
      </div>
      </template>
    </div>

    <el-dialog
      v-model="editorVisible"
      :title="editingId ? '编辑任务' : '新建任务'"
      width="560px"
      append-to-body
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
              @click="applyPreset(preset)"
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
            @blur="onQuestionBlur"
          />
        </el-form-item>
        <el-form-item>
          <el-checkbox :model-value="!!draft.sync" @update:model-value="onSyncToggle">
            作为数据同步任务（定时从数据源拉数入库，不走问答）
          </el-checkbox>
        </el-form-item>
        <template v-if="draft.sync">
          <div class="form-grid">
            <el-form-item label="数据源">
              <el-select v-model="draft.sync.source" class="full-width" @change="onSyncSourceChange">
                <el-option
                  v-for="item in SYNC_SOURCES"
                  :key="item.value"
                  :label="item.label"
                  :value="item.value"
                />
              </el-select>
            </el-form-item>
            <el-form-item label="目标表名（imp_ 前缀）">
              <el-select
                v-model="draft.sync.table_name"
                class="full-width"
                filterable
                allow-create
                default-first-option
                clearable
                placeholder="选择已导入的表，或直接输入表名"
                @change="onSyncTableChange"
              >
                <el-option
                  v-for="item in syncTables"
                  :key="item.table_name"
                  :label="`${item.display_name || item.table_name} · ${item.table_name}（${item.row_count} 行）`"
                  :value="item.table_name"
                />
              </el-select>
            </el-form-item>
          </div>
          <div class="form-grid">
            <el-form-item label="展示名（可选）">
              <el-input v-model="draft.sync.display_name" placeholder="例如 巨量引擎日报" maxlength="64" />
            </el-form-item>
            <el-form-item label="回看天数">
              <el-input-number
                v-model="draft.sync.lookback_days"
                :min="1"
                :max="30"
                controls-position="right"
                class="full-width"
              />
            </el-form-item>
          </div>
        </template>
        <div class="form-grid">
          <el-form-item label="频率">
            <el-select v-model="draft.frequency" class="full-width">
              <el-option label="每天" value="daily" />
              <el-option label="工作日" value="weekdays" />
              <el-option label="每周" value="weekly" />
            </el-select>
          </el-form-item>
          <el-form-item v-if="draft.frequency === 'weekly'" label="星期">
            <el-select v-model="draft.weekday" class="full-width">
              <el-option
                v-for="(label, index) in WEEKDAY_OPTIONS"
                :key="label"
                :label="label"
                :value="index"
              />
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

    <el-dialog
      v-model="scriptVisible"
      title="任务脚本 · Python"
      width="760px"
      append-to-body
      class="task-script-dialog"
    >
      <div v-if="scriptTask" class="script-panel">
        <div class="script-head">
          <div class="script-title">
            <span class="task-code">{{ taskCodeOf(scriptTask) }}</span>
            <strong>{{ scriptTask.name }}</strong>
          </div>
          <div class="script-tags">
            <el-tag
              size="small"
              effect="light"
              :type="scriptTask.execution_mode === 'script' ? 'success' : 'info'"
            >
              {{ scriptTask.execution_mode === 'script' ? '脚本通道' : '智能模式' }}
            </el-tag>
            <el-tag
              v-if="scriptTask.script_status === 'failed'"
              size="small"
              effect="light"
              type="danger"
            >
              校验失败
            </el-tag>
          </div>
        </div>

        <el-alert
          v-if="scriptTask.script_error"
          :title="scriptTask.script_error"
          type="error"
          :closable="false"
          show-icon
          class="script-error"
        />

        <div class="script-meta">
          <div class="script-meta-item">
            <span>脚本类型</span>
            <strong>Python run(ctx)</strong>
          </div>
          <div class="script-meta-item">
            <span>日期规则</span>
            <strong>按任务问题解析相对日期</strong>
          </div>
          <div class="script-meta-item">
            <span>验证范围</span>
            <strong>
              {{ scriptTask.script?.date_start || '-' }} ~ {{ scriptTask.script?.date_end || '-' }}
            </strong>
          </div>
          <div class="script-meta-item">
            <span>验证行数</span>
            <strong>{{ scriptTask.script?.sample_rows ?? 0 }}</strong>
          </div>
        </div>

        <div class="script-columns">
          <span class="script-label">输出列</span>
          <el-tag
            v-for="column in scriptTask.script?.columns ?? []"
            :key="column"
            size="small"
            effect="plain"
          >
            {{ column }}
          </el-tag>
        </div>

        <div class="script-code">
          <div class="script-code-head">Python 脚本</div>
          <pre>{{ scriptTask.script?.code }}</pre>
        </div>

        <div v-if="scriptTask.script?.sample_report" class="script-report">
          <div class="script-code-head">本次验证报告</div>
          <pre>{{ scriptTask.script?.sample_report }}</pre>
        </div>

        <p class="script-hint">
          启用后每次运行只执行脚本文件取数输出结果，AI 只根据脚本输出做分析判断生成报告；
          脚本失败会自动回退智能模式并标记「已回退」。
        </p>
      </div>
      <template #footer>
        <el-button @click="scriptVisible = false">关闭</el-button>
        <el-button
          v-if="canUseScript"
          :loading="store.scriptingId === scriptTask?.id"
          :disabled="!!store.scriptingId"
          @click="regenerateScript"
        >
          重新生成脚本
        </el-button>
        <el-button
          v-if="canUseScript && scriptTask?.execution_mode !== 'script'"
          type="primary"
          :loading="store.modeBusy === scriptTask?.id"
          :disabled="scriptTask?.script_status !== 'ready'"
          @click="confirmScriptMode"
        >
          确认切换为脚本通道
        </el-button>
        <el-button
          v-else
          :loading="store.modeBusy === scriptTask?.id"
          @click="switchSmartMode"
        >
          切回智能模式
        </el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="backfillVisible"
      title="手动补数"
      width="min(460px, 94vw)"
      append-to-body
    >
      <div v-if="backfillTask" class="backfill-form">
        <div class="backfill-head">
          <p class="backfill-task-name">{{ backfillTask.name }}</p>
          <span class="backfill-watermark">
            当前水位 {{ backfillTask.sync_last_date || '尚未同步' }} · 补数后保持不变
          </span>
        </div>
        <p class="backfill-hint">
          按指定日期区间重新从数据源拉取并幂等写回目标表；只覆盖所选日期的数据，数据源报表通常为 T+1，建议补到昨天。
        </p>

        <div class="backfill-presets" role="group" aria-label="快捷区间">
          <button
            v-for="preset in BACKFILL_PRESETS"
            :key="preset.days"
            type="button"
            class="backfill-preset"
            :class="{ active: activeBackfillPreset === preset.days }"
            @click="setBackfillPreset(preset.days)"
          >
            {{ preset.label }}
          </button>
        </div>

        <div class="backfill-range">
          <el-date-picker
            v-model="backfillStart"
            type="date"
            value-format="YYYY-MM-DD"
            format="YYYY-MM-DD"
            placeholder="开始日期"
            :disabled-date="disableFutureDate"
            aria-label="开始日期"
            class="backfill-date"
          />
          <span class="backfill-sep">至</span>
          <el-date-picker
            v-model="backfillEnd"
            type="date"
            value-format="YYYY-MM-DD"
            format="YYYY-MM-DD"
            placeholder="结束日期"
            :disabled-date="disableFutureDate"
            aria-label="结束日期"
            class="backfill-date"
          />
        </div>

        <p v-if="backfillError" class="backfill-error" role="alert">{{ backfillError }}</p>
        <p v-else class="backfill-summary">
          将补数 <strong>{{ backfillDays }} 天</strong>：{{ backfillStart }} ~ {{ backfillEnd }}
          <span class="backfill-summary-sub">（最多 90 天；空窗口不会推进水位）</span>
        </p>
        <p class="backfill-note">开始后会跳到任务对话并显示本次补数报告。</p>
      </div>
      <template #footer>
        <el-button @click="backfillVisible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="store.runningId === backfillTaskId"
          :disabled="!!backfillError || !!store.runningId"
          @click="submitBackfill"
        >
          开始补数
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
/* 窄屏把任务表改成卡片：状态、时间和操作不再藏在横向滚动里 */
.backfill-form {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.backfill-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.backfill-task-name {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--text);
}
.backfill-watermark {
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--app-bg);
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.6;
  white-space: nowrap;
}
.backfill-hint,
.backfill-note {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--muted);
}
.backfill-note {
  font-size: 12px;
}
.backfill-presets {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.backfill-preset {
  padding: 5px 10px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.4;
  cursor: pointer;
  transition: background 0.16s ease, color 0.16s ease, border-color 0.16s ease;
}
.backfill-preset:hover {
  color: var(--text);
  border-color: color-mix(in srgb, var(--brand) 36%, var(--border));
}
.backfill-preset.active {
  color: var(--brand);
  border-color: color-mix(in srgb, var(--brand) 40%, var(--border));
  background: var(--brand-soft);
  font-weight: 600;
}
.backfill-range {
  display: flex;
  align-items: center;
  gap: 8px;
}
.backfill-date {
  flex: 1;
  width: auto;
  min-width: 0;
}
.backfill-sep {
  flex: none;
  font-size: 12px;
  color: var(--muted);
}
.backfill-summary,
.backfill-error {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.6;
}
.backfill-summary {
  color: var(--text);
}
.backfill-summary strong {
  color: var(--brand);
}
.backfill-summary-sub {
  color: var(--muted);
  font-size: 12px;
}
.backfill-error {
  color: #b91c1c;
}

@media (max-width: 480px) {
  .backfill-range {
    flex-direction: column;
    align-items: stretch;
    gap: 6px;
  }
  .backfill-date {
    width: 100%;
  }
  .backfill-sep {
    display: none;
  }
}

@media (max-width: 768px) {
  .task-head {
    display: none;
  }

  .task-row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
    gap: 10px 14px;
    align-items: start;
    min-width: 0;
    padding: 14px;
  }

  .task-row .task-main {
    grid-column: 1 / -1;
  }

  .task-row .list-cell[data-label]::before {
    display: block;
    margin-bottom: 3px;
    color: var(--muted);
    font-size: 11px;
    font-weight: 600;
    content: attr(data-label);
  }

  .task-row .task-name {
    overflow-wrap: anywhere;
    white-space: normal;
  }

  .task-row .list-actions {
    grid-column: 1 / -1;
    margin-top: 2px;
    padding-top: 10px;
    border-top: 1px solid var(--border-muted);
    gap: 4px;
  }

  .task-row .row-action {
    min-height: 34px;
    padding: 6px 10px;
    font-size: 13px;
  }

  .task-row .task-status-tag {
    margin-top: 4px;
  }
}
</style>
