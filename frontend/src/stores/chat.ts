import { computed, ref, watch } from 'vue'

import { defineStore } from 'pinia'
import { ElMessageBox } from 'element-plus'

import router from '@/router'
import { cancelChatStream, compactContext, getExamples, parseFile, postChatStream } from '@/api'
import type {
  AttachmentMeta,
  ChatReference,
  ChatRequest,
  ChatResponse,
  ContextMeta,
  ExampleItem,
  QuoteRef,
  ScheduledTask,
  StreamNodeEvent,
} from '@/api/types'
import { ApiError, setApiToken } from '@/api/http'
import { FALLBACK_EXAMPLES } from '@/constants/examples'
import { downloadText } from '@/utils/csv'

export interface TaskContext {
  id: string
  code: string
  name: string
  question: string
}

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  text: string
  question?: string
  status: 'pending' | 'success' | 'error'
  response?: ChatResponse
  error?: string
  attachments?: AttachmentMeta[]
  /** 用户引用上一条问答继续追问时的引用摘要 */
  quote?: QuoteRef
  /** 本轮显式引用（技能/指标/数据表/任务），重新生成时原样带回 */
  references?: ChatReference[]
  /** 本轮显式技能名，重新生成时保持原链路 */
  skill?: string
  /** 问题来源：app 表示看板/评估跳转 */
  source?: string
  /** 本轮实际发送的上下文种子；重新生成时优先复用 */
  contextSeed?: string
  ts?: number
  /** 本轮后端返回的上下文预算 / 自动压缩状态 */
  contextMeta?: ContextMeta
  /** SSE 实时节点进度，仅 pending 期间存在，不落盘 */
  progress?: StreamNodeEvent[]
  /** 连接中断后的自动重连状态；成功后清空 */
  reconnecting?: boolean
  reconnectAttempt?: number
  /** 本条回答的用户反馈，随会话持久化 */
  feedback?: 'up' | 'down'
  feedbackReason?: string
  /** 本轮回答的追踪码；任务报告使用任务运行追踪码，普通对话使用流式 request_id */
  requestId?: string
  /** 定时任务报告消息：用于渲染任务卡片，而不是普通问数回答 */
  task?: TaskContext
  /** 任务对话开头的用户提问气泡，保证任务对话也有正常问答上下文 */
  taskPrompt?: boolean
  /** 任务运行批次标识；同一批次重复查看时更新原消息，不重复追加 */
  taskRunAt?: string
  /** 本条回答完成时置 true，前端渐进展示报告（打字机），完成后清除 */
  streamOn?: boolean
  /** 渐进展示已输出的字符数；仅 streamOn 期间有值，不落盘 */
  revealLen?: number
}

/** 一个对话会话：侧栏只展示一条入口，内部保存完整消息。 */
export interface Conversation {
  id: string
  title: string
  messages: ChatMessage[]
  createdAt: number
  updatedAt: number
  /** 最近一次在侧栏被点开的时间，仅用于排序，不改消息时间 */
  lastOpenedAt?: number
  /** 置顶：会话列表排序时排在最前 */
  pinned?: boolean
  /** 任务对话：固定关联一个定时任务，后续提问会自动带上任务标识 */
  taskId?: string
  taskCode?: string
  taskName?: string
  taskQuestion?: string
  /** 从上一段任务对话续开时带入的最近上下文摘要 */
  contextSeed?: string
  contextCarryCount?: number
  contextCarryFrom?: string
  /** 生成续开摘要的模型；为空表示本地兜底摘要 */
  contextModel?: string
  /** 摘要是否由模型压缩生成 */
  contextCompressed?: boolean
}

/** 回收站中的对话：额外记录删除时间，用于计算保留期。 */
export interface TrashedConversation extends Conversation {
  deletedAt: number
}

/** 排队中的问题草稿：停留在输入框上方，可编辑 / 直接发送 / 删除 */
export interface QueuedItem {
  id: string
  text: string
  attachments?: AttachmentMeta[]
  references?: ChatReference[]
  skill?: string
  source?: string
  quote?: QuoteRef
}

/** 输入框引用随问题一起提交：技能走显式字段，指标/数据表作为提示词上下文 */
export interface AskOptions {
  skill?: string
  references?: ChatReference[]
  /** 引用上一条回答继续追问，发送时并入本轮上下文 */
  quote?: QuoteRef
  /** app = 软件内跳转产生的问题（看板下钻/评估试问）：通用回答不附投放域引导语 */
  source?: string
}

export interface NoticeItem {
  id: string
  ts: number
  type: 'anomaly' | 'error' | 'skill'
  title: string
  detail: string
  read: boolean
}

function newId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return crypto.randomUUID()
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`
}

const CONVERSATIONS_KEY = 'ad-agent:conversations'
const TRASH_KEY = 'ad-agent:trash-conversations'
const ACTIVE_CONVERSATION_KEY = 'ad-agent:active-conversation'
const NOTICES_KEY = 'ad-agent:notices'
// 旧版单会话存储：首次启动时迁移为一个对话，迁移后删除
const LEGACY_HISTORY_KEY = 'ad-agent:chat-history'
const LEGACY_SESSION_KEY = 'ad-agent:session-id'
const MAX_CONVERSATIONS = 50
const MAX_PERSISTED = 20
const MAX_TRASH = 100

/** 通知持久化：刷新后仍能看到最近的异常/失败/技能学习提醒 */
function loadNotices(): NoticeItem[] {
  try {
    const raw = window.localStorage.getItem(NOTICES_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return parsed
      .filter(
        (item): item is NoticeItem =>
          !!item &&
          typeof item === 'object' &&
          typeof (item as NoticeItem).id === 'string' &&
          typeof (item as NoticeItem).title === 'string',
      )
      .slice(0, 20)
  } catch {
    return []
  }
}
/** 回收站保留天数：到期后自动清理 */
export const TRASH_RETENTION_DAYS = 30
const TRASH_RETENTION_MS = TRASH_RETENTION_DAYS * 24 * 60 * 60 * 1000

function clip(text: string, max = 28): string {
  const clean = text.replace(/\s+/g, ' ').trim()
  return clean.length > max ? `${clean.slice(0, max)}…` : clean
}

function normalizeMessages(input: unknown): ChatMessage[] {
  if (!Array.isArray(input)) return []
  return input
    .filter(
      (item): item is ChatMessage =>
        !!item &&
        typeof item === 'object' &&
        typeof (item as ChatMessage).id === 'string' &&
        ((item as ChatMessage).role === 'user' || (item as ChatMessage).role === 'assistant') &&
        typeof (item as ChatMessage).text === 'string' &&
        // queued / pending 状态不恢复，避免刷新后出现无法推进的气泡
        ((item as ChatMessage).status === 'success' || (item as ChatMessage).status === 'error'),
    )
    .slice(-MAX_PERSISTED)
    // 打字机状态是纯前端瞬时态：恢复历史时不重播渐进展示
    .map((item) => {
      item.streamOn = undefined
      item.revealLen = undefined
      return item
    })
}

function titleFromMessages(messages: ChatMessage[]): string {
  const first = messages.find((message) => message.role === 'user' && message.text.trim())
  return first ? clip(first.text) : '新对话'
}

function contextText(message: ChatMessage): string {
  const text = message.text || message.response?.report || message.error || ''
  return text.replace(/\s+/g, ' ').trim()
}

/** 引用追问与任务续开共用的 context_seed；重新生成必须复用同一份。 */
function composeContextSeed(quote?: QuoteRef, previous?: string): string {
  const quoteText = quote?.text?.trim()
  return [
    quoteText ? `【用户引用的上一条问答】\n${quoteText}` : '',
    previous ?? '',
  ]
    .filter(Boolean)
    .join('\n\n')
    .slice(0, 2000)
}

/** 任务对话续开：取最近几轮问答生成轻量摘要，不复制完整长报告。 */
function buildContextSeed(conv: Conversation): { summary: string; count: number } {
  const recent = conv.messages
    .filter((message) => message.status === 'success' || message.status === 'error')
    .map((message) => ({ role: message.role, text: contextText(message) }))
    .filter((item) => item.text.length > 0)
    .slice(-6)
  const lines = recent.map(
    (item) => `- ${item.role === 'user' ? '用户' : '助手'}：${clip(item.text, 180)}`,
  )
  const previous = conv.contextSeed ? `更早上下文：${clip(conv.contextSeed, 300)}` : ''
  const summary = [
    previous,
    lines.length ? `【上一段任务对话的最近上下文】\n${lines.join('\n')}` : '',
  ]
    .filter(Boolean)
    .join('\n\n')
    .slice(0, 1800)
  return { summary, count: recent.length }
}

/** 交给当前模型压缩最近对话；失败时回退到本地摘要，不阻断续开。 */
async function compactTaskContext(conv: Conversation): Promise<{
  summary: string
  count: number
  model?: string
  compressed: boolean
}> {
  const fallback = buildContextSeed(conv)
  const recent = conv.messages
    .filter((message) => message.status === 'success' || message.status === 'error')
    .slice(-12)
    .map((message) => ({
      role: message.role,
      text: contextText(message),
    }))
    .filter((item) => item.text.trim())
  if (conv.contextSeed && conv.contextSeed !== fallback.summary) {
    recent.unshift({ role: 'assistant', text: `更早上下文：${conv.contextSeed.slice(0, 300)}` })
  }
  if (!recent.length) {
    return { ...fallback, compressed: false }
  }
  try {
    const result = await compactContext({
      messages: recent,
      task_name: conv.taskName || '定时任务',
      task_code: conv.taskCode || '',
      max_chars: 1800,
    })
    if (result.summary.trim()) {
      return {
        summary: result.summary.trim(),
        count: result.count || recent.length,
        model: result.model,
        compressed: result.compressed,
      }
    }
  } catch {
    /* 模型不可用时保持本地兜底 */
  }
  return { ...fallback, compressed: false }
}

function createConversation(): Conversation {
  const ts = Date.now()
  return { id: newId(), title: '新对话', messages: [], createdAt: ts, updatedAt: ts }
}

function normalizeConversation(input: unknown): Conversation | null {
  if (!input || typeof input !== 'object') return null
  const item = input as Conversation
  if (typeof item.id !== 'string' || !Array.isArray(item.messages)) return null
  const messages = normalizeMessages(item.messages)
  const createdAt = Number(item.createdAt) || Date.now()
  return {
    id: item.id,
    title: item.title?.trim() || titleFromMessages(messages),
    messages,
    createdAt,
    updatedAt: Number(item.updatedAt) || createdAt,
    lastOpenedAt: Number(item.lastOpenedAt) || undefined,
    pinned: Boolean(item.pinned),
    taskId: typeof item.taskId === 'string' ? item.taskId : undefined,
    taskCode: typeof item.taskCode === 'string' ? item.taskCode : undefined,
    taskName: typeof item.taskName === 'string' ? item.taskName : undefined,
    taskQuestion: typeof item.taskQuestion === 'string' ? item.taskQuestion : undefined,
    contextSeed: typeof item.contextSeed === 'string' ? item.contextSeed : undefined,
    contextCarryCount: Number(item.contextCarryCount) || undefined,
    contextCarryFrom: typeof item.contextCarryFrom === 'string' ? item.contextCarryFrom : undefined,
    contextModel: typeof item.contextModel === 'string' ? item.contextModel : undefined,
    contextCompressed:
      typeof item.contextCompressed === 'boolean' ? item.contextCompressed : undefined,
  }
}

function loadConversations(): Conversation[] {
  try {
    const raw = window.localStorage.getItem(CONVERSATIONS_KEY)
    if (raw) {
      const parsed: unknown = JSON.parse(raw)
      if (Array.isArray(parsed)) {
        const list = parsed
          .map((item) => normalizeConversation(item))
          .filter((item): item is Conversation => item !== null)
          .slice(0, MAX_CONVERSATIONS)
        if (list.length) return list
      }
    }
  } catch {
    /* localStorage 不可用时忽略 */
  }

  // 旧版单会话迁移：沿用原 session_id，保证后端多轮上下文不断
  try {
    const legacyMessages = normalizeMessages(
      JSON.parse(window.localStorage.getItem(LEGACY_HISTORY_KEY) ?? '[]'),
    )
    if (legacyMessages.length) {
      const id = window.localStorage.getItem(LEGACY_SESSION_KEY) || newId()
      const createdAt = legacyMessages[0].ts ?? Date.now()
      const updatedAt = legacyMessages[legacyMessages.length - 1].ts ?? createdAt
      window.localStorage.removeItem(LEGACY_HISTORY_KEY)
      window.localStorage.removeItem(LEGACY_SESSION_KEY)
      return [
        { id, title: titleFromMessages(legacyMessages), messages: legacyMessages, createdAt, updatedAt },
      ]
    }
  } catch {
    /* localStorage 不可用时忽略 */
  }
  return []
}

function loadActiveId(list: Conversation[]): string {
  try {
    const stored = window.localStorage.getItem(ACTIVE_CONVERSATION_KEY)
    if (stored && list.some((item) => item.id === stored)) return stored
  } catch {
    /* localStorage 不可用时忽略 */
  }
  return list[0]?.id ?? ''
}

function serializeMessage(message: ChatMessage): ChatMessage {
  const copy: ChatMessage = { ...message }
  // 完成后仍保留精简的思考步骤，刷新后“展开全部过程”不会退回只剩最终 trace
  if (copy.progress?.length) {
    copy.progress = copy.progress.map(({ type, node, status, duration_ms, summary }) => ({
      type,
      node,
      status,
      duration_ms,
      summary,
    }))
  } else {
    delete copy.progress
  }
  // 附件只保留元数据，preview_url 是 blob URL，刷新后失效也不应落盘
  if (!copy.attachments?.length) return copy
  return {
    ...copy,
    attachments: copy.attachments.map(({ id, name, size, mime, kind, file_id }) => ({
      id,
      name,
      size,
      mime,
      kind,
      file_id,
    })),
  }
}

function persistTrash(list: TrashedConversation[]): void {
  try {
    const payload = list.map((item) => ({
      ...item,
      messages: item.messages.slice(-MAX_PERSISTED).map(serializeMessage),
    }))
    window.localStorage.setItem(TRASH_KEY, JSON.stringify(payload))
  } catch {
    /* localStorage 不可用时忽略 */
  }
}

/** 读取回收站：自动丢弃超过保留期的记录，避免启动后还存在过期数据。 */
function loadTrash(): TrashedConversation[] {
  try {
    const raw = window.localStorage.getItem(TRASH_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    const now = Date.now()
    const list = parsed
      .map((item) => {
        const conversation = normalizeConversation(item)
        if (!conversation) return null
        const deletedAt = Number((item as { deletedAt?: unknown }).deletedAt) || now
        return { ...conversation, deletedAt }
      })
      .filter(
        (item): item is TrashedConversation =>
          item !== null && now - item.deletedAt < TRASH_RETENTION_MS,
      )
      .sort((a, b) => b.deletedAt - a.deletedAt)
      .slice(0, MAX_TRASH)
    if (list.length !== parsed.length) persistTrash(list)
    return list
  } catch {
    return []
  }
}

export const useChatStore = defineStore('chat', () => {
  const conversations = ref<Conversation[]>(loadConversations())
  if (!conversations.value.length) conversations.value = [createConversation()]
  const trash = ref<TrashedConversation[]>(loadTrash())
  const activeId = ref<string>(loadActiveId(conversations.value))
  if (!conversations.value.some((item) => item.id === activeId.value)) {
    activeId.value = conversations.value[0].id
  }

  const activeConversation = computed(
    () => conversations.value.find((item) => item.id === activeId.value) ?? conversations.value[0],
  )
  const activeTask = computed<TaskContext | null>(() => {
    const conv = activeConversation.value
    if (!conv?.taskId) return null
    return {
      id: conv.taskId,
      code: conv.taskCode || '#-',
      name: conv.taskName || '定时任务',
      question: conv.taskQuestion || '',
    }
  })
  const activeContextCarry = computed(() => {
    const conv = activeConversation.value
    if (!conv?.contextSeed) return null
    return {
      summary: conv.contextSeed,
      count: conv.contextCarryCount ?? 0,
      from: conv.contextCarryFrom || '',
      model: conv.contextModel || '',
      compressed: Boolean(conv.contextCompressed),
    }
  })
  /** 当前对话最近一轮的模型窗口占用情况 */
  const activeContextMeta = computed<ContextMeta | null>(() => {
    const list = activeConversation.value?.messages ?? []
    for (let index = list.length - 1; index >= 0; index -= 1) {
      const meta = list[index]?.contextMeta
      if (meta) return meta
    }
    return null
  })
  const messages = computed<ChatMessage[]>(() => activeConversation.value?.messages ?? [])
  const sessionId = computed(() => activeConversation.value?.id ?? '')
  const activeConversationId = computed(() => activeConversation.value?.id ?? '')
  /** 置顶优先，其余按“最近更新或最近点开”倒序，供侧栏展示 */
  const sortedConversations = computed(() =>
    [...conversations.value].sort((a, b) => {
      const pinDiff = Number(b.pinned ?? false) - Number(a.pinned ?? false)
      if (pinDiff) return pinDiff
      const aRecent = Math.max(a.updatedAt, a.lastOpenedAt ?? 0)
      const bRecent = Math.max(b.updatedAt, b.lastOpenedAt ?? 0)
      return bRecent - aRecent
    }),
  )

  /** 会话落盘合并到一次，避免流式进度每次事件都全量序列化导致主线程卡顿 */
  let persistTimer: number | undefined

  function persistConversations(): void {
    persistTimer = undefined
    try {
      const payload = conversations.value.map((item) => ({
        ...item,
        messages: item.messages
          .filter((message) => message.status === 'success' || message.status === 'error')
          .slice(-MAX_PERSISTED)
          .map(serializeMessage),
      }))
      window.localStorage.setItem(CONVERSATIONS_KEY, JSON.stringify(payload))
    } catch {
      /* localStorage 不可用时忽略 */
    }
  }

  watch(
    conversations,
    () => {
      window.clearTimeout(persistTimer)
      persistTimer = window.setTimeout(persistConversations, 250)
    },
    { deep: true },
  )

  // 关闭或刷新页面前补写最后一次变更，避免防抖窗口内丢数据
  window.addEventListener('pagehide', () => {
    if (persistTimer !== undefined) {
      window.clearTimeout(persistTimer)
      persistConversations()
    }
  })

  watch(activeId, (value) => {
    try {
      window.localStorage.setItem(ACTIVE_CONVERSATION_KEY, value)
    } catch {
      /* localStorage 不可用时忽略 */
    }
  })

  watch(trash, (list) => persistTrash(list), { deep: true })

  const trashCount = computed(() => trash.value.length)

  const examples = ref<ExampleItem[]>(FALLBACK_EXAMPLES)

  /** 开启新对话：保留旧对话，新建一条空白会话并切换过去；排队中的问题不丢弃。 */
  function newConversation(): void {
    const current = activeConversation.value
    if (current && !current.messages.length) {
      // 当前已是空白会话，不重复创建入口
      highlight.value = null
      return
    }
    const conv = createConversation()
    conversations.value = [conv, ...conversations.value].slice(0, MAX_CONVERSATIONS)
    activeId.value = conv.id
    highlight.value = null
  }

  /** 任务对话续开：保留任务标识，并由当前模型压缩最近上下文。 */
  async function newTaskConversation(): Promise<void> {
    const current = activeConversation.value
    if (!current?.taskId) {
      newConversation()
      return
    }
    const carry = buildContextSeed(current)
    const ts = Date.now()
    const base = `${current.taskCode || '#-'} ${current.taskName || '定时任务'}`
    const siblings = conversations.value.filter((item) => item.taskId === current.taskId).length
    const conv: Conversation = {
      id: newId(),
      title: `${base}${siblings ? ` ${siblings + 1}` : ''}`.slice(0, 40),
      messages: [],
      createdAt: ts,
      updatedAt: ts,
      taskId: current.taskId,
      taskCode: current.taskCode,
      taskName: current.taskName,
      taskQuestion: current.taskQuestion,
      contextSeed: carry.summary || current.contextSeed,
      contextCarryCount: carry.count || current.contextCarryCount,
      contextCarryFrom: current.title,
      contextCompressed: false,
    }
    conversations.value = [conv, ...conversations.value].slice(0, MAX_CONVERSATIONS)
    activeId.value = conv.id
    highlight.value = null

    const compressed = await compactTaskContext(current)
    const target = conversations.value.find((item) => item.id === conv.id)
    if (!target || !compressed.summary) return
    target.contextSeed = compressed.summary
    target.contextCarryCount = compressed.count
    target.contextCompressed = compressed.compressed
    target.contextModel = compressed.model
    target.updatedAt = Date.now()
  }

  function openConversation(id: string): void {
    const conv = conversations.value.find((item) => item.id === id)
    if (!conv) return
    // 点击即视为最近使用：只更新排序时间，不改消息时间，让该会话升到未置顶区最上面
    conv.lastOpenedAt = Date.now()
    if (id === activeId.value) return
    activeId.value = id
    highlight.value = null
  }

  function taskContextOf(task: ScheduledTask): TaskContext {
    return {
      id: task.id,
      code: task.code || '#-',
      name: task.name,
      question: task.question,
    }
  }

  /** 任务对话始终保留任务问题这条用户消息，进入运行/查看时都能看到完整问答。 */
  function ensureTaskPrompt(conv: Conversation, task: ScheduledTask): void {
    const question = task.question.trim()
    if (!question) return
    const existing = conv.messages.find((item) => item.taskPrompt)
    if (existing) return
    conv.messages.unshift({
      id: newId(),
      role: 'user',
      text: question,
      status: 'success',
      taskPrompt: true,
      ts: conv.createdAt || Date.now(),
    })
  }

  /** 找到任务专属对话；没有就创建一条，和普通对话一起出现在侧栏。 */
  function ensureTaskConversation(task: ScheduledTask, activate = true): Conversation {
    const taskCtx = taskContextOf(task)
    let conv = conversations.value.find((item) => item.taskId === task.id)
    if (!conv) {
      const ts = Date.now()
      conv = {
        id: newId(),
        title: `${taskCtx.code} ${taskCtx.name}`.slice(0, 40),
        messages: task.question.trim()
          ? [
              {
                id: newId(),
                role: 'user',
                text: task.question.trim(),
                status: 'success',
                taskPrompt: true,
                ts,
              },
            ]
          : [],
        createdAt: ts,
        updatedAt: ts,
        taskId: taskCtx.id,
        taskCode: taskCtx.code,
        taskName: taskCtx.name,
        taskQuestion: taskCtx.question,
      }
      conversations.value = [conv, ...conversations.value].slice(0, MAX_CONVERSATIONS)
    } else {
      conv.title = `${taskCtx.code} ${taskCtx.name}`.slice(0, 40)
      conv.taskCode = taskCtx.code
      conv.taskName = taskCtx.name
      conv.taskQuestion = taskCtx.question
      ensureTaskPrompt(conv, task)
    }
    conv.lastOpenedAt = Date.now()
    if (activate) {
      activeId.value = conv.id
      highlight.value = null
    }
    return conv
  }

  /** 打开任务报告对话：同一运行批次重复查看时只刷新原消息，不重复追加。 */
  function openTaskReport(
    task: ScheduledTask,
    options: {
      pending?: boolean
      runAt?: string
      report?: string
      error?: string
      activate?: boolean
      /** 运行结束写回结果时才允许覆盖 pending 消息 */
      finish?: boolean
    } = {},
  ): string {
    const conv = ensureTaskConversation(task, options.activate !== false)
    const taskCtx = taskContextOf(task)
    const pending = Boolean(options.pending)
    const runAt =
      options.runAt || (pending ? `pending:${Date.now()}` : task.last_run_at || 'never')
    const report = options.report ?? task.last_report ?? ''
    const error = options.error ?? (task.last_status === 'failed' ? task.last_error : '')
    const requestId = pending ? '' : String(task.last_request_id || '').trim()
    const status: ChatMessage['status'] = pending ? 'pending' : error ? 'error' : 'success'
    // 运行刚结束写回报告、以及打开/查看报告时都渐进展示；历史对话恢复不重播
    const streamOn =
      status === 'success' &&
      Boolean(report.trim()) &&
      Boolean(options.finish || options.activate !== false)

    const pendingMessage = conv.messages.find(
      (item) => item.task?.id === task.id && item.status === 'pending',
    )
    // 查看任务时如果仍在运行，保留运行中状态，等 completeTaskRun 再写回结果
    if (pendingMessage && !pending && !options.finish) return conv.id

    let message = pendingMessage
    if (!message) {
      message = conv.messages.find((item) => item.task?.id === task.id && item.taskRunAt === runAt)
    }
    if (message) {
      message.text = report
      message.error = error
      message.status = status
      message.task = taskCtx
      message.taskRunAt = runAt
      message.question = task.question || message.question
      if (requestId) message.requestId = requestId
      else if (pending) message.requestId = undefined
      message.streamOn = streamOn
      message.revealLen = streamOn ? 0 : undefined
      message.ts = Date.now()
    } else {
      conv.messages.push({
        id: newId(),
        role: 'assistant',
        text: report,
        question: task.question || undefined,
        status,
        error,
        task: taskCtx,
        taskRunAt: runAt,
        requestId: requestId || undefined,
        streamOn: streamOn || undefined,
        revealLen: streamOn ? 0 : undefined,
        ts: Date.now(),
      })
    }
    conv.updatedAt = Date.now()
    return conv.id
  }

  /** 点击「运行」：先进入任务对话并显示运行中，执行结束后原地刷新报告。 */
  function openTaskRun(task: ScheduledTask): string {
    return openTaskReport(task, {
      pending: true,
      runAt: `pending:${Date.now()}`,
      report: '',
      error: '',
    })
  }

  /** 运行结束后把结果写回任务对话里的同一条消息。 */
  function completeTaskRun(
    task: ScheduledTask,
    result: { ok: boolean; report: string; error: string },
  ): void {
    openTaskReport(task, {
      runAt: task.last_run_at || `done:${Date.now()}`,
      report: result.report,
      error: result.ok ? '' : result.error,
      activate: false,
      finish: true,
    })
  }

  function conversationHasPending(id: string): boolean {
    const conv = conversations.value.find((item) => item.id === id)
    return !!conv?.messages.some((message) => message.status === 'pending')
  }

  /** 任务列表刷新后，把最新运行追踪码补到历史任务消息上，避免旧对话没有追踪码。 */
  function syncTaskTraces(items: ScheduledTask[]): void {
    const traces = new Map(
      items
        .map(
          (item) =>
            [
              item.id,
              {
                requestId: String(item.last_request_id || '').trim(),
                runAt: String(item.last_run_at || '').trim(),
              },
            ] as const,
        )
        .filter(([, trace]) => Boolean(trace.requestId && trace.runAt)),
    )
    if (!traces.size) return
    for (const conv of conversations.value) {
      for (const message of conv.messages) {
        if (!message.task || message.status === 'pending') continue
        const trace = traces.get(message.task.id)
        // 只补“这一条消息对应的运行批次”，避免把最新一次运行的追踪码贴到旧报告上
        if (trace && message.taskRunAt === trace.runAt) {
          message.requestId = trace.requestId
          if (!message.question && message.task.question) message.question = message.task.question
        }
      }
    }
  }

  /** 删除指定对话：移入回收站保留 30 天；正在生成回答的对话不允许删除。 */
  function deleteConversations(ids: string[]): number {
    const targetIds = new Set(
      ids.filter((id) => {
        const conv = conversations.value.find((item) => item.id === id)
        return !!conv && !conv.messages.some((message) => message.status === 'pending')
      }),
    )
    if (!targetIds.size) return 0

    const deletedAt = Date.now()
    const removed = conversations.value
      .filter((item) => targetIds.has(item.id))
      .map((item) => ({ ...item, deletedAt }))
    trash.value = [...removed, ...trash.value].slice(0, MAX_TRASH)

    conversations.value = conversations.value.filter((item) => !targetIds.has(item.id))
    if (!conversations.value.length) conversations.value = [createConversation()]
    if (targetIds.has(activeId.value)) {
      activeId.value = [...conversations.value].sort((a, b) => b.updatedAt - a.updatedAt)[0].id
      highlight.value = null
    }
    return targetIds.size
  }

  function deleteConversation(id: string): boolean {
    return deleteConversations([id]) > 0
  }

  /** 从回收站恢复对话并切换到该对话。 */
  function restoreConversation(id: string): boolean {
    const item = trash.value.find((entry) => entry.id === id)
    if (!item) return false
    trash.value = trash.value.filter((entry) => entry.id !== id)
    const { deletedAt: _deletedAt, ...conversation } = item
    if (conversations.value.some((entry) => entry.id === conversation.id)) {
      conversation.id = newId()
    }
    conversations.value = [conversation, ...conversations.value].slice(0, MAX_CONVERSATIONS)
    activeId.value = conversation.id
    return true
  }

  /** 彻底删除回收站中的单个对话。 */
  function purgeConversation(id: string): boolean {
    const before = trash.value.length
    trash.value = trash.value.filter((item) => item.id !== id)
    return trash.value.length < before
  }

  /** 清空回收站，返回清理数量。 */
  function emptyTrash(): number {
    const count = trash.value.length
    trash.value = []
    return count
  }

  /** 清理超过保留期的记录，返回清理数量。 */
  function purgeExpiredTrash(): number {
    const deadline = Date.now() - TRASH_RETENTION_MS
    const before = trash.value.length
    trash.value = trash.value.filter((item) => item.deletedAt > deadline)
    return before - trash.value.length
  }

  const loading = computed(() =>
    conversations.value.some((item) =>
      item.messages.some((message) => message.status === 'pending' && !message.task),
    ),
  )
  const hasMessages = computed(() => messages.value.length > 0)
  const queue = ref<QueuedItem[]>([])
  const queueCount = computed(() => queue.value.length)

  /** 右侧面板定位消息用：id + 时间戳保证重复点击同一结果也能再次触发滚动 */
  const highlight = ref<{ id: string; ts: number } | null>(null)

  function highlightMessage(id: string): void {
    highlight.value = { id, ts: Date.now() }
  }

  const notices = ref<NoticeItem[]>(loadNotices())
  const unreadNotices = computed(() => notices.value.filter((item) => !item.read).length)

  watch(
    notices,
    (list) => {
      try {
        window.localStorage.setItem(NOTICES_KEY, JSON.stringify(list.slice(0, 20)))
      } catch {
        /* localStorage 不可用时忽略 */
      }
    },
    { deep: true },
  )

  function pushNotice(type: NoticeItem['type'], title: string, detail: string): void {
    notices.value = [{ id: newId(), ts: Date.now(), type, title, detail, read: false }, ...notices.value].slice(0, 20)
  }

  function markNoticesRead(): void {
    for (const item of notices.value) item.read = true
  }

  function markNoticeRead(id: string): void {
    const target = notices.value.find((item) => item.id === id)
    if (target) target.read = true
  }

  function removeNotice(id: string): void {
    notices.value = notices.value.filter((item) => item.id !== id)
  }

  /** 发送前把本地文件逐个换成后端 file_id；已解析过的附件直接复用。 */
  async function uploadAttachments(
    attachments?: AttachmentMeta[],
    requestId?: string,
  ): Promise<string[]> {
    if (!attachments?.length) return []
    const missing = attachments.find(
      (item) => !item.file && !item.file_id && !/^f_/.test(item.id),
    )
    if (missing) {
      throw new Error(`附件「${missing.name}」已失效，请重新上传后再发送`)
    }
    const ids: string[] = []
    for (const item of attachments) {
      if (item.file_id || /^f_/.test(item.id)) {
        ids.push(item.file_id || item.id)
        continue
      }
      const parsed = await parseFile(item.file as File, requestId)
      if (!parsed.file_id) {
        throw new Error(`附件「${item.name}」上传失败，请重试`)
      }
      item.file_id = parsed.file_id
      ids.push(parsed.file_id)
    }
    return ids
  }

  function ownerOf(messageId: string): Conversation | undefined {
    return conversations.value.find((item) =>
      item.messages.some((message) => message.id === messageId),
    )
  }

  /** 进行中请求的中断句柄：停止生成用 */
  const controllers = new Map<string, AbortController>()
  /** 与后台流式会话对应，断线重连和停止都依赖同一个 request_id */
  const streamIds = new Map<string, string>()

  function stop(messageId: string): void {
    controllers.get(messageId)?.abort()
    const streamId = streamIds.get(messageId)
    if (streamId) void cancelChatStream(streamId)
  }

  function isAbortError(error: unknown): boolean {
    return error instanceof DOMException && error.name === 'AbortError'
  }

  /** 后端开启 API_TOKEN 后 401：弹窗收集令牌，写入 localStorage 供后续请求自动携带 */
  async function promptApiToken(): Promise<string | null> {
    try {
      const { value } = await ElMessageBox.prompt(
        '后端已开启访问鉴权（API_TOKEN），请输入访问令牌后重试。令牌会保存在本机浏览器。',
        '需要访问令牌',
        { confirmButtonText: '确认', cancelButtonText: '取消', inputType: 'password' },
      )
      return value?.trim() || null
    } catch {
      return null
    }
  }

  async function run(
    id: string,
    payload: ChatRequest,
    attachments?: AttachmentMeta[],
  ): Promise<void> {
    const target = ownerOf(id)?.messages.find((message) => message.id === id)
    if (!target) return
    const conversation = ownerOf(id)

    const controller = new AbortController()
    controllers.set(id, controller)
    // 本次回答的后台流 ID：断线重连、停止生成共用
    const streamId = newId()
    streamIds.set(id, streamId)
    // 先把本轮追踪码挂到消息上：即使流式中断、没有完整 response，也能定位问题
    target.requestId = streamId
    // 附件只上传一次；401 重试时复用 file_id
    let attachmentIds: string[] | null = null

    const send = async (): Promise<void> => {
      if (attachmentIds === null) attachmentIds = await uploadAttachments(attachments, streamId)
      target.response = await postChatStream(
        { ...payload, request_id: streamId, attachment_ids: attachmentIds },
        {
          onNode: (event) => {
            // 重连时 Last-Event-ID 之前的节点不会重复；万一重复按 seq 去重
            if (event.seq && (target.progress ?? []).some((item) => item.seq === event.seq)) return
            target.reconnecting = false
            target.reconnectAttempt = undefined
            const progress = target.progress ?? []
            if (event.type === 'node_start') {
              // 新节点开始即把上一步收口，避免旧步骤一直转圈
              target.progress = [
                ...progress.map((item) =>
                  item.status === 'running' ? { ...item, status: 'success' } : item,
                ),
                event,
              ]
              return
            }
            // 完成事件复用同节点的 start 占位，不重复追加一行
            const index = progress.findIndex(
              (item) => item.type === 'node_start' && item.node === event.node,
            )
            if (index >= 0) {
              const next = [...progress]
              next[index] = event
              target.progress = next
            } else {
              target.progress = [...progress, event]
            }
          },
          onReconnect: (attempt) => {
            target.reconnecting = true
            target.reconnectAttempt = attempt
          },
          signal: controller.signal,
        },
      )
    }

    const finishSuccess = (): void => {
      target.reconnecting = false
      target.reconnectAttempt = undefined
      target.status = 'success'
      target.requestId = target.response?.request_id || target.requestId || streamId
      target.contextMeta = target.response?.context_meta
      // 报告非空时开启打字机展示，避免整段报告一次性跳出
      if ((target.response?.report ?? '').trim()) target.streamOn = true
      const anomalies = target.response?.anomalies ?? []
      if (anomalies.length) {
        pushNotice(
          'anomaly',
          `发现 ${anomalies.length} 条指标异常`,
          anomalies
            .map((a) => `${a.object}：${a.metric_label ?? a.metric} ${a.value}`)
            .join('；')
            .slice(0, 80),
        )
      }
    }

    const fail = (message: string): void => {
      target.status = 'error'
      target.error = message
      target.reconnecting = false
      target.reconnectAttempt = undefined
      pushNotice('error', '请求执行失败', message.slice(0, 80))
    }

    let authRetried = false
    try {
      try {
        await send()
        finishSuccess()
      } catch (error) {
        if (isAbortError(error)) {
          target.status = 'error'
          target.error = '已停止生成'
          target.reconnecting = false
          target.reconnectAttempt = undefined
        } else if (error instanceof ApiError && error.status === 401 && !authRetried) {
          // 令牌缺失/失效：收集一次并重试
          authRetried = true
          const token = await promptApiToken()
          if (!token) {
            fail('需要 API 访问令牌：可在「设置 → 数据管理」填写后重试')
          } else {
            setApiToken(token)
            try {
              await send()
              finishSuccess()
            } catch (retryError) {
              fail(
                isAbortError(retryError)
                  ? '已停止生成'
                  : retryError instanceof Error
                    ? retryError.message
                    : '请求失败，请稍后重试',
              )
            }
          }
        } else {
          fail(error instanceof Error ? error.message : '请求失败，请稍后重试')
        }
      }
    } finally {
      controllers.delete(id)
      streamIds.delete(id)
      if (conversation) conversation.updatedAt = Date.now()
      processQueue()
    }
  }

  /** 这些短追问默认仍在上一轮的数据/附件上下文里，没重新上传时自动带上最近附件。 */
  function shouldCarryAttachments(text: string): boolean {
    return /^(重新|重来|重算|重判|再|按|这个|那个|它|继续|接着|还有|改成|改为|换成|分析|看|为什么|怎么|哪)/.test(
      (text || '').trim(),
    )
  }

  function usableAttachments(attachments?: AttachmentMeta[]): boolean {
    return !!attachments?.length &&
      attachments.every((item) => !!item.file || !!item.file_id || /^f_/.test(item.id))
  }

  function latestAttachments(
    conv: Conversation | undefined,
    beforeIndex?: number,
  ): AttachmentMeta[] | undefined {
    if (!conv) return undefined
    const start = Math.min(beforeIndex ?? conv.messages.length, conv.messages.length) - 1
    for (let i = start; i >= 0; i -= 1) {
      const attachments = conv.messages[i].attachments
      if (usableAttachments(attachments)) return attachments
    }
    return undefined
  }

  function contextAttachments(
    text: string,
    conv: Conversation | undefined,
    attachments?: AttachmentMeta[],
  ): AttachmentMeta[] | undefined {
    if (attachments?.length) return attachments
    if (!shouldCarryAttachments(text)) return undefined
    return latestAttachments(conv)
  }

  async function startAsk(
    text: string,
    attachments?: AttachmentMeta[],
    options?: AskOptions,
  ): Promise<void> {
    const ts = Date.now()
    const conv = activeConversation.value ?? conversations.value[0]
    if (!conv) return
    // 仅附件消息给一个默认问题，后端 ChatRequest.question 要求非空
    const question = text || (attachments?.length ? '请分析附件内容' : '')
    const quote = options?.quote
    const contextSeed = composeContextSeed(quote, conv.contextSeed)
    const turnMeta = {
      quote,
      references: options?.references,
      skill: options?.skill,
      source: options?.source,
      contextSeed,
    }
    conv.messages.push({
      id: newId(),
      role: 'user',
      text: question,
      status: 'success',
      attachments,
      ...turnMeta,
      ts,
    })
    if (conv.title === '新对话') {
      conv.title = text.trim() ? clip(text) : attachments?.[0]?.name ? clip(attachments[0].name) : '新对话'
    }
    conv.updatedAt = ts
    const assistantId = newId()
    conv.messages.push({
      id: assistantId,
      role: 'assistant',
      text: '',
      question,
      status: 'pending',
      attachments,
      ...turnMeta,
      ts,
    })
    await run(
      assistantId,
      {
        question,
        session_id: conv.id,
        skill: options?.skill,
        references: options?.references,
        context_seed: contextSeed,
        source: options?.source,
      },
      attachments,
    )
  }

  /** 当前请求结束后按顺序出队下一个排队问题。 */
  function processQueue(): void {
    const [next] = queue.value
    if (!next) return
    queue.value = queue.value.slice(1)
    void startAsk(next.text, next.attachments, {
      skill: next.skill,
      references: next.references,
      quote: next.quote,
      source: next.source,
    })
  }

  async function ask(
    question: string,
    attachments?: AttachmentMeta[],
    options?: AskOptions,
  ): Promise<void> {
    const text = question.trim()
    const conv = activeConversation.value ?? conversations.value[0]
    const effectiveAttachments = contextAttachments(text, conv, attachments)
    if (!text && !effectiveAttachments?.length) return
    if (loading.value) {
      // 处理中收到的新问题进入输入框上方的队列，等待依次发送
      queue.value = [
        ...queue.value,
        {
          id: newId(),
          text,
          attachments: effectiveAttachments,
          skill: options?.skill,
          references: options?.references,
          quote: options?.quote,
          source: options?.source,
        },
      ]
      return
    }
    await startAsk(text, effectiveAttachments, options)
  }

  /** 直接发送：空闲则立即执行；忙则插队到队首，当前请求结束后最先执行。 */
  function sendQueuedNow(id: string): void {
    const index = queue.value.findIndex((item) => item.id === id)
    if (index < 0) return
    const [item] = queue.value.splice(index, 1)
    const options = { skill: item.skill, references: item.references, quote: item.quote, source: item.source }
    if (!loading.value) {
      void startAsk(item.text, item.attachments, options)
    } else {
      queue.value = [item, ...queue.value]
    }
  }

  /** 编辑排队内容；清空文字且有附件时视为仅发送附件。 */
  function updateQueued(id: string, text: string): void {
    const target = queue.value.find((item) => item.id === id)
    if (!target) return
    const clean = text.trim()
    if (!clean && !target.attachments?.length) {
      removeQueued(id)
      return
    }
    target.text = clean
  }

  function removeQueued(id: string): void {
    queue.value = queue.value.filter((item) => item.id !== id)
  }

  async function resend(id: string): Promise<void> {
    const conv = activeConversation.value
    if (!conv) return
    const index = conv.messages.findIndex((message) => message.id === id)
    if (index < 0) return
    const target = conv.messages[index]
    if (target.role !== 'assistant' || (!target.question && !target.attachments?.length)) return
    const question = target.question ?? ''
    const attachments = target.attachments?.length
      ? target.attachments
      : shouldCarryAttachments(question)
        ? latestAttachments(conv, index)
        : undefined
    // 旧消息可能没把引用挂在回答上，向前找同一轮用户消息补齐
    const previousUser = [...conv.messages.slice(0, index)]
      .reverse()
      .find((message) => message.role === 'user')
    const quote = target.quote ?? previousUser?.quote
    const references = target.references ?? previousUser?.references
    const skill = target.skill ?? previousUser?.skill
    const source = target.source ?? previousUser?.source
    // 优先复用原始发送时的 context_seed；没有则按引用和任务续开重建
    const contextSeed = target.contextSeed ?? composeContextSeed(quote, conv.contextSeed)
    conv.messages.splice(index, 1)
    const assistantId = newId()
    // 原位插入新的 pending 气泡：重试历史消息时回答不会跑到对话末尾
    conv.messages.splice(index, 0, {
      id: assistantId,
      role: 'assistant',
      text: '',
      question,
      status: 'pending',
      ts: Date.now(),
      attachments,
      quote,
      references,
      skill,
      source,
      contextSeed,
    })
    await run(
      assistantId,
      {
        question,
        session_id: conv.id,
        skill,
        references,
        context_seed: contextSeed,
        source,
      },
      attachments,
    )
  }

  async function loadExamples(): Promise<void> {
    try {
      const result = await getExamples()
      if (result.items.length) examples.value = result.items
    } catch {
      examples.value = FALLBACK_EXAMPLES
    }
  }

  /** 从其他页面（看板/评估）发起提问：先切回问数页再发送 */
  async function navigateAsk(question: string): Promise<void> {
    const text = question.trim()
    if (!text) return
    if (router.currentRoute.value.path !== '/chat') await router.push('/chat')
    await ask(text, undefined, { source: 'app' })
  }

  /** 跨页预填：切回问数页并把问题填进输入框，由用户确认后再发送 */
  const pendingPrefill = ref('')
  function navigateCompose(question: string): void {
    const text = question.trim()
    if (!text) return
    pendingPrefill.value = text
    if (router.currentRoute.value.path !== '/chat') void router.push('/chat')
  }
  function takePendingPrefill(): string {
    const text = pendingPrefill.value
    pendingPrefill.value = ''
    return text
  }

  /** 任务页「脚本化」：跳到该任务对话并立即让 AI 生成脚本草稿，启用仍需人工确认。 */
  async function navigateTaskScriptize(task: ScheduledTask): Promise<void> {
    ensureTaskConversation(task)
    await navigateAsk(`把任务 ${task.code || '#-'}「${task.name}」脚本化`)
  }

  function renameConversation(id: string, title: string): boolean {
    const conv = conversations.value.find((item) => item.id === id)
    const clean = title.trim().replace(/\s+/g, ' ')
    if (!conv || !clean) return false
    conv.title = clean // 重命名不改 updatedAt，排序保持不变
    return true
  }

  function togglePinned(id: string): void {
    const conv = conversations.value.find((item) => item.id === id)
    if (!conv) return
    conv.pinned = !conv.pinned
  }

  /** 删除一组问答（用户消息 + 紧随的回答）；删除的是用户消息时连带回答。 */
  function removePair(messageId: string): boolean {
    for (const conv of conversations.value) {
      const index = conv.messages.findIndex((message) => message.id === messageId)
      if (index < 0) continue
      const count =
        conv.messages[index].role === 'user' && conv.messages[index + 1]?.role === 'assistant'
          ? 2
          : 1
      conv.messages.splice(index, count)
      conv.updatedAt = Date.now()
      return true
    }
    return false
  }

  /** 把整个对话导出为 Markdown 文件 */
  function exportConversation(id: string): boolean {
    const conv = conversations.value.find((item) => item.id === id)
    if (!conv) return false
    const lines: string[] = [`# ${conv.title}`, '']
    for (const message of conv.messages) {
      if (message.role === 'user') {
        lines.push('## 提问', '', message.text || '（仅附件）', '')
        const names = (message.attachments ?? []).map((item) => item.name).filter(Boolean)
        if (names.length) lines.push(`> 附件：${names.join('、')}`, '')
      } else if (message.status === 'success') {
        lines.push('### 回答', '', message.response?.report || '（无报告内容）', '')
      } else if (message.status === 'error') {
        lines.push('### 回答（失败）', '', message.error || '请求失败', '')
      }
    }
    const safeName = conv.title.replace(/[\\/:*?"<>|]/g, '_').slice(0, 40) || '对话'
    downloadText(`ad-agent-${safeName}`, lines.join('\n'))
    return true
  }

  /** 记录单条回答的反馈（点赞/点踩），随会话持久化 */
  function setMessageFeedback(
    messageId: string,
    feedback: 'up' | 'down' | null,
    reason?: string,
  ): void {
    for (const conv of conversations.value) {
      const message = conv.messages.find((item) => item.id === messageId)
      if (!message) continue
      if (feedback === null) {
        message.feedback = undefined
        message.feedbackReason = undefined
      } else {
        message.feedback = feedback
        message.feedbackReason = reason
      }
      return
    }
  }

  function clearNotices(): void {
    notices.value = []
  }

  return {
    messages,
    conversations,
    sortedConversations,
    activeConversationId,
    activeTask,
    activeContextCarry,
    activeContextMeta,
    examples,
    sessionId,
    loading,
    hasMessages,
    queue,
    queueCount,
    highlight,
    highlightMessage,
    notices,
    unreadNotices,
    pushNotice,
    markNoticesRead,
    markNoticeRead,
    removeNotice,
    clearNotices,
    trash,
    trashCount,
    newConversation,
    newTaskConversation,
    openConversation,
    openTaskReport,
    openTaskRun,
    completeTaskRun,
    syncTaskTraces,
    deleteConversation,
    deleteConversations,
    restoreConversation,
    purgeConversation,
    emptyTrash,
    purgeExpiredTrash,
    conversationHasPending,
    renameConversation,
    togglePinned,
    exportConversation,
    removePair,
    setMessageFeedback,
    navigateAsk,
    navigateCompose,
    navigateTaskScriptize,
    takePendingPrefill,
    stop,
    ask,
    resend,
    sendQueuedNow,
    updateQueued,
    removeQueued,
    loadExamples,
  }
})
