<script setup lang="ts">
import { computed, nextTick, onActivated, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import {
  AlarmClock,
  ArrowRight,
  CircleCheckFilled,
  CopyDocument,
  DataAnalysis,
  Delete,
  Document,
  EditPen,
  Picture,
  Promotion,
  Upload,
  UserFilled,
  VideoCamera,
  View,
  Warning,
} from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import { getAttachmentDetail } from '@/api/chat'
import AnswerCard from '@/components/chat/AnswerCard.vue'
import ContextCarryCard from '@/components/chat/ContextCarryCard.vue'
import QuestionComposer from '@/components/chat/QuestionComposer.vue'
import BrandMark from '@/components/common/BrandMark.vue'
import { WELCOME_GROUPS } from '@/constants/examples'
import type { AnalysisContext, AttachmentDetail, AttachmentMeta, ChatReference, QuoteRef, ThinkingMode } from '@/api/types'
import type { ChatMessage, QueuedItem } from '@/stores/chat'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import { usePreferencesStore } from '@/stores/preferences'
import { useHealthStore } from '@/stores/health'
import { useTasksStore } from '@/stores/tasks'

const store = useChatStore()
const preferences = usePreferencesStore()
const authStore = useAuthStore()
const tasksStore = useTasksStore()
const router = useRouter()
const route = useRoute()
const healthStore = useHealthStore()

const REFERENCE_KIND_LABEL: Record<ChatReference['type'], string> = {
  skill: '技能',
  metric: '指标',
  table: '数据表',
  knowledge: '知识',
  task: '任务',
}

function referenceKindLabel(type: ChatReference['type']): string {
  return REFERENCE_KIND_LABEL[type] || '引用'
}

/** 积分用完（超级管理员 / 单机模式不受限）：输入框上方给出明确提示，并阻止发送 */
const creditsBlocked = computed(
  () => authStore.authEnabled && authStore.loggedIn && !authStore.hasCredits,
)

/** 当前模型窗口占用，用于任务上下文条上的轻量提示 */
const contextWindowLabel = computed(() => {
  const meta = store.activeContextMeta
  if (!meta?.window) return ''
  const pct = (meta.ratio || 0) * 100
  return `上下文 ${pct < 1 ? '<1' : Math.round(pct)}%`
})
const contextWindowTip = computed(() => {
  const meta = store.activeContextMeta
  if (!meta) return ''
  const windowK = Math.round((meta.window || 0) / 1000)
  const usedK = Math.max(1, Math.round((meta.used_tokens || 0) / 1000))
  const compactNote = meta.compressed ? ' · 本轮已自动压缩' : ''
  return `模型 ${meta.model || '-'} · 约 ${usedK}K / ${windowK}K tokens · 接近预算时自动压缩旧轮次${compactNote}`
})

/** 接近窗口上限时提醒续开；上下文窗口在「设置 → AI 模型」中按模型调整。 */
const contextPressure = computed(() => {
  const meta = store.activeContextMeta
  if (!meta?.window || !store.hasMessages) return null
  const used = Math.max(0, Number(meta.used_tokens) || 0)
  const ratio = Math.max(0, Math.min(1, Number(meta.ratio) || used / meta.window || 0))
  return {
    ratio,
    percent: Math.max(1, Math.round(ratio * 100)),
    usedK: Math.max(1, Math.round(used / 1000)),
    windowK: Math.max(1, Math.round(meta.window / 1000)),
  }
})
const showContextWarning = computed(
  () => !!contextPressure.value && contextPressure.value.ratio >= 0.75 && !store.activeTask,
)
const taskContextHint = computed(() =>
  contextPressure.value && contextPressure.value.ratio >= 0.75
    ? '上下文接近上限，建议新建对话继续'
    : '已在任务上下文中，直接说「运行」「停用」或继续追问',
)
const carryingConversation = ref(false)

async function startCarryConversation(): Promise<void> {
  if (carryingConversation.value) return
  carryingConversation.value = true
  try {
    if (store.activeTask) {
      await startNewTaskConversation()
      return
    }
    const carried = await store.newConversationWithContext()
    if (carried) {
      ElMessage.success(
        store.activeContextCarry
          ? '已新建对话，并带入压缩后的上下文'
          : '上下文较短，已新建空白对话',
      )
    }
  } finally {
    carryingConversation.value = false
  }
}

/* 外部填充输入框：欢迎页文件示例 / 编辑重发 */
const prefill = ref<{ text: string; ts: number } | null>(null)
const composerRef = ref<{ focus: () => void; consumePendingImportedTable: () => void } | null>(null)
const quoted = ref<QuoteRef | null>(null)

/* 看板下钻携带的分析上下文（M01）：随下一问一起提交，后续追问继续沿用同一范围 */
const analysisContext = ref<AnalysisContext | null>(null)

/** 分析上下文可读文案：回答卡片与输入框上方条共用 */
const CHANNEL_LABELS: Record<string, string> = {
  douyin: '抖音',
  kuaishou: '快手',
  xiaohongshu: '小红书',
}

const analysisContextText = computed(() => {
  const context = analysisContext.value
  if (!context) return ''
  const start = context.date_start || ''
  const end = context.date_end || ''
  const parts: string[] = []
  if (start && end) parts.push(start === end ? start : `${start.slice(5).replace('-', '/')} ~ ${end.slice(5).replace('-', '/')}`)
  if (context.channel) parts.push(`渠道 ${CHANNEL_LABELS[context.channel] ?? context.channel}`)
  if (context.plan) parts.push(`计划 ${context.plan}`)
  return parts.join(' · ')
})

function clearAnalysisContext(): void {
  analysisContext.value = null
  const conv = store.activeConversationId ? store.conversations.find((item) => item.id === store.activeConversationId) : null
  if (conv) conv.analysisContext = undefined
}

/** 从 URL query 恢复分析上下文：分享链接直达同一统计范围（M01） */
function contextFromRoute(): AnalysisContext | null {
  const query = route.query
  const start = String(query.start ?? '').trim()
  const end = String(query.end ?? '').trim()
  if (!/^\d{4}-\d{2}-\d{2}$/.test(start) || !/^\d{4}-\d{2}-\d{2}$/.test(end)) return null
  const context: AnalysisContext = { date_start: start, date_end: end }
  const ds = String(query.ds ?? '').trim()
  const channel = String(query.channel ?? '').trim()
  const plan = String(query.plan ?? '').trim()
  if (ds) context.data_source = ds
  if (channel) context.channel = channel
  if (plan) context.plan = plan
  return context
}

/* 附件「已重新识别」摘要弹窗 */
const visionDialogVisible = ref(false)
const visionDialogLoading = ref(false)
const visionDialogError = ref('')
const visionDialogTitle = ref('')
const visionDialogData = ref<AttachmentDetail | null>(null)
let visionDialogSeq = 0

async function openVisionSummary(item: AttachmentMeta): Promise<void> {
  const seq = ++visionDialogSeq
  visionDialogVisible.value = true
  visionDialogTitle.value = item.name
  visionDialogData.value = null
  visionDialogError.value = ''
  visionDialogLoading.value = false
  const fileId = item.file_id || (/^f_/.test(item.id) ? item.id : '')
  if (!fileId) {
    visionDialogError.value = '该附件没有可查看的识别摘要，请重新上传后再试'
    return
  }
  visionDialogLoading.value = true
  try {
    const data = await getAttachmentDetail(fileId)
    if (seq !== visionDialogSeq) return
    visionDialogData.value = data
  } catch (error) {
    if (seq !== visionDialogSeq) return
    visionDialogError.value = error instanceof Error ? error.message : '读取识别摘要失败，请稍后重试'
  } finally {
    if (seq === visionDialogSeq) visionDialogLoading.value = false
  }
}

function fillComposer(question: string): void {
  prefill.value = { text: question, ts: Date.now() }
}

/** 任务上下文里的“新建对话”：已经是空白任务会话时不再重复创建。 */
async function startNewTaskConversation(): Promise<void> {
  const before = store.activeConversationId
  await store.newTaskConversation()
  if (store.activeConversationId === before) {
    ElMessage({ message: '当前已是新的任务对话，直接输入即可', type: 'info', duration: 1600 })
  }
}

/** 任务报告和普通回答共用同一套操作栏；重新生成时按任务 ID 重跑，而不是重发文本。 */
async function retryAnswer(message: ChatMessage): Promise<void> {
  if (!message.task) {
    store.resend(message.id)
    return
  }
  const taskId = message.task.id
  let task = tasksStore.tasks.find((item) => item.id === taskId)
  if (!task) {
    await tasksStore.load()
    task = tasksStore.tasks.find((item) => item.id === taskId)
  }
  if (!task) {
    ElMessage.error('任务不存在或已删除')
    return
  }
  message.status = 'pending'
  message.ts = Date.now()
  message.error = undefined
  message.progress = undefined
  message.requestId = undefined
  message.text = ''
  const result = await tasksStore.run(task)
  store.completeTaskRun(result.task, result)
}

/** 输入框提交守卫：被拒时 composer 保留用户输入不清空 */
function composerSubmitGuard(): string | null {
  if (creditsBlocked.value) return '积分不足，请联系超级管理员分配积分'
  return null
}

/** 输入框引用随问题提交：技能走显式字段，指标/数据表/任务作为上下文提示 */
function onSubmit(
  question: string,
  attachments?: AttachmentMeta[],
  references?: ChatReference[],
  thinkingMode?: ThinkingMode,
): void {
  if (creditsBlocked.value) {
    ElMessage.warning('积分不足，请联系超级管理员分配积分')
    return
  }
  const refs = [...(references ?? [])]
  const task = store.activeTask
  if (task && !refs.some((item) => item.type === 'task') && refs.length < 6) {
    refs.push({
      type: 'task',
      label: `${task.code} ${task.name}`.slice(0, 32),
      value: task.id,
    })
  }
  const skill = refs.find((item) => item.type === 'skill')?.value
  const quote = quoted.value ?? undefined
  quoted.value = null
  void store.ask(question, attachments, {
    skill,
    references: refs,
    quote,
    thinkingMode,
    analysisContext: analysisContext.value ?? undefined,
  })
}

/** 欢迎页示例点击：prefill 项只填入输入框，其余直接发送 */
function runWelcomeExample(question: string, prefillOnly?: boolean): void {
  if (prefillOnly) fillComposer(question)
  else void store.ask(question)
}

/** 欢迎页分组图标与副标题（按标题匹配，新增分组时自动回退默认样式）。 */
const WELCOME_GROUP_META: Record<string, { icon: typeof DataAnalysis; desc: string }> = {
  取数查询: { icon: DataAnalysis, desc: '指标与明细，一句话查清' },
  异常诊断: { icon: Warning, desc: '快速定位异常计划与创意' },
  日报与对比: { icon: Document, desc: '自动生成日报与周期对比' },
  文件分析: { icon: Upload, desc: '上传表格、截图或文档提问' },
}

function welcomeGroupIcon(title: string) {
  return WELCOME_GROUP_META[title]?.icon || DataAnalysis
}

function welcomeGroupDesc(title: string): string {
  return WELCOME_GROUP_META[title]?.desc || ''
}

/* 排队问题：点击文字或编辑按钮进入行内编辑，Enter 保存、Esc 取消 */
const editingId = ref<string | null>(null)
const editingText = ref('')

function startEdit(item: QueuedItem): void {
  editingId.value = item.id
  editingText.value = item.text
}

function saveEdit(): void {
  if (editingId.value) store.updateQueued(editingId.value, editingText.value)
  editingId.value = null
}

function cancelEdit(): void {
  editingId.value = null
}

/* 排队问题：拖动把手或在把手上按 ↑ / ↓ 键调整执行顺序 */
const dragQueueId = ref<string | null>(null)
const dragPointerId = ref<number | null>(null)
const dragQueueSlot = ref<number | null>(null)
let dragQueueListEl: HTMLElement | null = null

const dragQueueFrom = computed(() =>
  dragQueueId.value ? store.queue.findIndex((item) => item.id === dragQueueId.value) : -1,
)

const dragQueueNoop = computed(() => {
  const from = dragQueueFrom.value
  const slot = dragQueueSlot.value
  if (from < 0 || slot === null) return true
  // 落在原来的位置（前 / 后相邻槽位）不算移动，不显示插入线
  return slot === from || slot === from + 1
})

function queueDropClass(index: number): Record<string, boolean> {
  if (!dragQueueId.value || dragQueueNoop.value || dragQueueSlot.value === null) return {}
  const last = store.queue.length - 1
  return {
    'drop-before': dragQueueSlot.value === index,
    'drop-after': index === last && dragQueueSlot.value === store.queue.length,
  }
}

function resetQueueDrag(): void {
  dragQueueId.value = null
  dragPointerId.value = null
  dragQueueSlot.value = null
  dragQueueListEl = null
  document.body.classList.remove('queue-dragging')
}

function startQueueDrag(event: PointerEvent, item: QueuedItem, index: number): void {
  if (event.pointerType === 'mouse' && event.button !== 0) return
  // 少于两条时把手已禁用，这里再做一次防御，避免异常事件启动拖拽
  if (store.queue.length < 2) return
  event.preventDefault()
  const handle = event.currentTarget as HTMLElement
  const list = handle.closest('.queue-list') as HTMLElement | null
  if (!list) return
  dragQueueListEl = list
  dragQueueId.value = item.id
  dragPointerId.value = event.pointerId
  dragQueueSlot.value = index
  document.body.classList.add('queue-dragging')
  try {
    handle.setPointerCapture(event.pointerId)
  } catch {
    /* 个别浏览器不支持 pointer capture 时仍可继续拖动 */
  }
  handle.focus({ preventScroll: true })
}

function onQueueDragMove(event: PointerEvent): void {
  if (!dragQueueId.value || dragPointerId.value !== event.pointerId) return
  const list = dragQueueListEl
  if (!list) return
  const cards = Array.from(list.querySelectorAll<HTMLElement>('.queue-card'))
  let slot = cards.length
  for (let i = 0; i < cards.length; i += 1) {
    const rect = cards[i].getBoundingClientRect()
    // 指针越过卡片中线后才算移动到下一槽位
    if (event.clientY < rect.top + rect.height / 2) {
      slot = i
      break
    }
  }
  dragQueueSlot.value = slot
}

function finishQueueDrag(apply: boolean): void {
  const id = dragQueueId.value
  const slot = dragQueueSlot.value
  if (apply && id && slot !== null) {
    const from = store.queue.findIndex((item) => item.id === id)
    if (from >= 0) {
      // slot 是移动前列表里的插入槽位；从后往前移时下标要减一
      const to = from < slot ? slot - 1 : slot
      if (to !== from) store.moveQueued(from, to)
    }
  }
  resetQueueDrag()
}

function onQueueDragEnd(event: PointerEvent): void {
  if (dragPointerId.value !== null && event.pointerId !== dragPointerId.value) return
  // 以松手位置再算一次：避免最后一帧 pointermove 被合并导致落点滞后
  onQueueDragMove(event)
  finishQueueDrag(true)
}

function onQueueDragCancel(event: PointerEvent): void {
  if (dragPointerId.value !== null && event.pointerId !== dragPointerId.value) return
  finishQueueDrag(false)
}

function moveQueuedItem(id: string, delta: number): void {
  const from = store.queue.findIndex((item) => item.id === id)
  if (from < 0) return
  const to = from + delta
  if (to < 0 || to >= store.queue.length) return
  store.moveQueued(from, to)
}

watch(
  () => store.queue.map((item) => item.id),
  (ids) => {
    if (editingId.value && !ids.includes(editingId.value)) editingId.value = null
    if (dragQueueId.value && !ids.includes(dragQueueId.value)) resetQueueDrag()
  },
)

/* 用户消息悬浮操作 */
async function copyQuestion(message: ChatMessage): Promise<void> {
  if (!message.text) return
  try {
    await navigator.clipboard.writeText(message.text)
    ElMessage.success('问题已复制')
  } catch {
    ElMessage.error('复制失败，请手动选择文本')
  }
}

async function copyTaskCode(): Promise<void> {
  const task = store.activeTask
  if (!task) return
  try {
    await navigator.clipboard.writeText(task.code)
    ElMessage.success(`任务标识 ${task.code} 已复制`)
  } catch {
    ElMessage.error('复制失败，请手动选择任务标识')
  }
}

function quoteAnswer(payload: QuoteRef): void {
  quoted.value = payload
  composerRef.value?.focus()
}

/** 编辑重发：移除该组问答，问题回到输入框供修改后重新发送 */
function editQuestion(message: ChatMessage): void {
  const text = message.text
  if (!store.removePair(message.id)) return
  fillComposer(text)
}

function removeQuestion(message: ChatMessage): void {
  if (store.removePair(message.id)) ElMessage.success('已删除该组问答')
}

/** 把这个问题变成定时任务：草稿写入 sessionStorage（仅当前标签页），任务页打开编辑器 */
function scheduleFromQuestion(message: ChatMessage): void {
  const name = message.text.trim().slice(0, 30) || '定时分析任务'
  try {
    window.sessionStorage.setItem('ad-agent:task-draft', JSON.stringify({ name, question: message.text }))
  } catch {
    /* sessionStorage 不可用时忽略，仅跳转 */
  }
  void router.push('/tasks')
}

// 切换对话后聚焦输入框
watch(
  () => store.activeConversationId,
  () => {
    quoted.value = null
    // 对话切换后同步该会话的分析上下文：看板下钻发起的会话有范围，普通会话为空（M01）
    const conv = store.conversations.find((item) => item.id === store.activeConversationId)
    analysisContext.value = conv?.analysisContext ?? null
    composerRef.value?.focus()
  },
)

const scroller = ref<HTMLElement | null>(null)
const composerWrap = ref<HTMLElement | null>(null)
const composerH = ref(150)
let composerObserver: ResizeObserver | null = null
const atBottom = ref(true)

function onScroll(): void {
  const element = scroller.value
  if (!element) return
  // scroll 事件一秒能来上百次：值没变就别写响应式状态，否则每次滚动都在重算模板
  const next = element.scrollHeight - element.scrollTop - element.clientHeight < 80
  if (next !== atBottom.value) atBottom.value = next
}

let bottomFrame = 0

/** 贴底合并到下一帧：流式期间多处同时要求贴底也只量一次 scrollHeight */
function scrollToBottom(): void {
  if (bottomFrame) return
  bottomFrame = window.requestAnimationFrame(() => {
    bottomFrame = 0
    const element = scroller.value
    if (element) element.scrollTop = element.scrollHeight
  })
}

/** 「回到最新」点击时平滑滚动到底部 */
function scrollToLatest(): void {
  const element = scroller.value
  if (element) element.scrollTo({ top: element.scrollHeight, behavior: 'smooth' })
}

/** 空会话显示欢迎卡：矮屏下欢迎卡高于可视区，保持在顶部，避免自动贴底裁掉标题和首组示例 */
function scrollToWelcomeTop(): void {
  if (bottomFrame) {
    window.cancelAnimationFrame(bottomFrame)
    bottomFrame = 0
  }
  const element = scroller.value
  if (element) element.scrollTop = 0
}

function alignConversationScroll(): void {
  if (store.hasMessages) scrollToBottom()
  else scrollToWelcomeTop()
}

watch(
  () => store.messages.length,
  () => {
    atBottom.value = true
    void nextTick(alignConversationScroll)
  },
)

// 流式正文增长时，只要用户仍贴在底部就继续跟到底（不再需要手动点「回到最新」）；
// 通用设置里可关闭自动滚动，关闭后保持当前位置
watch(
  () => store.messages[store.messages.length - 1]?.streamText?.length ?? 0,
  () => {
    if (atBottom.value && preferences.prefs.auto_scroll !== false) scrollToBottom()
  },
)

watch(
  () => store.messages.map((message) => message.status).join('|'),
  () => {
    if (atBottom.value) void nextTick(scrollToBottom)
  },
)

// 切换对话后：有消息回到最新消息，空会话回到欢迎卡顶部
watch(
  () => store.activeConversationId,
  () => {
    atBottom.value = true
    void nextTick(alignConversationScroll)
  },
)

onMounted(() => {
  void store.loadExamples()
  // 会话列表由侧栏统一同步；这里只负责把当前会话的消息补全（占位会话首次点开时为空）
  void store.hydrateConversation(store.activeConversationId)
  // 其他页面（看板异常等）跳转过来只填输入框，不自动发送
  const pending = store.takePendingPrefill()
  if (pending) fillComposer(pending)
  // 看板下钻带过来的统计范围：没有携带时尝试从 URL query 恢复（M01）
  const pendingContext = store.takePendingAnalysisContext()
  analysisContext.value = pendingContext ?? contextFromRoute()
  // 悬浮输入框高度会随多行输入 / 排队卡片变化：实时同步给正文留白，避免内容被压住
  if (composerWrap.value) {
    composerObserver = new ResizeObserver((entries) => {
      const height = Math.round(entries[0]?.borderBoxSize?.[0]?.blockSize ?? composerWrap.value?.offsetHeight ?? 0)
      if (height > 0) composerH.value = height
      // 留白随 CSS 变量更新后，再贴底，避免输入框长高时遮住最后一屏内容
      if (atBottom.value && store.hasMessages) void nextTick(scrollToBottom)
    })
    composerObserver.observe(composerWrap.value)
    composerH.value = composerWrap.value.offsetHeight
  }
  // 首次挂载时输入框高度变化会触发上面的观察回调；空会话保持欢迎卡在顶部
  if (!store.hasMessages) void nextTick(scrollToWelcomeTop)
})

onBeforeUnmount(() => {
  resetQueueDrag()
  composerObserver?.disconnect()
  composerObserver = null
  if (bottomFrame) {
    window.cancelAnimationFrame(bottomFrame)
    bottomFrame = 0
  }
})

// KeepAlive 缓存实例后，切回本页不再触发 onMounted：这里负责恢复滚动和跨页预填
onActivated(() => {
  const pending = store.takePendingPrefill()
  if (pending) fillComposer(pending)
  // 看板下钻带过来的统计范围：激活时补消费（KeepAlive 缓存后 onMounted 不再触发）
  const pendingContext = store.takePendingAnalysisContext()
  if (pendingContext) analysisContext.value = pendingContext
  // 从数据管理页带「导入表引用」回来时组件不会重新挂载，须在激活时补消费
  composerRef.value?.consumePendingImportedTable()
  atBottom.value = true
  void nextTick(alignConversationScroll)
})

// 右侧面板搜索结果点击后，滚动到对应消息并闪烁提示
watch(
  () => (store.highlight ? `${store.highlight.id}:${store.highlight.ts}` : ''),
  async (key) => {
    if (!key) return
    await nextTick()
    const id = key.slice(0, key.lastIndexOf(':'))
    const element = scroller.value?.querySelector<HTMLElement>(`[data-mid="${id}"]`)
    if (!element) return
    element.scrollIntoView({ behavior: 'smooth', block: 'center' })
    element.classList.remove('msg-flash')
    void element.offsetWidth // 重置动画
    element.classList.add('msg-flash')
    window.setTimeout(() => element.classList.remove('msg-flash'), 1700)
  },
)
</script>

<template>
  <div class="chat-view" :style="{ '--composer-h': `${composerH}px` }">
    <div v-if="showContextWarning && contextPressure" class="context-warning-wrap" aria-live="polite">
      <div class="context-warning">
        <span class="context-warning-dot" aria-hidden="true"></span>
        <div class="context-warning-copy">
          <strong>当前对话上下文已接近上限</strong>
          <p>
            已用约 {{ contextPressure.percent }}%（{{ contextPressure.usedK }}K /
            {{ contextPressure.windowK }}K tokens），新建对话会带入压缩上下文。
          </p>
        </div>
        <el-button
          class="context-warning-action"
          size="small"
          type="primary"
          :loading="carryingConversation"
          @click="startCarryConversation"
        >
          新建对话
        </el-button>
      </div>
    </div>
    <div ref="scroller" class="chat-scroll" @scroll="onScroll">
      <div class="chat-inner">
        <div v-if="store.activeTask" class="chat-task-context">
          <el-tooltip content="复制任务标识" placement="top" :show-after="0" :enterable="false" :hide-after="0">
            <button type="button" class="chat-task-code" @click="copyTaskCode">
              {{ store.activeTask.code }}
            </button>
          </el-tooltip>
          <span class="chat-task-name" :title="store.activeTask.name">
            {{ store.activeTask.name }}
          </span>
          <span class="chat-task-hint" :class="{ warn: contextPressure && contextPressure.ratio >= 0.75 }">
            {{ taskContextHint }}
          </span>
          <el-tooltip v-if="contextWindowLabel" :content="contextWindowTip" placement="top" :enterable="false" :show-after="0" :hide-after="0">
            <span class="chat-task-window">{{ contextWindowLabel }}</span>
          </el-tooltip>
          <button type="button" class="chat-task-exit" @click="startNewTaskConversation">
            新建对话
          </button>
        </div>

        <ContextCarryCard
          v-if="store.activeContextCarry"
          :summary="store.activeContextCarry.summary"
          :count="store.activeContextCarry.count"
          :from="store.activeContextCarry.from"
          :model="store.activeContextCarry.model"
          :compressed="store.activeContextCarry.compressed"
        />
        <p v-if="store.activeContextCarry && !store.hasMessages" class="context-carry-hint">
          上下文已接手，直接输入下一个问题。
        </p>

        <el-alert
          v-if="healthStore.loaded && !healthStore.llmReady"
          class="mode-banner"
          type="warning"
          :closable="false"
          show-icon
          title="当前为模板模式：未配置模型 API Key，只能回答有限的固定问法"
        >
          <el-button
            v-if="authStore.isSuperAdmin || !authStore.authEnabled"
            text
            type="primary"
            @click="router.push('/settings/ai-data?tab=model')"
          >
            去配置模型
          </el-button>
          <span v-else class="muted">请联系超级管理员配置模型</span>
        </el-alert>

        <section
          v-if="!store.hasMessages && !store.activeContextCarry && !store.activeHydrating"
          :key="store.activeConversationId"
          class="welcome chat-message-stream"
        >
          <div class="welcome-card">
            <span class="welcome-glow" aria-hidden="true"></span>
            <header class="welcome-head">
              <div class="welcome-kicker">
                <span class="welcome-badge">
                  <span class="welcome-badge-dot" aria-hidden="true"></span>
                  投放分析助手
                </span>
                <span class="welcome-kicker-note">查数据、看异常、写日报，一句话搞定</span>
              </div>
              <h1>问一句话，<span class="welcome-title-accent">拿到投放日报</span></h1>
              <p class="welcome-sub">
                直接输入你的问题，或从下方场景快速开始。
              </p>
            </header>
            <div class="welcome-groups">
              <div
                v-for="(group, groupIndex) in WELCOME_GROUPS"
                :key="group.title"
                class="welcome-group"
              >
                <div class="welcome-group-head">
                  <span class="welcome-group-icon" :class="`tone-${groupIndex % 4}`">
                    <el-icon :size="15"><component :is="welcomeGroupIcon(group.title)" /></el-icon>
                  </span>
                  <div class="welcome-group-copy">
                    <p class="welcome-group-title">{{ group.title }}</p>
                    <p class="welcome-group-desc">{{ welcomeGroupDesc(group.title) }}</p>
                  </div>
                </div>
                <div class="welcome-group-list">
                  <button
                    v-for="item in group.items"
                    :key="item.question"
                    type="button"
                    class="welcome-example"
                    :class="{ prefill: item.prefill }"
                    @click="runWelcomeExample(item.question, item.prefill)"
                  >
                    <span class="welcome-example-text">{{ item.label }}</span>
                    <el-icon class="welcome-example-arrow" :size="13">
                      <ArrowRight />
                    </el-icon>
                  </button>
                </div>
              </div>
            </div>
            <footer class="welcome-foot">
              <div class="capability">
                <span><el-icon :size="13"><CircleCheckFilled /></el-icon>一句话查数</span>
                <span><el-icon :size="13"><CircleCheckFilled /></el-icon>异常快速定位</span>
                <span><el-icon :size="13"><CircleCheckFilled /></el-icon>日报一键生成</span>
                <span><el-icon :size="13"><CircleCheckFilled /></el-icon>文件智能解读</span>
              </div>
              <span class="welcome-foot-note">点击示例即可开始提问</span>
            </footer>
          </div>
        </section>

        <section
          v-else-if="store.activeHydrating && !store.hasMessages"
          :key="`loading-${store.activeConversationId}`"
          class="history-loading chat-message-stream"
          aria-live="polite"
        >
          <span class="history-loading-dots" aria-hidden="true"><i></i><i></i><i></i></span>
          <span>正在加载历史消息…</span>
        </section>

        <div
          v-if="store.hasMessages"
          :key="store.activeConversationId"
          class="chat-message-stream"
        >
        <div
          v-for="message in store.messages"
          :key="message.id"
          class="message-row"
          :class="message.role"
          :data-mid="message.id"
        >
          <div v-if="message.role === 'user'" class="user-bubble-wrap">
            <div class="user-bubble">
              <span
                v-if="message.thinkingMode === 'deep' || message.thinkingMode === 'auto'"
                class="bubble-mode"
              >
                {{ message.thinkingMode === 'auto' ? '自动' : '深度思考' }}
              </span>
              <div v-if="message.quote" class="bubble-quote" :title="message.quote.text">
                <span class="bubble-quote-label">引用</span>
                <span class="bubble-quote-text">{{ message.quote.label }}</span>
              </div>
              <div v-if="message.references?.length" class="bubble-refs">
                <span
                  v-for="item in message.references"
                  :key="`${item.type}:${item.value}`"
                  class="bubble-ref"
                  :title="`${referenceKindLabel(item.type)}：${item.label}`"
                >
                  <span class="bubble-ref-kind">{{ referenceKindLabel(item.type) }}</span>
                  <span class="bubble-ref-name">{{ item.label }}</span>
                </span>
              </div>
              <span v-if="message.text" class="bubble-text">{{ message.text }}</span>
              <div v-if="message.attachments?.length" class="bubble-attach">
                <span
                  v-for="item in message.attachments"
                  :key="item.id"
                  class="bubble-file"
                  :title="item.name"
                >
                  <img v-if="item.preview_url" :src="item.preview_url" class="bubble-thumb" alt="" />
                  <el-icon v-else :size="14">
                    <VideoCamera v-if="item.kind === 'video'" />
                    <Picture v-else-if="item.kind === 'image'" />
                    <Document v-else />
                  </el-icon>
                  <span class="bubble-file-name">{{ item.name }}</span>
                  <span v-if="item.kind === 'video' && item.video?.duration_text" class="bubble-file-duration">
                    {{ item.video.duration_text }}
                  </span>
                  <button
                    v-if="(item.vision_rounds ?? 1) > 1"
                    type="button"
                    class="bubble-file-vision"
                    :title="`已按追问重新识别，点击查看当前识别摘要（第 ${item.vision_rounds} 轮）`"
                    @click.stop="openVisionSummary(item)"
                  >
                    <el-icon :size="11"><View /></el-icon>
                    已重新识别 · 第 {{ item.vision_rounds }} 轮
                  </button>
                </span>
              </div>
            </div>
            <div v-if="!message.taskPrompt" class="bubble-actions">
              <el-tooltip content="复制问题" placement="top" :show-after="0" :hide-after="0" :enterable="false">
                <button type="button" aria-label="复制问题" @click="copyQuestion(message)">
                  <el-icon :size="13"><CopyDocument /></el-icon>
                </button>
              </el-tooltip>
              <el-tooltip content="编辑后重发" placement="top" :show-after="0" :hide-after="0" :enterable="false">
                <button type="button" aria-label="编辑后重发" @click="editQuestion(message)">
                  <el-icon :size="13"><EditPen /></el-icon>
                </button>
              </el-tooltip>
              <el-tooltip content="设为定时任务" placement="top" :show-after="0" :hide-after="0" :enterable="false">
                <button type="button" aria-label="设为定时任务" @click="scheduleFromQuestion(message)">
                  <el-icon :size="13"><AlarmClock /></el-icon>
                </button>
              </el-tooltip>
              <el-tooltip content="删除这组问答" placement="top" :show-after="0" :hide-after="0" :enterable="false">
                <button type="button" class="danger" aria-label="删除这组问答" @click="removeQuestion(message)">
                  <el-icon :size="13"><Delete /></el-icon>
                </button>
              </el-tooltip>
            </div>
          </div>
          <div v-if="message.role === 'user'" class="user-avatar" aria-hidden="true">
            <el-icon :size="17"><UserFilled /></el-icon>
          </div>
          <template v-else>
            <div class="ai-avatar" aria-hidden="true">
              <BrandMark :size="32" decorative />
            </div>
            <AnswerCard
              :message="message"
              @retry="retryAnswer(message)"
              @ask="store.ask"
              @drill="fillComposer"
              @quote="quoteAnswer"
              @stop="store.stop(message.id)"
            />
          </template>
        </div>
        </div>
      </div>
    </div>

    <div ref="composerWrap" class="composer-wrap" data-tour="chat-composer">
      <!-- 回到最新：跟随输入框顶部，不遮挡正文 -->
      <Transition name="fade-up">
        <el-button v-if="!atBottom" class="back-latest" round @click="scrollToLatest">
          回到最新
        </el-button>
      </Transition>

      <!-- 排队中的问题：停留在输入框上方，可拖动把手排序 / 编辑 / 直接发送 / 删除 -->
      <TransitionGroup
        name="queue"
        tag="div"
        class="queue-list"
        :class="{ 'is-dragging': dragQueueId }"
      >
        <div
          v-for="(item, index) in store.queue"
          :key="item.id"
          class="queue-card"
          :class="[{ 'is-dragging': dragQueueId === item.id }, queueDropClass(index)]"
        >
          <template v-if="editingId === item.id">
            <el-input
              v-model="editingText"
              type="textarea"
              :autosize="{ minRows: 1, maxRows: 4 }"
              maxlength="500"
              class="queue-edit-input"
              @keydown.enter.exact.prevent="saveEdit"
              @keydown.esc.prevent="cancelEdit"
            />
            <div class="queue-edit-hint">Enter 保存 · Esc 取消</div>
          </template>
          <template v-else>
            <el-tooltip
              content="拖动调整顺序，或用 ↑ / ↓ 键"
              placement="top"
              :show-after="0"
              :hide-after="0"
              :enterable="false"
              :disabled="store.queue.length < 2 || dragQueueId !== null"
            >
              <button
                type="button"
                class="queue-drag"
                :disabled="store.queue.length < 2"
                :aria-label="`调整第 ${index + 1} 条排队消息的顺序`"
                @pointerdown="startQueueDrag($event, item, index)"
                @pointermove="onQueueDragMove"
                @pointerup="onQueueDragEnd"
                @pointercancel="onQueueDragCancel"
                @keydown.up.prevent="moveQueuedItem(item.id, -1)"
                @keydown.down.prevent="moveQueuedItem(item.id, 1)"
              />
            </el-tooltip>
            <span class="queue-tag">排队中</span>
            <span class="queue-text" title="点击编辑" @click="startEdit(item)">{{ item.text }}</span>
            <div class="queue-actions">
              <el-tooltip content="编辑" placement="top" :show-after="0" :hide-after="0" :enterable="false">
                <button class="queue-btn" aria-label="编辑" @click="startEdit(item)">
                  <el-icon :size="14"><EditPen /></el-icon>
                </button>
              </el-tooltip>
              <el-tooltip content="直接发送" placement="top" :show-after="0" :hide-after="0" :enterable="false">
                <button class="queue-btn primary" aria-label="直接发送" @click="store.sendQueuedNow(item.id)">
                  <el-icon :size="14"><Promotion /></el-icon>
                </button>
              </el-tooltip>
              <el-tooltip content="删除" placement="top" :show-after="0" :hide-after="0" :enterable="false">
                <button class="queue-btn danger" aria-label="删除" @click="store.removeQueued(item.id)">
                  <el-icon :size="14"><Delete /></el-icon>
                </button>
              </el-tooltip>
            </div>
          </template>
        </div>
      </TransitionGroup>

      <!-- 看板下钻带来的统计范围：本会话后续问题继续按同一范围统计，可清除（M01） -->
      <div v-if="analysisContextText" class="analysis-context-banner" role="status">
        <span class="analysis-context-label">本次统计范围</span>
        <span class="analysis-context-value">{{ analysisContextText }}</span>
        <button type="button" class="analysis-context-clear" title="清除统计范围，后续问题不再限定区间" @click="clearAnalysisContext">
          ×
        </button>
      </div>

      <!-- 积分用完：提示且拦截发送（最终以后端 402 为准） -->
      <div v-if="creditsBlocked" class="credits-blocked-banner" role="alert">
        <span class="credits-blocked-icon">!</span>
        <div class="credits-blocked-text">
          <strong>积分已用完，暂时无法使用 AI</strong>
          <span>当前账号的可用积分为 0，请联系超级管理员在「用户与积分」中分配积分后再继续。</span>
        </div>
      </div>

      <QuestionComposer
        ref="composerRef"
        :loading="store.loading"
        :prefill="prefill"
        :quote="quoted"
        :submit-guard="composerSubmitGuard"
        @remove-quote="quoted = null"
        @submit="onSubmit"
        @stop="store.stopActive()"
      />
    </div>
  </div>

  <el-dialog
    v-model="visionDialogVisible"
    :title="`识别摘要 · ${visionDialogTitle}`"
    width="660px"
    append-to-body
    class="vision-dialog"
  >
    <div v-if="visionDialogLoading" class="vision-dialog-state">正在读取识别摘要…</div>
    <div v-else-if="visionDialogError" class="vision-dialog-state danger">{{ visionDialogError }}</div>
    <div v-else-if="visionDialogData" class="vision-dialog-body">
      <div class="vision-dialog-meta">
        <span>已识别 {{ visionDialogData.vision_rounds || 1 }} 轮</span>
        <span v-if="visionDialogData.vision_updated_at">最近更新 {{ visionDialogData.vision_updated_at }}</span>
      </div>
      <div v-if="visionDialogData.visual_notes?.length" class="vision-notes">
        <div v-for="(note, idx) in visionDialogData.visual_notes" :key="idx" class="vision-note">
          <div class="vision-note-head">
            <span class="vision-note-round">补充 {{ note.round || idx + 1 }}</span>
            <span class="vision-note-q" :title="note.question">{{ note.question }}</span>
            <span v-if="note.frame_times?.length" class="vision-note-frames">
              重点帧 {{ note.frame_times.join('、') }}
            </span>
          </div>
          <div class="vision-note-text">{{ note.text }}</div>
        </div>
      </div>
      <div class="vision-full-label">当前完整识别内容</div>
      <pre class="vision-full-text">{{ visionDialogData.text }}</pre>
    </div>
  </el-dialog>
</template>
