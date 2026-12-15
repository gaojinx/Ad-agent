<script setup lang="ts">
import { computed, onActivated, onMounted, reactive, ref } from 'vue'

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
import { useRouter } from 'vue-router'

import type { ScheduledTask, ScheduledTaskPayload } from '@/api/types'
import { useChatStore } from '@/stores/chat'
import { useTasksStore } from '@/stores/tasks'

const store = useTasksStore()
const chatStore = useChatStore()
const router = useRouter()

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
const frequencyFilter = ref<'all' | 'daily' | 'weekdays' | 'weekly'>('all')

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
const SYNC_SOURCES = [{ value: 'mock_oceanengine', label: '巨量引擎（模拟契约）' }]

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

function openCreate(): void {
  editingId.value = ''
  resetDraft()
  editorVisible.value = true
}

function openEdit(task: ScheduledTask): void {
  editingId.value = task.id
  draft.sync = task.sync ?? null
  draft.name = task.name
  draft.question = task.question
  draft.frequency = task.frequency
  draft.weekday = task.weekday ?? 0
  draft.time = task.time
  draft.enabled = task.enabled
  editorVisible.value = true
}

function onSyncToggle(checked: boolean | string | number): void {
  draft.sync = checked
    ? { source: SYNC_SOURCES[0].value, table_name: '', display_name: '', lookback_days: 7 }
    : null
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
      Object.assign(task, payload)
      if (await store.update(task)) editorVisible.value = false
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
async function runTaskNow(task: ScheduledTask): Promise<void> {
  chatStore.openTaskRun(task)
  void router.push('/chat')
  const result = await store.run(task)
  chatStore.completeTaskRun(result.task, result)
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

// 从任务对话脚本化后返回，重新拉取草稿状态
onActivated(() => {
  if (store.loaded) void store.load()
})
</script>

<template>
  <div class="tasks-view" v-loading="store.loading">
    <div class="tasks-inner">
      <header class="page-head">
        <div class="page-title">
          <h1>定时任务</h1>
          <p>共 {{ store.activeCount }} 个启用中。</p>
        </div>
        <div class="page-actions">
          <el-button type="primary" :icon="Plus" @click="openCreate">新建任务</el-button>
        </div>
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
          <el-option label="每周" value="weekly" />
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
                <el-tooltip
                  content="复制任务标识，可在对话里直接引用"
                  placement="top"
                  :show-after="150"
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

            <div class="list-cell">
              <div class="list-cell-strong">{{ frequencyLabel(task.frequency, task.weekday) }}</div>
              <div class="list-cell-sub">{{ task.time }}</div>
            </div>

            <div class="list-cell">
              <span class="state-badge" :class="{ off: !task.enabled }">
                {{ task.enabled ? '启用' : '停用' }}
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
              <button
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
        <el-form-item>
          <el-checkbox :model-value="!!draft.sync" @update:model-value="onSyncToggle">
            作为数据同步任务（定时从数据源拉数入库，不走问答）
          </el-checkbox>
        </el-form-item>
        <template v-if="draft.sync">
          <div class="form-grid">
            <el-form-item label="数据源">
              <el-select v-model="draft.sync.source" class="full-width">
                <el-option
                  v-for="item in SYNC_SOURCES"
                  :key="item.value"
                  :label="item.label"
                  :value="item.value"
                />
              </el-select>
            </el-form-item>
            <el-form-item label="目标表名（imp_ 前缀）">
              <el-input v-model="draft.sync.table_name" placeholder="例如 oe_daily" maxlength="60" />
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
          启用后直接执行脚本；失败会自动回退智能模式并标记「已回退」。
        </p>
      </div>
      <template #footer>
        <el-button @click="scriptVisible = false">关闭</el-button>
        <el-button
          :loading="store.scriptingId === scriptTask?.id"
          :disabled="!!store.scriptingId"
          @click="regenerateScript"
        >
          重新生成脚本
        </el-button>
        <el-button
          v-if="scriptTask?.execution_mode !== 'script'"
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
  </div>
</template>
