import { computed, ref, watch } from 'vue'

import { defineStore } from 'pinia'
import { ElMessageBox } from 'element-plus'

import router from '@/router'
import {
  cancelChatStream,
  cancelFeedback,
  clearNoticesRemote,
  clearSessionTrashRemote,
  compactContext,
  createNotice,
  deleteSessionRemote,
  getExamples,
  getNotices,
  getSessions,
  getSessionTurns,
  getSessionTrash,
  markNoticeReadRemote,
  markNoticesReadRemote,
  parseFile,
  postChatStream,
  purgeSessionRemote,
  removeNoticeRemote,
  restoreSessionRemote,
  updateSessionMeta,
} from '@/api'
import type {
  AttachmentMeta,
  ChatReference,
  ChatRequest,
  ChatResponse,
  ContextMeta,
  ExampleItem,
  QuoteRef,
  ScheduledTask,
  SessionTurn,
  StreamNodeEvent,
  ThinkingMode,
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

/** 工具调用过程卡片：外部队列（MCP 等）调用的实时状态 */
export interface ToolCallView {
  id: string
  name: string
  args: string
  status: 'running' | 'success' | 'failed'
  summary: string
}

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  text: string
  question?: string
  status: 'pending' | 'success' | 'error'
  response?: ChatResponse
  error?: string
  /** 流式过程中的思考增量；完成时清空（历史消息从 response.reasoning 读） */
  streamThinking?: string
  /** 思考阶段的开始时刻与结束耗时（毫秒），用于“已深度思考（用时 Ns）” */
  thinkingStartedAt?: number
  thinkingMs?: number
  /** 流式过程中的正文增量；与最终 report 一致时保留，避免收尾整段重排 */
  streamText?: string
  /** 本轮工具调用过程卡片 */
  toolCalls?: ToolCallView[]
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
  /** 本轮回答模式：fast=快速，deep=深度思考；重新生成沿用 */
  thinkingMode?: ThinkingMode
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
  /** 会话来自服务端数据库：消息为空时点开会从 /sessions/{id}/turns 懒加载 */
  serverBacked?: boolean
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
  thinkingMode?: ThinkingMode
}

/** 输入框引用随问题一起提交：技能走显式字段，指标/数据表作为提示词上下文 */
export interface AskOptions {
  skill?: string
  references?: ChatReference[]
  /** 引用上一条回答继续追问，发送时并入本轮上下文 */
  quote?: QuoteRef
  /** app = 软件内跳转产生的问题（看板下钻/评估试问）：通用回答不附投放域引导语 */
  source?: string
  /** 本轮回答模式；不传则走快速模式 */
  thinkingMode?: ThinkingMode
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
/** 历史本地通知是否已迁移到后端（迁移后本地只做缓存） */
const NOTICES_MIGRATED_KEY = 'ad-agent:notices-migrated'
/** 本地删除过的服务端会话，防止同步时又从数据库“复活” */
const DELETED_SESSIONS_KEY = 'ad-agent:deleted-sessions'
// 旧版单会话存储：首次启动时迁移为一个对话，迁移后删除
const LEGACY_HISTORY_KEY = 'ad-agent:chat-history'
const LEGACY_SESSION_KEY = 'ad-agent:session-id'
const MAX_CONVERSATIONS = 50
const MAX_PERSISTED = 20
const MAX_TRASH = 100
// 同步服务端会话时跳过自动化测试创建的会话，避免测试标题混进用户侧栏
const RESTORE_SKIP_PREFIXES = [
  'auto-',
  'e2e-',
  'stream-',
  'think-',
  'security-',
  'freshness-',
  'mock-',
  'smoke-',
]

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

function readNoticesMigrated(): boolean {
  try {
    return window.localStorage.getItem(NOTICES_MIGRATED_KEY) === '1'
  } catch {
    // 本地存储不可用时按已迁移处理，避免每次重复回传
    return true
  }
}

function markNoticesMigrated(): void {
  try {
    window.localStorage.setItem(NOTICES_MIGRATED_KEY, '1')
  } catch {
    /* 忽略 */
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
    // 流式过程字段是纯前端瞬时态：落盘前剥掉，恢复历史时不重放
    .map((item) => {
      item.streamThinking = undefined
      item.streamText = undefined
      item.thinkingStartedAt = undefined
      item.toolCalls = undefined
      return item
    })
}

function titleFromMessages(messages: ChatMessage[]): string {
  const first = messages.find((message) => message.role === 'user' && message.text.trim())
  return first ? clip(first.text) : '新对话'
}

/** 服务端 turns 还原成前端消息：一轮 = 提问 + 回答（AnswerCard 依赖 response.report） */
function turnsToMessages(sessionId: string, turns: SessionTurn[]): ChatMessage[] {
  const messages: ChatMessage[] = []
  for (const turn of turns) {
    const ts = serverTimeToTs(turn.created_at)
    const question = turn.question.trim()
    if (question) {
      messages.push({
        id: `${sessionId}:${turn.seq}:u`,
        role: 'user',
        text: question,
        status: 'success',
        ts,
      })
    }
    const answer = turn.answer.trim()
    if (answer) {
      messages.push({
        id: `${sessionId}:${turn.seq}:a`,
        role: 'assistant',
        text: answer,
        question,
        status: 'success',
        ts,
        // 追踪码落库后，历史回答也能复制定位；老数据为空则按原样不显示
        requestId: turn.request_id || undefined,
        response: {
          request_id: turn.request_id || '',
          question,
          intent: 'in_scope',
          intent_reason: '',
          sql: turn.sql || '',
          sql_valid: !!turn.sql,
          validate_msg: '',
          retry_count: 0,
          columns: [],
          column_meta: [],
          rows: [],
          row_count: 0,
          truncated: false,
          anomalies: [],
          period_changes: [],
          trace: [],
          latency_ms: 0,
          model: '',
          report: answer,
          created_at: turn.created_at,
        },
      })
    }
  }
  return messages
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

/** 任务对话续开/普通对话续开：取最近几轮问答生成轻量摘要，不复制完整长报告。 */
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
  const scope = conv.taskId ? '上一段任务对话' : '上一段对话'
  const summary = [
    previous,
    lines.length ? `【${scope}的最近上下文】\n${lines.join('\n')}` : '',
  ]
    .filter(Boolean)
    .join('\n\n')
    .slice(0, 1800)
  return { summary, count: recent.length }
}

/** 交给当前模型压缩最近对话；失败时回退到本地摘要，不阻断续开。 */
async function compactConversationContext(conv: Conversation): Promise<{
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
      task_name: conv.taskName || (conv.taskId ? '定时任务' : conv.title || '当前对话'),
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
    serverBacked: item.serverBacked === true ? true : undefined,
  }
}

/** 清理重复空白会话：同一任务只保留一条空白续聊入口，普通对话只保留一条。
 *  来自服务端的会话即使还没加载消息，也必须保留（它是一条真实历史）。
 */
function pruneEmptyConversations(list: Conversation[]): Conversation[] {
  let emptyGeneral = false
  const emptyTasks = new Set<string>()
  return list.filter((conv) => {
    if (conv.messages.length) return true
    if (conv.serverBacked) return true
    if (conv.taskId) {
      if (emptyTasks.has(conv.taskId)) return false
      emptyTasks.add(conv.taskId)
      return true
    }
    if (emptyGeneral) return false
    emptyGeneral = true
    return true
  })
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
        const cleaned = pruneEmptyConversations(list).slice(0, MAX_CONVERSATIONS)
        if (cleaned.length) return cleaned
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

/** 服务端时间（"YYYY-MM-DD HH:MM:SS" 或 ISO）转毫秒时间戳。 */
function serverTimeToTs(value: string): number {
  const text = String(value || '').trim()
  if (!text) return Date.now()
  const parsed = Date.parse(text.includes('T') ? text : text.replace(' ', 'T'))
  return Number.isFinite(parsed) ? parsed : Date.now()
}

function dayKey(ts: number): string {
  const date = new Date(ts)
  if (Number.isNaN(date.getTime())) return ''
  return `${date.getFullYear()}-${date.getMonth() + 1}-${date.getDate()}`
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

function persistTrash(list: TrashedConversation[]): void {  try {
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

/** 读取本地删除记录：这些服务端会话不再出现在侧栏，直到用户从回收站恢复 */
function loadDeletedSessionIds(): string[] {
  try {
    const raw = window.localStorage.getItem(DELETED_SESSIONS_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    return Array.isArray(parsed)
      ? parsed.filter((item): item is string => typeof item === 'string').slice(-1000)
      : []
  } catch {
    return []
  }
}

function persistDeletedSessionIds(ids: string[]): void {
  try {
    window.localStorage.setItem(DELETED_SESSIONS_KEY, JSON.stringify(ids.slice(-1000)))
  } catch {
    /* localStorage 不可用时忽略 */
  }
}

export const useChatStore = defineStore('chat', () => {
  const conversations = ref<Conversation[]>(loadConversations())
  if (!conversations.value.length) conversations.value = [createConversation()]
  const trash = ref<TrashedConversation[]>(loadTrash())
  const activeId = ref<string>(loadActiveId(conversations.value))
  // 本地删除过的服务端会话 id：同步时跳过，避免删掉的会话又从数据库回来
  const deletedSessionIds = ref<string[]>(loadDeletedSessionIds())
  watch(deletedSessionIds, (ids) => persistDeletedSessionIds(ids), { deep: true })
  // 服务端会话列表同步中标记，避免重复请求
  const syncingSessions = ref(false)
  const trashSyncing = ref(false)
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

  /** 开启新对话：保留旧对话，新建一条空白会话并切换过去；已有空白会话时直接复用。 */
  function newConversation(): void {
    const current = activeConversation.value
    if (current && !current.messages.length && !current.taskId) {
      // 当前已是空白会话，不重复创建入口
      highlight.value = null
      return
    }
    const empty = conversations.value.find((item) => !item.taskId && !item.messages.length)
    if (empty) {
      activeId.value = empty.id
      highlight.value = null
      return
    }
    const conv = createConversation()
    conversations.value = [conv, ...conversations.value].slice(0, MAX_CONVERSATIONS)
    activeId.value = conv.id
    highlight.value = null
  }

  /** 普通对话续开：把当前对话压缩成独立摘要，带入新会话；旧对话删除不影响新会话。 */
  const preparingConversation = ref(false)

  async function newConversationWithContext(): Promise<boolean> {
    if (preparingConversation.value) return false
    const current = activeConversation.value
    if (!current || !current.messages.length) {
      newConversation()
      return false
    }
    if (current.taskId) {
      await newTaskConversation()
      return true
    }

    preparingConversation.value = true
    try {
      const carry = await compactConversationContext(current)
      const summary = (carry.summary || current.contextSeed || '').trim()
      let target = conversations.value.find(
        (item) => !item.taskId && !item.messages.length && !item.contextSeed,
      )
      if (!target) {
        target = createConversation()
        conversations.value = [target, ...conversations.value].slice(0, MAX_CONVERSATIONS)
      }
      target.contextSeed = summary || undefined
      target.contextCarryCount = carry.count || current.contextCarryCount
      target.contextCarryFrom = current.title
      target.contextCompressed = carry.compressed
      target.contextModel = carry.model
      target.updatedAt = Date.now()
      target.lastOpenedAt = Date.now()
      activeId.value = target.id
      highlight.value = null
      return true
    } finally {
      preparingConversation.value = false
    }
  }

  /** 任务对话续开：保留任务标识，并由当前模型压缩最近上下文。 */
  async function newTaskConversation(): Promise<void> {
    const current = activeConversation.value
    if (!current?.taskId) {
      newConversation()
      return
    }
    // 当前已经是这条任务的空白会话，或已有其他空白任务会话时，直接复用，避免无限新建
    if (!current.messages.length) {
      highlight.value = null
      return
    }
    const empty = conversations.value.find(
      (item) => item.taskId === current.taskId && !item.messages.length,
    )
    if (empty) {
      activeId.value = empty.id
      highlight.value = null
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

    const compressed = await compactConversationContext(current)
    const target = conversations.value.find((item) => item.id === conv.id)
    if (!target || !compressed.summary) return
    target.contextSeed = compressed.summary
    target.contextCarryCount = compressed.count
    target.contextCompressed = compressed.compressed
    target.contextModel = compressed.model
    target.updatedAt = Date.now()
  }

  async function openConversation(id: string, title?: string): Promise<void> {
    // 数据库里的会话可能还没进本地列表（如全库搜索结果），先补一条占位
    const conv = ensureConversation(id, title)
    // 点击即视为最近使用：只更新排序时间，不改消息时间，让该会话升到未置顶区最上面
    conv.lastOpenedAt = Date.now()
    if (id !== activeId.value) {
      activeId.value = id
      highlight.value = null
    }
    // 服务端会话的消息按需加载，避免侧栏启动时拉全量历史
    await hydrateConversation(id, title)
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
    // 记下删除的服务端会话，防止下次同步从数据库拉回来
    deletedSessionIds.value = [
      ...new Set([...deletedSessionIds.value, ...targetIds]),
    ].slice(-1000)
    // 服务端软删除：换浏览器/清缓存后也不会“复活”，30 天内可从回收站恢复
    for (const id of targetIds) void deleteSessionRemote(id).catch(() => undefined)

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
    // 恢复的若是服务端会话，解除删除标记并补回消息
    if (conversation.id === id) {
      deletedSessionIds.value = deletedSessionIds.value.filter((entry) => entry !== id)
    }
    void restoreSessionRemote(id).catch(() => undefined)
    conversations.value = [conversation, ...conversations.value].slice(0, MAX_CONVERSATIONS)
    activeId.value = conversation.id
    if (!conversation.messages.length) void hydrateConversation(conversation.id)
    return true
  }

  /** 彻底删除回收站中的单个对话。 */
  function purgeConversation(id: string): boolean {
    const before = trash.value.length
    trash.value = trash.value.filter((item) => item.id !== id)
    // 服务端同步物理删除，避免只删浏览器副本
    void purgeSessionRemote(id).catch(() => undefined)
    return trash.value.length < before
  }

  /** 清空回收站，返回清理数量。 */
  function emptyTrash(): number {
    const count = trash.value.length
    trash.value = []
    void clearSessionTrashRemote().catch(() => undefined)
    return count
  }

  /** 清理超过保留期的记录，返回清理数量。 */
  function purgeExpiredTrash(): number {
    const deadline = Date.now() - TRASH_RETENTION_MS
    const before = trash.value.length
    trash.value = trash.value.filter((item) => item.deletedAt > deadline)
    return before - trash.value.length
  }

  /**
   * 从服务端回收站补回浏览器里缺失的条目。
   *
   * 回收站原本只存 localStorage，清缓存后虽然服务端还留着软删除记录，用户却看不到、
   * 也无法恢复；这里按 id 合并服务端条目（消息为空，恢复后按需从 /turns 加载）。
   */
  async function syncTrashFromServer(): Promise<number> {
    if (trashSyncing.value) return 0
    trashSyncing.value = true
    try {
      const { items } = await getSessionTrash(100)
      const now = Date.now()
      let added = 0
      for (const item of items) {
        if (!item.session_id) continue
        if (trash.value.some((entry) => entry.id === item.session_id)) continue
        const deletedAt = serverTimeToTs(item.deleted_at)
        if (now - deletedAt >= TRASH_RETENTION_MS) continue
        const updatedAt = serverTimeToTs(item.updated_at)
        trash.value = [
          {
            id: item.session_id,
            title: item.title.trim() || '对话',
            messages: [],
            createdAt: updatedAt,
            updatedAt,
            deletedAt,
            serverBacked: true,
          },
          ...trash.value,
        ].slice(0, MAX_TRASH)
        added += 1
      }
      return added
    } catch {
      return 0
    } finally {
      trashSyncing.value = false
    }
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

  /**
   * 通知中心同步：服务端为准。
   *
   * 历史版本通知只存在 localStorage：首次同步把本地条目补传后端，成功后打上
   * 迁移标记，之后本地只作为离线缓存，不再回传（避免已删除的通知被“复活”）。
   */
  async function syncNoticesFromServer(): Promise<void> {
    let server: NoticeItem[] = []
    try {
      server = (await getNotices(50)).map((item) => ({ ...item })) as NoticeItem[]
    } catch {
      // 后端不可达时继续用本地缓存，不阻塞页面
      return
    }
    if (!readNoticesMigrated()) {
      const serverIds = new Set(server.map((item) => item.id))
      const pending = loadNotices()
        .filter((item) => !serverIds.has(item.id))
        .slice(0, 20)
      let allOk = true
      for (const item of pending) {
        try {
          await createNotice({
            id: item.id,
            type: item.type,
            title: item.title,
            detail: item.detail,
            ts: item.ts,
          })
          server.push(item)
        } catch {
          allOk = false
        }
      }
      if (allOk) markNoticesMigrated()
    }
    notices.value = server.sort((left, right) => right.ts - left.ts).slice(0, 20)
  }

  function pushNotice(type: NoticeItem['type'], title: string, detail: string): void {
    const item: NoticeItem = { id: newId(), ts: Date.now(), type, title, detail, read: false }
    notices.value = [item, ...notices.value].slice(0, 20)
    void createNotice({ id: item.id, type, title, detail, ts: item.ts }).catch(() => {
      /* 后端不可用时先留本地缓存，下次同步会补传 */
    })
  }

  function markNoticesRead(): void {
    for (const item of notices.value) item.read = true
    void markNoticesReadRemote().catch(() => {
      /* 失败时保留本地状态，下次进入页面重新同步 */
    })
  }

  function markNoticeRead(id: string): void {
    const target = notices.value.find((item) => item.id === id)
    if (target) target.read = true
    void markNoticeReadRemote(id).catch(() => {
      /* 忽略 */
    })
  }

  function removeNotice(id: string): void {
    notices.value = notices.value.filter((item) => item.id !== id)
    void removeNoticeRemote(id).catch(() => {
      /* 忽略 */
    })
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
      throw new Error(`附件「${missing.name}」未上传成功，请重新选择文件后再发送`)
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
  ): Promise<boolean> {
    const target = ownerOf(id)?.messages.find((message) => message.id === id)
    const conversation = ownerOf(id)
    // 消息已被移除（清空对话/删除）：立刻让位给队列下一项，不能卡住队列
    if (!target) {
      pumpQueue()
      return false
    }

    const controller = new AbortController()
    controllers.set(id, controller)
    // 本次回答的后台流 ID：断线重连、停止生成共用
    const streamId = newId()
    streamIds.set(id, streamId)
    // 先把本轮追踪码挂到消息上：即使流式中断、没有完整 response，也能定位问题
    target.requestId = streamId
    // 附件只上传一次；401 重试时复用 file_id
    let attachmentIds: string[] | null = null

    // 流式增量按帧合并：后端逐 token 推送，逐个 token 写响应式状态会让整页每 token 重排
    // 一次；这里攒 ~40ms 再一次性写，视觉上仍是逐字出现，渲染次数降到 1/3 以内
    const STREAM_FLUSH_MS = 40
    let pendingThinking = ''
    let pendingContent = ''
    let flushTimer: number | null = null

    const flushStream = (): void => {
      if (flushTimer !== null) {
        window.clearTimeout(flushTimer)
        flushTimer = null
      }
      if (pendingThinking) {
        if (!target.streamThinking) target.thinkingStartedAt = Date.now()
        target.streamThinking = (target.streamThinking ?? '') + pendingThinking
        pendingThinking = ''
      }
      if (pendingContent) {
        if (target.thinkingStartedAt && !target.thinkingMs) {
          target.thinkingMs = Date.now() - target.thinkingStartedAt
        }
        target.streamText = (target.streamText ?? '') + pendingContent
        pendingContent = ''
      }
    }

    const scheduleFlush = (): void => {
      if (flushTimer !== null) return
      flushTimer = window.setTimeout(flushStream, STREAM_FLUSH_MS)
    }

    const dropPendingStream = (): void => {
      pendingThinking = ''
      pendingContent = ''
      if (flushTimer !== null) {
        window.clearTimeout(flushTimer)
        flushTimer = null
      }
    }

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
          // 思考：先入缓冲，按帧合并写入
          onThinking: (text) => {
            pendingThinking += text
            scheduleFlush()
          },
          // 正文：同样入缓冲；首段正文到达时在 flush 里结束思考计时
          onContent: (text) => {
            pendingContent += text
            scheduleFlush()
          },
          // 工具调用：同名同参调用就地更新状态，不重复追加卡片
          onTool: (event) => {
            const calls = target.toolCalls ? [...target.toolCalls] : []
            const index = calls.findIndex((item) => item.id === event.id)
            const next: ToolCallView = {
              id: event.id,
              name: event.name,
              args: event.args || (index >= 0 ? calls[index].args : ''),
              status: event.status,
              summary: event.summary || (index >= 0 ? calls[index].summary : ''),
            }
            if (index >= 0) calls[index] = next
            else calls.push(next)
            target.toolCalls = calls
          },
          // 后端重试/降级：丢掉已渲染的半截正文与思考，从头再来
          onReset: () => {
            dropPendingStream()
            target.streamText = ''
            target.streamThinking = undefined
            target.thinkingStartedAt = undefined
            target.thinkingMs = undefined
          },
          signal: controller.signal,
        },
      )
    }

    const finishSuccess = (): void => {
      flushStream()
      target.reconnecting = false
      target.reconnectAttempt = undefined
      target.status = 'success'
      target.requestId = target.response?.request_id || target.requestId || streamId
      target.contextMeta = target.response?.context_meta
      // 流式正文与最终 report 一致时保留，收尾不重排；不一致（降级/补齐）才交给 response 重渲染
      const finalReport = (target.response?.report ?? '').trim()
      if ((target.streamText ?? '').trim() !== finalReport) target.streamText = undefined
      if (target.thinkingStartedAt && !target.thinkingMs) {
        target.thinkingMs = Date.now() - target.thinkingStartedAt
      }
      // 思考正文留到会话结束：折叠后仍可点开回看，落盘前会剥掉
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
      flushStream()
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
      dropPendingStream()
      controllers.delete(id)
      streamIds.delete(id)
      if (conversation) conversation.updatedAt = Date.now()
      pumpQueue()
    }
    return true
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

  /** 追加一轮问答并启动请求；返回是否真的发出（无可用会话时为 false）。 */
  async function startAsk(
    text: string,
    attachments?: AttachmentMeta[],
    options?: AskOptions,
  ): Promise<boolean> {
    const ts = Date.now()
    const conv = activeConversation.value ?? conversations.value[0]
    if (!conv) return false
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
      thinkingMode: options?.thinkingMode,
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
    // 不 await 整轮请求：startAsk 一旦把 pending 消息挂上就返回，
    // 排队推进只需要知道“是否成功启动”，不能等整轮回答结束。
    void run(
      assistantId,
      {
        question,
        session_id: conv.id,
        skill: options?.skill,
        references: options?.references,
        context_seed: contextSeed,
        source: options?.source,
        thinking_mode: options?.thinkingMode ?? 'fast',
      },
      attachments,
    )
    return true
  }

  /** 正在推进队列：防止两次 pump 同时出队两项。 */
  let pumping = false

  /**
   * 空闲时按顺序出队下一个排队问题。
   *
   * 关键点：先出队再发送。卡片在消息发出的同时从队列消失，不会出现
   * “消息已经发送、排队卡片还留在输入框上方”的情况；任何失败路径都会
   * 重新把这一项放回队首，且不会吞掉后续队列。
   */
  function pumpQueue(): void {
    if (pumping || loading.value) return
    const next = queue.value[0]
    if (!next) return
    pumping = true
    queue.value = queue.value.slice(1)
    void (async () => {
      let keep = false
      try {
        const started = await startAsk(next.text, next.attachments, {
          skill: next.skill,
          references: next.references,
          quote: next.quote,
          source: next.source,
          thinkingMode: next.thinkingMode,
        })
        if (!started) {
          // 没有可用会话：放回队首，等下一次触发，避免消息被静默丢弃
          queue.value = [next, ...queue.value]
          keep = false
        } else {
          keep = true
        }
      } catch (error) {
        pushNotice('error', '排队消息发送失败', error instanceof Error ? error.message.slice(0, 80) : '')
      } finally {
        pumping = false
        if (keep) pumpQueue()
      }
    })()
  }

  // 兜底推进：任何原因导致某轮请求结束而 finally 没跑到时，空闲后队列也能继续
  watch(loading, (busy) => {
    if (!busy) pumpQueue()
  })

  async function ask(
    question: string,
    attachments?: AttachmentMeta[],
    options?: AskOptions,
  ): Promise<void> {
    const text = question.trim()
    const conv = activeConversation.value ?? conversations.value[0]
    const effectiveAttachments = contextAttachments(text, conv, attachments)
    if (!text && !effectiveAttachments?.length) return
    // 忙、或队列里已有滞留项时都按顺序排队，避免新问题越过排队消息抢跑
    if (loading.value || queue.value.length) {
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
          thinkingMode: options?.thinkingMode,
        },
      ]
      // 空闲但队列有滞留：立刻尝试推进，不让消息一直挂在卡片里
      if (!loading.value) pumpQueue()
      return
    }
    await startAsk(text, effectiveAttachments, options)
  }

  /** 直接发送：空闲则立即执行；忙则插队到队首，当前请求结束后最先执行。 */
  function sendQueuedNow(id: string): void {
    const index = queue.value.findIndex((item) => item.id === id)
    if (index < 0) return
    const [item] = queue.value.splice(index, 1)
    const options = {
      skill: item.skill,
      references: item.references,
      quote: item.quote,
      source: item.source,
      thinkingMode: item.thinkingMode,
    }
    if (!loading.value) {
      void startAsk(item.text, item.attachments, options).then((started) => {
        // 没有可用会话时放回队首，避免点“直接发送”后消息凭空消失
        if (!started) queue.value = [item, ...queue.value]
      })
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
    // 重新生成沿用本轮回答模式，避免深度思考的结论被快速模式覆盖
    const thinkingMode = target.thinkingMode ?? previousUser?.thinkingMode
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
      thinkingMode,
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
        thinking_mode: thinkingMode ?? 'fast',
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
    // 标题落库；失败时下次同步会回到服务端标题，不会“看起来成功但换设备就丢”
    void updateSessionMeta(id, { title: clean }).catch(() => undefined)
    return true
  }

  function togglePinned(id: string): void {
    const conv = conversations.value.find((item) => item.id === id)
    if (!conv) return
    conv.pinned = !conv.pinned
    void updateSessionMeta(id, { pinned: Boolean(conv.pinned) }).catch(() => undefined)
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
        // 取消评价时同步撤回服务端评分，否则旧的点踩/点赞会一直留在反馈表里
        const requestId = message.response?.request_id || message.requestId || ''
        if (requestId) void cancelFeedback(requestId)
      } else {
        message.feedback = feedback
        message.feedbackReason = reason
      }
      return
    }
  }

  // 本次页面会话中已尝试同步的删除记录，避免重复请求
  const flushedDeletedIds = new Set<string>()

  /** 把浏览器里旧的删除记录补做服务端软删除，避免清缓存后这些会话重新出现。 */
  function flushDeletedSessionsToServer(): void {
    for (const id of deletedSessionIds.value) {
      if (flushedDeletedIds.has(id)) continue
      flushedDeletedIds.add(id)
      void deleteSessionRemote(id).catch(() => flushedDeletedIds.delete(id))
    }
  }

  /**
   * 服务端会话同步：侧栏以数据库为准。
   *
   * 后端 /sessions 列出 chat_session，本地只保留两类不在数据库里的会话：
   * 刚创建还没提问的新对话、定时任务专属对话。服务端会话先以空消息占位进侧栏，
   * 点开时再按需拉取 /sessions/{id}/turns，避免启动时把全部历史消息一次性灌进浏览器。
   * 本地删掉的会话用 deletedSessionIds 记录，防止下次同步又“复活”。
   */
  async function syncSessionsFromServer(): Promise<number> {
    if (syncingSessions.value) return 0
    syncingSessions.value = true
    try {
      const { items } = await getSessions(200)
      const deleted = new Set(deletedSessionIds.value)
      const seen = new Set(
        conversations.value.map((item) => `${item.title}|${dayKey(item.updatedAt)}`),
      )
      let added = 0
      for (const item of items) {
        if (!item.session_id || item.turn_count <= 0) continue
        if (deleted.has(item.session_id)) continue
        if (RESTORE_SKIP_PREFIXES.some((prefix) => item.session_id.startsWith(prefix))) continue
        const title = item.title.trim()
        if (!title) continue
        const ts = serverTimeToTs(item.updated_at)
        const existing = conversations.value.find((conv) => conv.id === item.session_id)
        if (existing) {
          existing.serverBacked = true
          // 标题、置顶以数据库为准（重命名/置顶已通过 PATCH 落库）
          if (!existing.taskId) {
            existing.title = title
            existing.pinned = Boolean(item.pinned)
          }
          // 数据库时间更权威：本地落后时补齐，让排序反映真实的最近更新时间
          if (ts > existing.updatedAt) existing.updatedAt = ts
          continue
        }
        const key = `${title}|${dayKey(ts)}`
        if (seen.has(key)) continue
        seen.add(key)
        conversations.value.push({
          id: item.session_id,
          title,
          messages: [],
          createdAt: ts,
          updatedAt: ts,
          pinned: Boolean(item.pinned),
          serverBacked: true,
        })
        added += 1
      }
      if (!added) return 0

      conversations.value = pruneEmptyConversations(conversations.value)
      if (conversations.value.length > MAX_CONVERSATIONS) {
        const active = activeConversation.value
        const kept = [...conversations.value]
          .sort((a, b) => b.updatedAt - a.updatedAt)
          .slice(0, MAX_CONVERSATIONS)
        if (active && !kept.some((item) => item.id === active.id)) kept.push(active)
        conversations.value = kept
      }
      if (!conversations.value.some((item) => item.id === activeId.value)) {
        activeId.value = conversations.value[0]?.id ?? ''
      }
      persistConversations()
      return added
    } catch {
      // 后端不可用时保持本地视图，不清空已有对话
      return 0
    } finally {
      syncingSessions.value = false
    }
  }

  /** 点开服务端会话时按需拉取 turns；本地已有消息则保留（本地比数据库更完整）。 */
  async function hydrateConversation(id: string, title?: string): Promise<boolean> {
    const conv = conversations.value.find((item) => item.id === id)
    if (!conv || !conv.serverBacked) return false
    if (conv.messages.some((message) => message.status === 'pending')) return false
    if (conv.messages.length) return true
    try {
      const { turns } = await getSessionTurns(id, 100)
      if (!turns.length) return false
      // 请求期间用户可能已开始提问：出现 pending 消息就不覆盖
      if (conv.messages.some((message) => message.status === 'pending')) return false
      const messages = turnsToMessages(id, turns)
      conv.messages = messages
      if (!conv.title || conv.title === '新对话' || conv.title === '对话') {
        conv.title = title?.trim() || titleFromMessages(messages)
      }
      const firstTs = messages[0]?.ts
      if (firstTs) conv.createdAt = Math.min(conv.createdAt, firstTs)
      conv.serverBacked = true
      persistConversations()
      return true
    } catch {
      // 网络失败时保留占位会话，下次点开可重试
      return false
    }
  }

  /** 保证 id 对应的会话存在：服务端搜索结果、历史点击都能直接打开数据库里的会话。 */
  function ensureConversation(id: string, title?: string, updatedAt?: number): Conversation {
    let conv = conversations.value.find((item) => item.id === id)
    if (conv) return conv
    const ts = updatedAt ?? Date.now()
    conv = {
      id,
      title: title?.trim() || '对话',
      messages: [],
      createdAt: ts,
      updatedAt: ts,
      serverBacked: true,
    }
    conversations.value = [conv, ...conversations.value].slice(0, MAX_CONVERSATIONS)
    return conv
  }
  function clearNotices(): void {
    notices.value = []
    void clearNoticesRemote().catch(() => {
      /* 失败时下次同步会从服务端拉回，避免“假清空” */
    })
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
    syncNoticesFromServer,
    pushNotice,
    markNoticesRead,
    markNoticeRead,
    removeNotice,
    clearNotices,
    trash,
    trashCount,
    trashSyncing,
    syncTrashFromServer,
    newConversation,
    newConversationWithContext,
    preparingConversation,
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
    syncSessionsFromServer,
    syncingSessions,
    flushDeletedSessionsToServer,
    hydrateConversation,
  }
})
