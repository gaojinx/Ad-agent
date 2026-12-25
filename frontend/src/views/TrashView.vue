<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'

import {
  ChatDotRound,
  Delete,
  MagicStick,
  Search,
  Timer,
} from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import type { TrashedSkill, TrashedTask } from '@/api/types'
import { useCapsuleIndicator } from '@/composables/useCapsuleIndicator'
import { useAuthStore } from '@/stores/auth'
import { TRASH_RETENTION_DAYS, useChatStore } from '@/stores/chat'
import type { TrashedConversation } from '@/stores/chat'
import { useSkillsStore } from '@/stores/skills'
import { useTasksStore } from '@/stores/tasks'

type TrashKind = 'conversation' | 'task' | 'skill'
type TrashFilter = 'all' | TrashKind

type TrashEntry =
  | { key: string; kind: 'conversation'; deletedAt: number; item: TrashedConversation }
  | { key: string; kind: 'task'; deletedAt: number; item: TrashedTask }
  | { key: string; kind: 'skill'; deletedAt: number; item: TrashedSkill }

const chatStore = useChatStore()
const tasksStore = useTasksStore()
const skillsStore = useSkillsStore()
const authStore = useAuthStore()
const activeFilter = ref<TrashFilter>('all')
const keyword = ref('')
/** 技能回收站仅管理员可见（接口管理员权限，M05）：普通用户页签与批量操作都不含技能 */
const seesSkillTrash = computed(() => authStore.isAdmin || !authStore.authEnabled)

const kindMeta = {
  conversation: { label: '对话', icon: ChatDotRound },
  task: { label: '定时任务', icon: Timer },
  skill: { label: '技能', icon: MagicStick },
} as const

const counts = computed(() => ({
  all: chatStore.trashCount + tasksStore.trashCount + skillsStore.trashCount,
  conversation: chatStore.trashCount,
  task: tasksStore.trashCount,
  skill: skillsStore.trashCount,
}))

const TRASH_FILTERS = computed<Array<{ value: TrashFilter; label: string }>>(() => {
  const base = [
    { value: 'all' as TrashFilter, label: '全部' },
    { value: 'conversation' as TrashFilter, label: '对话' },
    { value: 'task' as TrashFilter, label: '定时任务' },
  ]
  return seesSkillTrash.value ? [...base, { value: 'skill' as TrashFilter, label: '技能' }] : base
})
const trashFilterEl = ref<HTMLElement | null>(null)
const {
  indicator: trashIndicator,
  pulse: trashPulse,
  measure: measureTrashIndicator,
  pulseIndicator: pulseTrashIndicator,
  observe: observeTrashFilter,
} = useCapsuleIndicator(trashFilterEl, '.trash-filter-btn.active')

function setActiveFilter(value: TrashFilter): void {
  if (activeFilter.value === value) return
  activeFilter.value = value
  nextTick(() => {
    measureTrashIndicator()
    pulseTrashIndicator()
  })
}

watch(activeFilter, () => {
  nextTick(() => measureTrashIndicator())
})

onMounted(() => {
  nextTick(() => {
    measureTrashIndicator()
    observeTrashFilter()
    document.fonts?.ready.then(() => measureTrashIndicator()).catch(() => {})
  })
})

const activeCount = computed(() => counts.value[activeFilter.value])
const loading = computed(() => tasksStore.trashLoading || skillsStore.trashLoading)

function toTimestamp(value: string): number {
  const time = new Date(value).getTime()
  return Number.isNaN(time) ? 0 : time
}

watch(seesSkillTrash, (visible) => {
  if (!visible && activeFilter.value === 'skill') activeFilter.value = 'all'
})

const entries = computed<TrashEntry[]>(() => {
  const list: TrashEntry[] = [
    ...chatStore.trash.map((item) => ({
      key: `conversation:${item.id}`,
      kind: 'conversation' as const,
      deletedAt: item.deletedAt,
      item,
    })),
    ...tasksStore.trash.map((item) => ({
      key: `task:${item.id}`,
      kind: 'task' as const,
      deletedAt: toTimestamp(item.deleted_at),
      item,
    })),
    ...skillsStore.trash.map((item) => ({
      key: `skill:${item.name}`,
      kind: 'skill' as const,
      deletedAt: toTimestamp(item.deleted_at),
      item,
    })),
  ]
  return list.sort((a, b) => b.deletedAt - a.deletedAt)
})

onMounted(() => {
  // 进入页面时再清理一次，覆盖长时间不刷新导致已过期的情况
  chatStore.purgeExpiredTrash()
  // 浏览器回收站可能被清空，服务端软删除记录才是准：缺的条目补回来
  void chatStore.syncTrashFromServer()
  void tasksStore.loadTrash()
  // 技能回收站接口要求管理员：普通用户不请求（M05）
  if (seesSkillTrash.value) void skillsStore.loadTrash()
})

function remainingDays(deletedAt: number): number {
  const expireAt = deletedAt + TRASH_RETENTION_DAYS * 24 * 60 * 60 * 1000
  return Math.max(0, Math.ceil((expireAt - Date.now()) / (24 * 60 * 60 * 1000)))
}

function formatTime(ts: number | string): string {
  if (!ts) return '-'
  const date = new Date(ts)
  if (Number.isNaN(date.getTime())) return '-'
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

function preview(item: TrashedConversation): string {
  const lastUser = [...item.messages].reverse().find((message) => message.role === 'user')
  const text = lastUser?.text?.trim()
  return text ? text.replace(/\s+/g, ' ') : '（该对话没有文本内容）'
}

const WEEKDAY_OPTIONS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']

function frequencyLabel(frequency: TrashedTask['frequency'], weekday?: number): string {
  if (frequency === 'weekdays') return '工作日'
  if (frequency === 'weekly') return `每周${WEEKDAY_OPTIONS[weekday ?? 0]}`
  return '每天'
}

function cleanDisplayTitle(raw: unknown): string {
  const text = String(raw || '').trim()
  if (!text) return '未命名记录'
  // 列表标题由首条消息截断生成时，可能拼进整段 JSON，展示层去掉 JSON 片段只留可读指令
  const jsonStart = text.search(/[\{\[]"/)
  const base = jsonStart >= 0 ? text.slice(0, jsonStart).replace(/[：:，,\s-]+$/, '').trim() : text
  if (base.length >= 2) return base.length > 48 ? `${base.slice(0, 48)}…` : base
  if (text.startsWith('{')) {
    try {
      const parsed = JSON.parse(text) as Record<string, unknown>
      const named = parsed.title || parsed.name || parsed.subject
      if (typeof named === 'string' && named.trim()) return named.trim()
    } catch {
      /* 非完整 JSON 时走兜底文案 */
    }
    return '未命名记录'
  }
  return base || '未命名记录'
}

function entryTitle(entry: TrashEntry): string {
  if (entry.kind === 'task') return cleanDisplayTitle(entry.item.name)
  return cleanDisplayTitle(entry.item.title)
}

function entrySubtitle(entry: TrashEntry): string {
  if (entry.kind === 'conversation') return preview(entry.item)
  if (entry.kind === 'task') return entry.item.question
  return entry.item.description || entry.item.name
}

function entryDetail(entry: TrashEntry): string {
  if (entry.kind === 'conversation') return `${entry.item.messages.length} 条消息`
  if (entry.kind === 'task') return `${frequencyLabel(entry.item.frequency)} ${entry.item.time}`
  return entry.item.keywords.join(' · ') || '-'
}

function searchText(entry: TrashEntry): string {
  const common = `${kindMeta[entry.kind].label} ${entryTitle(entry)} ${entrySubtitle(entry)}`
  if (entry.kind === 'conversation') {
    return `${common} ${entry.item.messages.map((message) => message.text).join(' ')}`
  }
  if (entry.kind === 'task') return common
  return `${common} ${entry.item.name} ${entry.item.source} ${entry.item.keywords.join(' ')}`
}

const filteredEntries = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  return entries.value.filter((entry) => {
    if (activeFilter.value !== 'all' && entry.kind !== activeFilter.value) return false
    return !kw || searchText(entry).toLowerCase().includes(kw)
  })
})

const emptyText = computed(() => {
  if (keyword.value.trim()) return '没有匹配的内容'
  if (activeFilter.value === 'all') return '回收站是空的'
  const label = kindMeta[activeFilter.value].label
  return `没有${label}`
})

const clearLabel = computed(() => {
  if (activeFilter.value === 'all') return '清空回收站'
  return `清空${kindMeta[activeFilter.value].label}`
})

async function restoreEntry(
  entry: TrashEntry,
  options: { silent?: boolean } = {},
): Promise<boolean> {
  if (entry.kind === 'conversation') {
    const ok = chatStore.restoreConversation(entry.item.id)
    if (ok && !options.silent) {
      ElMessage.success(`已恢复「${entry.item.title}」，可在对话列表继续查看`)
    }
    return ok
  }
  if (entry.kind === 'task') {
    return tasksStore.restoreFromTrash(entry.item, options)
  }
  return skillsStore.restoreFromTrash(entry.item, options)
}

async function purgeEntry(
  entry: TrashEntry,
  options: { confirm?: boolean; silent?: boolean } = {},
): Promise<boolean> {
  const { confirm = true, silent = false } = options
  if (entry.kind === 'conversation') {
    if (confirm) {
      try {
        await ElMessageBox.confirm(
          `彻底删除对话「${entry.item.title}」？删除后不可恢复。`,
          '彻底删除',
          { type: 'warning', confirmButtonText: '彻底删除', cancelButtonText: '取消' },
        )
      } catch {
        return false
      }
    }
    const ok = chatStore.purgeConversation(entry.item.id)
    if (ok && !silent) ElMessage.success('已彻底删除')
    return ok
  }
  if (entry.kind === 'task') {
    return tasksStore.purgeFromTrash(entry.item, options)
  }
  return skillsStore.purgeFromTrash(entry.item, options)
}

function entryBusy(entry: TrashEntry): boolean {
  if (entry.kind === 'task') return !!tasksStore.trashBusy
  if (entry.kind === 'skill') return !!skillsStore.trashBusy
  return false
}

/* ---------- 批量管理：多选后一次性恢复 / 彻底删除 ---------- */

const batchMode = ref(false)
const batchBusy = ref(false)
const selectedKeys = ref<Set<string>>(new Set())

const selectedEntries = computed(() =>
  filteredEntries.value.filter((entry) => selectedKeys.value.has(entry.key)),
)
const allSelected = computed(
  () =>
    filteredEntries.value.length > 0 &&
    filteredEntries.value.every((entry) => selectedKeys.value.has(entry.key)),
)

function toggleBatch(): void {
  batchMode.value = !batchMode.value
  selectedKeys.value = new Set()
}

function toggleEntrySelected(entry: TrashEntry): void {
  const next = new Set(selectedKeys.value)
  if (next.has(entry.key)) next.delete(entry.key)
  else next.add(entry.key)
  selectedKeys.value = next
}

function toggleSelectAll(): void {
  selectedKeys.value = allSelected.value
    ? new Set()
    : new Set(filteredEntries.value.map((entry) => entry.key))
}

/** 切换分类或搜索时清空选择，避免跨范围误操作 */
watch([activeFilter, keyword], () => {
  selectedKeys.value = new Set()
})

async function batchRestore(): Promise<void> {
  const targets = selectedEntries.value
  if (!targets.length) {
    ElMessage.info('请先勾选要恢复的内容')
    return
  }
  batchBusy.value = true
  let restored = 0
  for (const entry of targets) {
    if (await restoreEntry(entry, { silent: true })) restored += 1
  }
  batchBusy.value = false
  selectedKeys.value = new Set()
  if (restored) ElMessage.success(`已恢复 ${restored} 项`)
  else ElMessage.warning('没有恢复成功的内容，请稍后重试')
}

async function batchPurge(): Promise<void> {
  const targets = selectedEntries.value
  if (!targets.length) {
    ElMessage.info('请先勾选要彻底删除的内容')
    return
  }
  try {
    await ElMessageBox.confirm(
      `彻底删除选中的 ${targets.length} 项内容？删除后不可恢复。`,
      '批量彻底删除',
      { type: 'warning', confirmButtonText: '彻底删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  batchBusy.value = true
  let removed = 0
  for (const entry of targets) {
    if (await purgeEntry(entry, { confirm: false, silent: true })) removed += 1
  }
  batchBusy.value = false
  selectedKeys.value = new Set()
  if (removed) ElMessage.success(`已彻底删除 ${removed} 项`)
  else ElMessage.warning('没有删除成功的内容，请稍后重试')
}

async function clearScope(): Promise<void> {
  const scope = activeFilter.value
  const count = activeCount.value
  if (!count) {
    ElMessage.info('当前范围没有可清空的内容')
    return
  }
  const confirmation =
    scope === 'all'
      ? `确定清空回收站中的全部 ${count} 项内容？清空后不可恢复。`
      : `确定清空回收站中的 ${count} 个${kindMeta[scope].label}？清空后不可恢复。`
  try {
    await ElMessageBox.confirm(confirmation, '清空回收站', {
      type: 'warning',
      confirmButtonText: '清空',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }

  let removed = 0
  if (scope === 'conversation') {
    removed = chatStore.emptyTrash()
  } else if (scope === 'task') {
    removed = await tasksStore.emptyTrash({ confirm: false, silent: true })
  } else if (scope === 'skill') {
    removed = await skillsStore.emptyTrash({ confirm: false, silent: true })
  } else {
    const conversations = chatStore.emptyTrash()
    const tasks = await tasksStore.emptyTrash({ confirm: false, silent: true })
    // 技能回收站仅管理员：普通用户「全部清空」只清自己的会话与任务（M05）
    const skills = seesSkillTrash.value
      ? await skillsStore.emptyTrash({ confirm: false, silent: true })
      : 0
    removed = conversations + tasks + skills
  }

  if (removed) ElMessage.success(`已清空 ${removed} 项内容`)
  else ElMessage.warning('没有可清空的内容，请稍后重试')
}

/* ---------- 详细信息抽屉 ---------- */

interface DetailField {
  label: string
  value: string
  wide?: boolean
}

const detailOpen = ref(false)
const detailEntry = ref<TrashEntry | null>(null)

function openDetail(entry: TrashEntry): void {
  detailEntry.value = entry
  detailOpen.value = true
}

const detailConversation = computed(() =>
  detailEntry.value?.kind === 'conversation' ? detailEntry.value.item : null,
)
const detailTask = computed(() =>
  detailEntry.value?.kind === 'task' ? detailEntry.value.item : null,
)
const detailSkill = computed(() =>
  detailEntry.value?.kind === 'skill' ? detailEntry.value.item : null,
)

const detailFields = computed<DetailField[]>(() => {
  const entry = detailEntry.value
  if (!entry) return []
  const fields: DetailField[] = [
    { label: '类型', value: kindMeta[entry.kind].label },
    { label: '删除时间', value: formatTime(entry.deletedAt) },
    {
      label: '剩余保留',
      value: `${remainingDays(entry.deletedAt)} 天（共 ${TRASH_RETENTION_DAYS} 天）`,
    },
  ]

  if (entry.kind === 'conversation') {
    const item = entry.item
    fields.push(
      { label: '创建时间', value: formatTime(item.createdAt) },
      { label: '最后更新', value: formatTime(item.updatedAt) },
      { label: '消息数量', value: `${item.messages.length} 条` },
      { label: '置顶状态', value: item.pinned ? '已置顶' : '未置顶' },
    )
  } else if (entry.kind === 'task') {
    const item = entry.item
    fields.push(
      { label: '执行频率', value: frequencyLabel(item.frequency, item.weekday) },
      { label: '执行时间', value: item.time },
      { label: '任务状态', value: item.enabled ? '启用' : '已停用' },
      { label: '下次执行', value: formatTime(item.next_run_at) },
      { label: '上次执行', value: formatTime(item.last_run_at) },
      { label: '上次状态', value: item.last_status || '-' },
      {
        label: '上次耗时',
        value: item.last_latency_ms ? `${(item.last_latency_ms / 1000).toFixed(2)} s` : '-',
      },
    )
  } else {
    const item = entry.item
    fields.push(
      { label: '技能名称', value: item.name },
      { label: '优先级', value: String(item.priority) },
      { label: '启用状态', value: item.enabled ? '启用' : '已停用' },
      { label: '来源', value: item.source || '-', wide: true },
      { label: '自动学习', value: item.auto ? '是' : '否' },
    )
  }
  return fields
})

function messageText(message: TrashedConversation['messages'][number]): string {
  const text = message.response?.report || message.text || message.error || ''
  return text.trim() || '（无文本内容）'
}

function messageRole(message: TrashedConversation['messages'][number]): string {
  return message.role === 'user' ? '用户' : '助手'
}

function closeDetailIfRemoved(key: string): void {
  if (!entries.value.some((entry) => entry.key === key)) detailOpen.value = false
}

async function restoreDetail(): Promise<void> {
  const entry = detailEntry.value
  if (!entry) return
  await restoreEntry(entry)
  closeDetailIfRemoved(entry.key)
}

async function purgeDetail(): Promise<void> {
  const entry = detailEntry.value
  if (!entry) return
  await purgeEntry(entry)
  closeDetailIfRemoved(entry.key)
}

</script>

<template>
  <div class="settings-view" v-loading="loading">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>回收站</h1>
          <p>保留 {{ TRASH_RETENTION_DAYS }} 天，到期自动清理。</p>
        </div>
        <div class="page-actions">
          <el-button
            type="danger"
            plain
            :icon="Delete"
            :disabled="!activeCount"
            @click="clearScope"
          >
            {{ clearLabel }}{{ activeCount ? `（${activeCount}）` : '' }}
          </el-button>
        </div>
      </header>

      <div class="list-toolbar trash-toolbar">
        <div ref="trashFilterEl" class="trash-switch" role="tablist" aria-label="回收站类型筛选">
          <span
            class="trash-switch-indicator"
            :class="{ ready: trashIndicator.ready, moving: trashPulse }"
            aria-hidden="true"
            :style="{
              width: `${trashIndicator.width}px`,
              height: `${trashIndicator.height}px`,
              transform: `translate(${trashIndicator.left}px, ${trashIndicator.top}px)`,
            }"
          ></span>
          <button
            v-for="item in TRASH_FILTERS"
            :key="item.value"
            type="button"
            role="tab"
            class="trash-filter-btn"
            :class="{ active: activeFilter === item.value }"
            :aria-selected="activeFilter === item.value"
            @click="setActiveFilter(item.value)"
          >
            <span class="trash-filter-label">{{ item.label }}</span>
            <span class="trash-filter-count">{{ counts[item.value] }}</span>
          </button>
        </div>
        <el-input v-model="keyword" clearable placeholder="搜索标题、内容或关键词" class="list-search">
          <template #prefix><el-icon><Search /></el-icon></template>
        </el-input>

        <template v-if="!batchMode">
          <el-button class="batch-entry" :disabled="!entries.length" @click="toggleBatch">
            批量管理
          </el-button>
          <span class="trash-result-count toolbar-end">共 {{ filteredEntries.length }} 项</span>
        </template>

        <template v-else>
          <div class="batch-bar">
            <el-checkbox
              :model-value="allSelected"
              :indeterminate="selectedEntries.length > 0 && !allSelected"
              @change="toggleSelectAll"
            >
              全选
            </el-checkbox>
            <span class="batch-count">已选 {{ selectedEntries.length }} 项</span>
            <el-button
              size="small"
              :loading="batchBusy"
              :disabled="!selectedEntries.length || batchBusy"
              @click="batchRestore"
            >
              批量恢复
            </el-button>
            <el-button
              size="small"
              type="danger"
              plain
              :loading="batchBusy"
              :disabled="!selectedEntries.length || batchBusy"
              @click="batchPurge"
            >
              批量彻底删除
            </el-button>
            <el-button size="small" text :disabled="batchBusy" @click="toggleBatch">
              退出批量
            </el-button>
          </div>
        </template>
      </div>

      <div class="list-panel">
        <div class="list-panel-scroll">
          <div class="list-head trash-unified-head" :class="{ 'batch-mode': batchMode }">
            <span v-if="batchMode" class="list-cell batch-check-cell" />
            <span>内容</span>
            <span>类型</span>
            <span>详情</span>
            <span>剩余天数</span>
            <span>删除时间</span>
            <span>操作</span>
          </div>

          <div
            v-for="entry in filteredEntries"
            :key="entry.key"
            class="list-row trash-unified-row"
            :class="{ 'batch-mode': batchMode, selected: selectedKeys.has(entry.key) }"
          >
            <div v-if="batchMode" class="list-cell batch-check-cell">
              <el-checkbox
                :model-value="selectedKeys.has(entry.key)"
                :disabled="batchBusy"
                @change="toggleEntrySelected(entry)"
              />
            </div>

            <div class="list-cell trash-main">
              <div class="list-cell-strong" :title="entryTitle(entry)">{{ entryTitle(entry) }}</div>
              <p class="trash-snippet" :title="entrySubtitle(entry)">{{ entrySubtitle(entry) }}</p>
            </div>

            <div class="list-cell trash-kind-cell">
              <span class="trash-kind" :class="entry.kind">
                <el-icon :size="13"><component :is="kindMeta[entry.kind].icon" /></el-icon>
                {{ kindMeta[entry.kind].label }}
              </span>
            </div>

            <div class="list-cell list-cell-sub trash-detail" :title="entryDetail(entry)">
              {{ entryDetail(entry) }}
            </div>

            <div class="list-cell list-cell-strong trash-days" data-label="剩余">{{ remainingDays(entry.deletedAt) }} 天</div>

            <div class="list-cell list-cell-sub trash-time" data-label="删除于">{{ formatTime(entry.deletedAt) }}</div>

            <div class="list-cell list-actions trash-actions">
              <button
                class="row-action pill"
                type="button"
                @click="openDetail(entry)"
              >
                详情
              </button>
              <button
                class="row-action pill"
                type="button"
                :disabled="entryBusy(entry)"
                @click="restoreEntry(entry)"
              >
                {{ entryBusy(entry) ? '处理中' : '恢复' }}
              </button>
              <button
                class="row-action pill danger"
                type="button"
                :disabled="entryBusy(entry)"
                @click="purgeEntry(entry)"
              >
                彻底删除
              </button>
            </div>
          </div>

          <p v-if="!loading && !filteredEntries.length" class="list-empty">{{ emptyText }}</p>
        </div>
      </div>

      <el-drawer
        v-model="detailOpen"
        size="min(480px, 100vw)"
        :with-header="false"
        append-to-body
        class="trash-detail-drawer"
      >
        <template v-if="detailEntry">
          <div class="trash-detail-head">
            <div class="trash-detail-heading">
              <span class="trash-kind" :class="detailEntry.kind">
                <el-icon :size="13"><component :is="kindMeta[detailEntry.kind].icon" /></el-icon>
                {{ kindMeta[detailEntry.kind].label }}
              </span>
              <h2>{{ entryTitle(detailEntry) }}</h2>
            </div>
            <el-button text @click="detailOpen = false">关闭</el-button>
          </div>

          <p v-if="detailConversation" class="trash-detail-lead">
            {{ preview(detailConversation) }}
          </p>
          <p v-else-if="detailTask" class="trash-detail-lead">{{ detailTask.question }}</p>
          <p v-else-if="detailSkill" class="trash-detail-lead">
            {{ detailSkill.description || '暂无描述' }}
          </p>

          <div class="trash-detail-fields">
            <div
              v-for="field in detailFields"
              :key="field.label"
              class="trash-detail-field"
              :class="{ wide: field.wide }"
            >
              <span>{{ field.label }}</span>
              <strong>{{ field.value }}</strong>
            </div>
          </div>

          <template v-if="detailConversation">
            <h3 class="trash-detail-section-title">
              消息记录
              <em>{{ detailConversation.messages.length }} 条</em>
            </h3>
            <div class="trash-detail-messages">
              <article
                v-for="(message, index) in detailConversation.messages"
                :key="message.id || index"
                class="trash-detail-message"
                :class="message.role"
              >
                <div class="trash-detail-message-head">
                  <span>{{ messageRole(message) }}</span>
                  <time>{{ formatTime(message.ts ?? 0) }}</time>
                </div>
                <p>{{ messageText(message) }}</p>
              </article>
            </div>
          </template>

          <template v-else-if="detailTask">
            <h3 class="trash-detail-section-title">任务问题</h3>
            <p class="trash-detail-block">{{ detailTask.question }}</p>

            <template v-if="detailTask.last_report">
              <h3 class="trash-detail-section-title">上次报告</h3>
              <pre class="trash-detail-pre">{{ detailTask.last_report }}</pre>
            </template>

            <template v-if="detailTask.last_error">
              <h3 class="trash-detail-section-title">上次错误</h3>
              <p class="trash-detail-block danger">{{ detailTask.last_error }}</p>
            </template>
          </template>

          <template v-else-if="detailSkill">
            <h3 class="trash-detail-section-title">技能说明</h3>
            <p class="trash-detail-block">{{ detailSkill.description || '暂无描述' }}</p>

            <h3 class="trash-detail-section-title">触发关键词</h3>
            <div v-if="detailSkill.keywords.length" class="trash-detail-keywords">
              <span v-for="word in detailSkill.keywords" :key="word">{{ word }}</span>
            </div>
            <p v-else class="trash-detail-muted">暂无关键词</p>

            <h3 class="trash-detail-section-title">执行说明</h3>
            <pre v-if="detailSkill.guidance" class="trash-detail-pre">{{ detailSkill.guidance }}</pre>
            <p v-else class="trash-detail-muted">暂无额外执行说明</p>
          </template>

          <div class="trash-detail-footer">
            <el-button
              :disabled="detailEntry ? entryBusy(detailEntry) : false"
              @click="restoreDetail"
            >
              恢复
            </el-button>
            <el-button
              type="danger"
              plain
              :disabled="detailEntry ? entryBusy(detailEntry) : false"
              @click="purgeDetail"
            >
              彻底删除
            </el-button>
          </div>
        </template>
      </el-drawer>
    </div>
  </div>
</template>

<style scoped>
.trash-detail-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding-right: 4px;
}

.trash-detail-heading {
  min-width: 0;
}

.trash-detail-heading h2 {
  margin: 10px 0 0;
  color: var(--text);
  font-size: 18px;
  line-height: 1.4;
  word-break: break-word;
}

.trash-detail-lead {
  margin: 16px 0 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.7;
  word-break: break-word;
}

.trash-detail-fields {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px 16px;
  margin-top: 18px;
  padding: 14px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--app-bg);
}

.trash-detail-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.trash-detail-field span {
  color: var(--muted);
  font-size: 12px;
}

.trash-detail-field strong {
  color: var(--text);
  font-size: 13px;
  font-weight: 600;
  word-break: break-word;
}

.trash-detail-field.wide {
  grid-column: 1 / -1;
}

.trash-detail-section-title {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin: 22px 0 8px;
  color: var(--text);
  font-size: 13px;
  font-weight: 650;
}

.trash-detail-section-title em {
  color: var(--muted);
  font-size: 11px;
  font-style: normal;
  font-weight: 400;
}

.trash-detail-block,
.trash-detail-pre {
  margin: 0;
  padding: 12px;
  border-radius: 8px;
  background: var(--app-bg);
  color: var(--text);
  font-size: 13px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}

.trash-detail-pre {
  max-height: 300px;
  overflow: auto;
  font-family: inherit;
}

.trash-detail-block.danger {
  color: var(--danger);
  background: var(--danger-bg);
}

.trash-detail-muted {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
}

.trash-detail-keywords {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.trash-detail-keywords span {
  padding: 3px 8px;
  border-radius: 999px;
  background: var(--brand-soft);
  color: var(--brand);
  font-size: 12px;
}

.trash-detail-messages {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.trash-detail-message {
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
}

.trash-detail-message.assistant {
  background: var(--app-bg);
}

.trash-detail-message-head {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  color: var(--muted);
  font-size: 11px;
}

.trash-detail-message-head span {
  color: var(--text);
  font-weight: 600;
}

.trash-detail-message p {
  margin: 6px 0 0;
  color: var(--text);
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.trash-detail-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 24px;
  padding-top: 16px;
  border-top: 1px solid var(--border);
}

@media (max-width: 600px) {
  .trash-detail-fields {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 768px) {
  .trash-unified-head {
    display: none;
  }

  .trash-unified-row,
  .trash-unified-row.batch-mode {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px 10px;
    min-width: 0;
    padding: 14px;
  }

  .trash-unified-row .batch-check-cell {
    order: 0;
    flex: 0 0 auto;
    align-self: flex-start;
    padding-top: 1px;
  }

  .trash-unified-row .trash-main {
    order: 1;
    flex: 1 1 100%;
    min-width: 0;
  }

  .trash-unified-row.batch-mode .trash-main {
    flex: 1 1 calc(100% - 34px);
  }

  .trash-unified-row .trash-main .list-cell-strong {
    overflow: visible;
    line-height: 1.45;
    white-space: normal;
    overflow-wrap: anywhere;
  }

  .trash-unified-row .trash-snippet {
    display: -webkit-box;
    overflow: hidden;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 2;
    white-space: normal;
  }

  .trash-unified-row .trash-kind-cell {
    order: 2;
    flex: 0 0 auto;
  }

  .trash-unified-row .trash-days {
    order: 3;
    display: inline-flex;
    flex: 0 0 auto;
    align-items: center;
    gap: 4px;
    color: var(--text);
    font-size: 12px;
    font-weight: 500;
  }

  .trash-unified-row .trash-time {
    order: 4;
    display: inline-flex;
    flex: 0 0 auto;
    align-items: center;
    gap: 4px;
  }

  .trash-unified-row .trash-days::before,
  .trash-unified-row .trash-time::before {
    color: var(--muted);
    font-weight: 500;
    content: attr(data-label);
  }

  .trash-unified-row .trash-detail {
    order: 5;
    flex: 1 1 100%;
    overflow: visible;
    line-height: 1.55;
    text-overflow: clip;
    white-space: normal;
    overflow-wrap: anywhere;
  }

  .trash-unified-row .trash-actions {
    order: 6;
    flex: 1 1 100%;
    margin-top: 2px;
    padding-top: 10px;
    border-top: 1px solid var(--border-muted);
    gap: 6px;
  }

  .trash-unified-row .trash-actions .row-action {
    min-height: 34px;
    padding: 6px 10px;
    font-size: 13px;
  }
}
</style>
