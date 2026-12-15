<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'

import { Check, Close, Document, Loading, Paperclip, Picture, Plus, Search, Top } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import { getImportedTables, getKnowledge, getSkills } from '@/api'
import type {
  AttachmentKind,
  AttachmentMeta,
  ChatReference,
  ImportedTableItem,
  KnowledgeItem,
  QuoteRef,
  ScheduledTask,
  SkillItem,
  ThinkingMode,
} from '@/api/types'
import { useHealthStore } from '@/stores/health'
import { useTasksStore } from '@/stores/tasks'

const props = defineProps<{
  loading: boolean
  /** 外部填充输入框（欢迎页示例 / 编辑重发）；ts 变化触发重新填充 */
  prefill?: { text: string; ts: number } | null
  /** 从回答工具栏引用的一条问答，提交时由父组件带入上下文 */
  quote?: QuoteRef | null
}>()
const emit = defineEmits<{
  (
    event: 'submit',
    question: string,
    attachments: AttachmentMeta[],
    references: ChatReference[],
    thinkingMode: ThinkingMode,
  ): void
  (event: 'remove-quote'): void
}>()

const MAX_FILES = 5
const MAX_SIZE = 10 * 1024 * 1024
const DOC_EXTENSIONS = ['pdf', 'doc', 'docx', 'xls', 'xlsx', 'csv', 'txt', 'md', 'json']
const ACCEPT = 'image/*,.pdf,.doc,.docx,.xls,.xlsx,.csv,.txt,.md,.json'

const text = ref('')
const attachments = ref<AttachmentMeta[]>([])
const fileInput = ref<HTMLInputElement | null>(null)
const inputRef = ref<{ focus: () => void } | null>(null)
const dragging = ref(false)
const healthStore = useHealthStore()

/* ---------- 回答模式：快速 / 深度思考 / 自动（记住上次选择） ---------- */
const THINKING_MODE_KEY = 'ad-agent:thinking-mode'
const THINKING_MODES: { value: ThinkingMode; label: string; hint: string }[] = [
  { value: 'fast', label: '快速', hint: '直接作答，不产生思考 token，速度最快' },
  { value: 'deep', label: '深度思考', hint: '先推理再作答，归因和对比更充分，耗时更长' },
  { value: 'auto', label: '自动', hint: '由模型按问题难度与数据复杂度决定，必要时中途升级' },
]
// 归因、对比、诊断类问题开深度思考收益最大，命中时在快速模式下给一次轻提示
const DEEP_HINT_PATTERN = /归因|原因|为什么|咋回事|对比|诊断|异常|排查|哪个计划|决策|策略|优化建议/

function loadThinkingMode(): ThinkingMode {
  try {
    const saved = window.localStorage.getItem(THINKING_MODE_KEY)
    return saved === 'deep' || saved === 'auto' ? saved : 'fast'
  } catch {
    return 'fast'
  }
}

const thinkingMode = ref<ThinkingMode>(loadThinkingMode())
const deepSuggested = computed(
  () => thinkingMode.value === 'fast' && DEEP_HINT_PATTERN.test(text.value),
)
const thinkingHint = computed(() => {
  const current = THINKING_MODES.find((item) => item.value === thinkingMode.value)
  const base = current?.hint ?? ''
  // 快速模式下命中归因/对比问句时，在提示里给一句切换建议，不打断输入
  return deepSuggested.value ? `${base}；这类问题可切到深度思考` : base
})

function setThinkingMode(mode: ThinkingMode): void {
  if (thinkingMode.value === mode) return
  thinkingMode.value = mode
  try {
    window.localStorage.setItem(THINKING_MODE_KEY, mode)
  } catch {
    /* 隐私模式下写不进去，仅本次会话生效 */
  }
  focusInput()
}

/* ---------- 引用：技能 / 知识 / 指标口径 / 数据表 / 定时任务 ---------- */
const MAX_REFS = 6
const references = ref<ChatReference[]>([])
const menuOpen = ref(false)
const refQuery = ref('')
const skills = ref<SkillItem[]>([])
const skillsLoading = ref(false)
const skillsLoaded = ref(false)
const knowledgeDocs = ref<KnowledgeItem[]>([])
const knowledgeLoading = ref(false)
const knowledgeLoaded = ref(false)
const tasksStore = useTasksStore()

interface MetricOption {
  value: string
  label: string
  desc: string
}
const METRICS: MetricOption[] = [
  { value: 'cpl', label: '线索成本', desc: '消耗 / 线索数' },
  { value: 'ctr', label: '点击率', desc: '点击 / 展现' },
  { value: 'cvr', label: '转化率', desc: '转化 / 点击' },
  { value: 'roi', label: '投产比', desc: '成交金额 / 消耗' },
  { value: 'cost', label: '消耗', desc: '花费金额' },
  { value: 'leads', label: '线索数', desc: '有效线索量' },
  { value: 'cpm', label: '千次展现成本', desc: '消耗 / 展现 × 1000' },
]
interface TableOption {
  value: string
  label: string
  desc: string
}
const TABLES: TableOption[] = [
  { value: 'ad_stat', label: '投放明细表', desc: '按日 × 计划 × 创意' },
  { value: 'ad_plan', label: '计划表', desc: '计划名称、状态、出价' },
  { value: 'ad_creative', label: '创意表', desc: '素材、标题、类型' },
]
const importedTables = ref<ImportedTableItem[]>([])
const importedTablesLoading = ref(false)
const PENDING_IMPORTED_TABLE_KEY = 'ad-agent:pending-imported-table'
const TIME_OPTIONS = ['今天', '近 7 天', '近 30 天', '本月']

const kindLabel: Record<ChatReference['type'], string> = {
  skill: '技能',
  metric: '指标',
  table: '数据表',
  knowledge: '知识',
  task: '任务',
}

const filteredSkills = computed(() => {
  const query = refQuery.value.trim().toLowerCase()
  const enabled = skills.value.filter((item) => item.enabled)
  if (!query) return enabled
  return enabled.filter((item) =>
    [item.title, item.name, item.description].some((field) => field.toLowerCase().includes(query)),
  )
})
const filteredMetrics = computed(() => {
  const query = refQuery.value.trim().toLowerCase()
  if (!query) return METRICS
  return METRICS.filter((item) =>
    [item.label, item.value, item.desc].some((field) => field.toLowerCase().includes(query)),
  )
})
const tableOptions = computed<TableOption[]>(() => [
  ...importedTables.value.map((item) => ({
    value: item.table_name,
    label: item.display_name || item.table_name,
    desc: `数据源导入 · ${item.row_count} 行${item.source_file ? ` · ${item.source_file}` : ''}`,
  })),
  ...TABLES,
])
const filteredTables = computed(() => {
  const query = refQuery.value.trim().toLowerCase()
  if (!query) return tableOptions.value
  return tableOptions.value.filter((item) =>
    [item.label, item.value, item.desc].some((field) => field.toLowerCase().includes(query)),
  )
})
const filteredKnowledge = computed(() => {
  const query = refQuery.value.trim().toLowerCase()
  if (!query) return knowledgeDocs.value
  return knowledgeDocs.value.filter((item) =>
    [item.title, item.name, item.summary].some((field) => field.toLowerCase().includes(query)),
  )
})

const FREQ_LABELS: Record<string, string> = {
  daily: '每天',
  weekdays: '工作日',
  weekly: '每周',
}

const filteredTasks = computed(() => {
  const query = refQuery.value.trim().toLowerCase()
  const list = tasksStore.tasks
  if (!query) return list
  return list.filter((item) =>
    [item.code, item.name, item.question].some((field) => field.toLowerCase().includes(query)),
  )
})

function taskLabel(task: ScheduledTask): string {
  return `${task.code}「${task.name}」`.slice(0, 32)
}

function taskDesc(task: ScheduledTask): string {
  const schedule = `${FREQ_LABELS[task.frequency] ?? '定时'} ${task.time}`
  return `${schedule} · ${task.enabled ? '启用' : '已停用'} · ${task.question}`
}

const hasResult = computed(
  () =>
    filteredSkills.value.length +
      filteredKnowledge.value.length +
      filteredMetrics.value.length +
      filteredTables.value.length +
      filteredTasks.value.length >
    0,
)

function isPicked(type: ChatReference['type'], value: string, label = ''): boolean {
  return references.value.some(
    (item) => item.type === type && (item.value === value || (label && item.label === label)),
  )
}

function toggleRef(type: ChatReference['type'], label: string, value: string): void {
  const index = references.value.findIndex(
    (item) => item.type === type && (item.value === value || item.label === label),
  )
  if (index >= 0) {
    references.value.splice(index, 1)
    return
  }
  // 技能只能引用一个，其余类型去重后累计，整体上限 6 个
  const next =
    type === 'skill'
      ? references.value.filter((item) => item.type !== 'skill')
      : references.value
  if (next.length >= MAX_REFS) {
    ElMessage.warning(`单条消息最多引用 ${MAX_REFS} 项`)
    return
  }
  references.value = [...next, { type, label, value }]
}

function removeRef(ref: ChatReference): void {
  references.value = references.value.filter(
    (item) => !(item.type === ref.type && item.value === ref.value),
  )
}

async function ensureSkills(): Promise<void> {
  if (skillsLoaded.value || skillsLoading.value) return
  skillsLoading.value = true
  try {
    const result = await getSkills()
    skills.value = result.items
    skillsLoaded.value = true
  } catch {
    // 技能加载失败不阻塞提问：仍可引用指标与数据表
  } finally {
    skillsLoading.value = false
  }
}

async function ensureKnowledge(): Promise<void> {
  if (knowledgeLoaded.value || knowledgeLoading.value) return
  knowledgeLoading.value = true
  try {
    const result = await getKnowledge()
    knowledgeDocs.value = result.items
    knowledgeLoaded.value = true
  } catch {
    // 知识库加载失败不阻塞提问
  } finally {
    knowledgeLoading.value = false
  }
}

/** 数据源导入表是动态的，打开引用菜单时刷新，导入后无需重载页面。 */
async function ensureImportedTables(): Promise<void> {
  if (importedTablesLoading.value) return
  importedTablesLoading.value = true
  try {
    importedTables.value = (await getImportedTables()).items
  } catch {
    // 导入表加载失败不阻塞提问，仍可使用核心表
  } finally {
    importedTablesLoading.value = false
  }
}

function openMenu(): void {
  void ensureSkills()
  void ensureKnowledge()
  void ensureImportedTables()
  // 定时任务与侧栏共用 store；已加载时直接复用，避免每次打开菜单都请求
  if (!tasksStore.loaded && !tasksStore.loading) {
    void tasksStore.load()
  }
}

/** 时间范围直接写进问题，交给后端时间解析，不占用引用位 */
function insertTime(option: string): void {
  const current = text.value.trim()
  text.value = current ? `${current} ${option}` : option
  menuOpen.value = false
  focusInput()
}

function focusInput(): void {
  void nextTick(() => inputRef.value?.focus())
}

/** 数据源导入成功后，下一条问题自动带上刚导入的数据表引用。 */
function consumePendingImportedTable(): void {
  try {
    const raw = window.localStorage.getItem(PENDING_IMPORTED_TABLE_KEY)
    if (!raw) return
    const item = JSON.parse(raw) as {
      table_name?: string
      display_name?: string
      row_count?: number
    }
    if (item.table_name) {
      const reference: ChatReference = {
        type: 'table',
        label: item.display_name || item.table_name,
        value: item.table_name,
      }
      if (!isPicked(reference.type, reference.value, reference.label)) {
        references.value = [...references.value, reference]
      }
      ElMessage({ message: `已带入刚导入的数据表：${reference.label}`, type: 'info', duration: 2200 })
    }
    window.localStorage.removeItem(PENDING_IMPORTED_TABLE_KEY)
  } catch {
    /* 损坏的本地缓存直接忽略 */
  }
}

onMounted(() => {
  focusInput()
  consumePendingImportedTable()
})

watch(
  () => props.prefill,
  (value) => {
    if (!value?.text) return
    text.value = value.text
    focusInput()
  },
)

defineExpose({ focus: focusInput })

// 处理中仍可发送：新问题会进入队列等待依次执行；附件或文字任一存在即可发送
const canSubmit = computed(() => text.value.trim().length > 0 || attachments.value.length > 0)

function newId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return crypto.randomUUID()
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`
}

function extOf(name: string): string {
  const index = name.lastIndexOf('.')
  return index >= 0 ? name.slice(index + 1).toLowerCase() : ''
}

function kindOf(file: File): AttachmentKind | null {
  if (file.type.startsWith('image/')) return 'image'
  if (DOC_EXTENSIONS.includes(extOf(file.name))) return 'document'
  return null
}

function formatSize(size: number): string {
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / (1024 * 1024)).toFixed(1)} MB`
}

function addFiles(files: Iterable<File>): void {
  for (const file of files) {
    if (attachments.value.length >= MAX_FILES) {
      ElMessage.warning(`单条消息最多 ${MAX_FILES} 个附件`)
      break
    }
    const kind = kindOf(file)
    if (!kind) {
      ElMessage.warning(`不支持的文件类型：${file.name}`)
      continue
    }
    // 视觉模型未配置时图片必然解析失败，发送前就拦下并给出去处
    if (kind === 'image' && healthStore.loaded && !healthStore.visionReady) {
      ElMessage.warning(
        `未配置视觉模型，暂不能解析图片（${file.name}）；可在「设置 → AI 模型」配置后重试`,
      )
      continue
    }
    if (file.size > MAX_SIZE) {
      ElMessage.warning(`文件超过 10MB 上限：${file.name}`)
      continue
    }
    attachments.value.push({
      id: newId(),
      name: file.name,
      size: file.size,
      mime: file.type || `application/${extOf(file.name)}`,
      kind,
      preview_url: kind === 'image' ? URL.createObjectURL(file) : undefined,
      file,
    })
  }
}

function removeAttachment(id: string): void {
  const target = attachments.value.find((item) => item.id === id)
  if (target?.preview_url) URL.revokeObjectURL(target.preview_url)
  attachments.value = attachments.value.filter((item) => item.id !== id)
}

function pickFiles(): void {
  fileInput.value?.click()
}

function onFileChange(event: Event): void {
  const input = event.target as HTMLInputElement
  if (input.files?.length) addFiles(input.files)
  input.value = ''
}

function onDrop(event: DragEvent): void {
  dragging.value = false
  if (event.dataTransfer?.files?.length) addFiles(event.dataTransfer.files)
}

function onPaste(event: ClipboardEvent): void {
  const files = Array.from(event.clipboardData?.files ?? [])
  if (files.length) {
    event.preventDefault()
    addFiles(files)
  }
}

function submit(): void {
  if (!canSubmit.value) return
  // preview_url 所有权随消息移交（气泡内继续展示图片缩略图），发送前取消的附件才回收
  emit(
    'submit',
    text.value.trim(),
    [...attachments.value],
    [...references.value],
    thinkingMode.value,
  )
  attachments.value = []
  references.value = []
  text.value = ''
  focusInput()
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key !== 'Enter' || event.isComposing) return
  // 带修饰键时保留换行（Ctrl / Cmd / Shift / Alt + Enter），单独 Enter 发送
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
  event.preventDefault()
  submit()
}
</script>

<template>
  <div
    class="composer"
    :class="{ dragging, answering: loading }"
    :aria-busy="loading"
    @dragover.prevent="dragging = true"
    @dragleave.prevent="dragging = false"
    @drop.prevent="onDrop"
  >
    <div v-if="attachments.length" class="attach-list">
      <div v-for="item in attachments" :key="item.id" class="attach-chip">
        <img v-if="item.preview_url" :src="item.preview_url" class="attach-thumb" alt="" />
        <el-icon v-else :size="15" class="attach-icon">
          <Picture v-if="item.kind === 'image'" />
          <Document v-else />
        </el-icon>
        <span class="attach-name" :title="item.name">{{ item.name }}</span>
        <span class="attach-size">{{ formatSize(item.size) }}</span>
        <el-icon class="attach-remove" title="移除" @click="removeAttachment(item.id)">
          <Close />
        </el-icon>
      </div>
    </div>

    <div v-if="quote" class="ref-chips quote-chips">
      <span class="ref-chip quote-chip" :title="quote.text">
        <span class="ref-kind">引用</span>
        <span class="ref-name">{{ quote.label }}</span>
        <el-icon class="ref-remove" title="取消引用" @click="emit('remove-quote')">
          <Close />
        </el-icon>
      </span>
    </div>

    <div v-if="references.length" class="ref-chips">
      <span v-for="item in references" :key="`${item.type}:${item.value}`" class="ref-chip">
        <span class="ref-kind">{{ kindLabel[item.type] }}</span>
        <span class="ref-name">{{ item.label }}</span>
        <el-icon class="ref-remove" title="移除引用" @click="removeRef(item)">
          <Close />
        </el-icon>
      </span>
    </div>

    <el-input
      ref="inputRef"
      v-model="text"
      type="textarea"
      :autosize="{ minRows: 2, maxRows: 8 }"
      maxlength="500"
      resize="none"
      placeholder="用一句话问投放数据，也可以粘贴或拖入图片 / 文档"
      @keydown="onKeydown"
      @paste="onPaste"
    />

    <div class="composer-toolbar">
      <el-tooltip
        content="支持图片 / PDF / Word / Excel / CSV / TXT / MD / JSON，单个 10MB 内"
        placement="top"
        :show-after="150"
        :hide-after="0"
      >
        <el-button text class="attach-btn" aria-label="添加图片或文档" @click="pickFiles">
          <el-icon :size="16"><Paperclip /></el-icon>
        </el-button>
      </el-tooltip>

      <el-popover
        v-model:visible="menuOpen"
        trigger="click"
        placement="top-start"
        :width="400"
        :show-arrow="false"
        popper-class="ref-popper"
        @show="openMenu"
      >
        <template #reference>
          <el-button
            text
            class="attach-btn ref-btn"
            :class="{ active: menuOpen || references.length > 0 }"
            title="引用技能、指标、数据表或定时任务"
            aria-label="引用技能、指标、数据表或定时任务"
          >
            <el-icon :size="16"><Plus /></el-icon>
          </el-button>
        </template>

        <div class="ref-menu">
          <el-input
            v-model="refQuery"
            size="small"
            clearable
            :prefix-icon="Search"
            placeholder="搜索技能、指标、数据表或定时任务"
            class="ref-search"
          />
          <div class="ref-menu-body">
            <section v-if="filteredSkills.length || skillsLoading" class="ref-group">
              <div class="ref-group-title">
                技能<span v-if="skillsLoading" class="ref-loading">加载中…</span>
              </div>
              <button
                v-for="item in filteredSkills"
                :key="item.name"
                type="button"
                class="ref-item"
                :class="{ picked: isPicked('skill', item.name) }"
                @click="toggleRef('skill', item.title, item.name)"
              >
                <span class="ref-item-main">
                  <span class="ref-item-title">{{ item.title }}</span>
                  <span class="ref-item-desc">{{ item.description }}</span>
                </span>
                <el-icon v-if="isPicked('skill', item.name)" class="ref-check"><Check /></el-icon>
              </button>
            </section>

            <section v-if="filteredKnowledge.length || knowledgeLoading" class="ref-group">
              <div class="ref-group-title">
                知识库<span v-if="knowledgeLoading" class="ref-loading">加载中…</span>
              </div>
              <button
                v-for="item in filteredKnowledge"
                :key="item.name"
                type="button"
                class="ref-item"
                :class="{ picked: isPicked('knowledge', item.name) }"
                @click="toggleRef('knowledge', item.title, item.name)"
              >
                <span class="ref-item-main">
                  <span class="ref-item-title">
                    {{ item.title }}
                    <el-tag
                      v-if="item.auto"
                      size="small"
                      effect="plain"
                      round
                      class="skill-auto-tag"
                    >
                      自动学习
                    </el-tag>
                  </span>
                  <span class="ref-item-desc">{{ item.summary }}</span>
                </span>
                <el-icon v-if="isPicked('knowledge', item.name)" class="ref-check"><Check /></el-icon>
              </button>
            </section>

            <section v-if="filteredTasks.length || tasksStore.loading" class="ref-group">
              <div class="ref-group-title">
                定时任务<span v-if="tasksStore.loading" class="ref-loading">加载中…</span>
              </div>
              <button
                v-for="item in filteredTasks"
                :key="item.id"
                type="button"
                class="ref-item"
                :class="{ picked: isPicked('task', item.id) }"
                @click="toggleRef('task', taskLabel(item), item.id)"
              >
                <span class="ref-item-main">
                  <span class="ref-item-title">
                    {{ item.code }}「{{ item.name }}」
                    <el-tag v-if="!item.enabled" size="small" effect="plain" round class="skill-auto-tag">
                      已停用
                    </el-tag>
                  </span>
                  <span class="ref-item-desc">{{ taskDesc(item) }}</span>
                </span>
                <el-icon v-if="isPicked('task', item.id)" class="ref-check"><Check /></el-icon>
              </button>
            </section>

            <section v-if="filteredMetrics.length" class="ref-group">
              <div class="ref-group-title">指标口径</div>
              <button
                v-for="item in filteredMetrics"
                :key="item.value"
                type="button"
                class="ref-item"
                :class="{ picked: isPicked('metric', item.value) }"
                @click="toggleRef('metric', item.label, item.value)"
              >
                <span class="ref-item-main">
                  <span class="ref-item-title">{{ item.label }}</span>
                  <span class="ref-item-desc">{{ item.desc }}</span>
                </span>
                <el-icon v-if="isPicked('metric', item.value)" class="ref-check"><Check /></el-icon>
              </button>
            </section>

            <section v-if="filteredTables.length" class="ref-group">
              <div class="ref-group-title">数据表</div>
              <button
                v-for="item in filteredTables"
                :key="item.value"
                type="button"
                class="ref-item"
                :class="{ picked: isPicked('table', item.value) }"
                @click="toggleRef('table', item.label, item.value)"
              >
                <span class="ref-item-main">
                  <span class="ref-item-title">{{ item.label }}</span>
                  <span class="ref-item-desc">{{ item.desc }}</span>
                </span>
                <el-icon v-if="isPicked('table', item.value)" class="ref-check"><Check /></el-icon>
              </button>
            </section>

            <div
              v-if="!hasResult && !skillsLoading && !knowledgeLoading && !tasksStore.loading"
              class="ref-empty"
            >
              没有匹配项
            </div>
          </div>

          <div class="ref-quick">
            <span class="ref-quick-label">时间范围</span>
            <button
              v-for="option in TIME_OPTIONS"
              :key="option"
              type="button"
              class="ref-quick-btn"
              @click="insertTime(option)"
            >
              {{ option }}
            </button>
          </div>
        </div>
      </el-popover>

      <span class="composer-hint">Enter 发送 · Ctrl + Enter 换行</span>

      <el-tooltip
        :content="thinkingHint"
        placement="top"
        :show-after="200"
        :hide-after="0"
      >
        <div class="mode-capsule" role="group" aria-label="回答模式">
          <button
            v-for="item in THINKING_MODES"
            :key="item.value"
            type="button"
            class="mode-btn"
            :class="{ active: thinkingMode === item.value }"
            :aria-pressed="thinkingMode === item.value"
            @click="setThinkingMode(item.value)"
          >
            {{ item.label }}
          </button>
        </div>
      </el-tooltip>

      <el-tooltip content="发送" placement="top" :show-after="150" :hide-after="0">
        <button
          class="send-btn"
          :class="{ busy: loading }"
          :disabled="!canSubmit"
          aria-label="发送"
          @click="submit"
        >
          <el-icon v-if="loading" :size="17" class="is-loading"><Loading /></el-icon>
          <el-icon v-else :size="18"><Top /></el-icon>
        </button>
      </el-tooltip>
    </div>

    <input
      ref="fileInput"
      type="file"
      multiple
      hidden
      :accept="ACCEPT"
      @change="onFileChange"
    />
  </div>
</template>
