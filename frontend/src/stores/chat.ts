import { computed, ref, watch } from 'vue'

import { defineStore } from 'pinia'
import { ElMessageBox } from 'element-plus'

import router from '@/router'
import {
  actNoticeRemote,
  cancelChatStream,
  cancelFeedback,
  clearChatLiveState,
  clearNoticesRemote,
  clearSessionTrashRemote,
  compactContext,
  createNotice,
  deleteSessionRemote,
  deleteSessionTurns,
  getExamples,
  getChatLiveState,
  getChatStreamStatus,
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
  saveChatLiveState,
  updateSessionMeta,
} from '@/api'
import type {
  AnalysisContext,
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
  VisionRecheckUpdate,
} from '@/api/types'
import { ApiError, setApiToken } from '@/api/http'
import { FALLBACK_EXAMPLES } from '@/constants/examples'
import { downloadText } from '@/utils/csv'
import { useAuthStore } from '@/stores/auth'

/** 对话导出格式：Markdown / 纯文本 / JSON */
export type ConversationExportFormat = 'md' | 'txt' | 'json'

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
  /** 看板下钻携带的分析上下文（统计范围/渠道/计划）；服务端轮次恢复时带回 */
  analysisContext?: AnalysisContext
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
  /** 数据库轮次序号（从服务端恢复时带出，用于删除/重算对应 DB 轮次） */
  turnSeq?: number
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
  /** 会话当前的分析上下文：看板下钻或用户改时间后更新，后续追问继续沿用 */
  analysisContext?: AnalysisContext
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
  /** 看板下钻携带的分析上下文：出队发送时沿用 */
  analysisContext?: AnalysisContext
  /** 入队时所在的会话：出队发送必须回到该会话，不能跟着当前选中的会话跑 */
  conversationId?: string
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
  /** 看板下钻等场景携带的分析上下文：不传则沿用会话当前上下文 */
  analysisContext?: AnalysisContext
  /** 指定目标会话（队列项出队时回到入队会话）；不传则用当前会话 */
  conversationId?: string
}

export interface NoticeAction {
  key: string
  label: string
}

export interface NoticeItem {
  id: string
  ts: number
  type: 'anomaly' | 'error' | 'skill' | 'digest'
  title: string
  detail: string
  read: boolean
  /** 对应对象类型 / ID / 点击跳转路由（M06）：点击通知直达任务报告 / 简报正文 */
  entityType?: string
  entityId?: string
  route?: string
  /** 可用动作（立即处理 / 稍后提醒 / 忽略），缺省按类型给默认动作 */
  actions?: NoticeAction[]
  /** 稍后提醒到期时间（毫秒时间戳），到期前不计未读 */
  snoozeUntil?: number
  /** 已忽略 */
  dismissed?: boolean
}

function newId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return crypto.randomUUID()
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`
}

const ACTIVE_CONVERSATION_KEY = 'ad-agent:active-conversation'
/** 旧版本地缓存键：会话/回收站/通知/删除记录均已改为数据库为准，启动时清理 */
const LEGACY_LOCAL_KEYS = [
  'ad-agent:conversations',
  'ad-agent:trash-conversations',
  'ad-agent:notices-migrated',
  'ad-agent:chat-history',
  'ad-agent:session-id',
]
const LEGACY_NOTICES_KEY = 'ad-agent:notices'
const LEGACY_DELETED_KEY = 'ad-agent:deleted-sessions'
const MAX_CONVERSATIONS = 50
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

function readSessionStorage(key: string): string {
  try {
    return window.sessionStorage.getItem(key) ?? ''
  } catch {
    return ''
  }
}

function writeSessionStorage(key: string, value: string): void {
  try {
    if (value) window.sessionStorage.setItem(key, value)
    else window.sessionStorage.removeItem(key)
  } catch {
    /* sessionStorage 不可用时忽略 */
  }
}

/** 进行中回答与排队追问的恢复快照：以后端数据库（chat_live_state）为准，刷新/换标签可恢复 */
const LIVE_STATE_TTL_MS = 30 * 60 * 1000

interface PersistedActiveTurn {
  conversationId: string
  conversationTitle: string
  userMessage: ChatMessage
  assistantMessage: ChatMessage
  payload: ChatRequest
  requestId: string
  attachmentIds?: string[]
  savedAt: number
}

interface PersistedLiveState {
  activeConversationId?: string
  active?: PersistedActiveTurn
  queue: QueuedItem[]
  savedAt: number
}

/** 快照里的附件：去掉无法序列化的本地 File 与临时预览地址，仅保留已上传的 file_id 引用 */
function persistableAttachments(attachments?: AttachmentMeta[]): AttachmentMeta[] | undefined {
  if (!attachments?.length) return undefined
  const list = attachments
    .filter((item) => Boolean(item.file_id || /^f_/.test(item.id)))
    .map(({ file: _file, preview_url: _previewUrl, ...rest }) => ({ ...rest }))
  return list.length ? list : undefined
}

/** 仅保留恢复气泡所需字段：流式中间态刷新后会通过后端事件重放补齐 */
function persistableMessage(message: ChatMessage): ChatMessage {
  return {
    id: message.id,
    role: message.role,
    text: message.text,
    question: message.question,
    status: message.status,
    ts: message.ts,
    attachments: persistableAttachments(message.attachments),
    quote: message.quote,
    references: message.references,
    skill: message.skill,
    source: message.source,
    contextSeed: message.contextSeed,
    thinkingMode: message.thinkingMode,
    analysisContext: message.analysisContext,
    requestId: message.requestId,
  }
}

function persistableQueuedItem(item: QueuedItem): QueuedItem {
  return { ...item, attachments: persistableAttachments(item.attachments) }
}

function purgeLegacyLocalChatData(): void {
  try {
    for (const key of LEGACY_LOCAL_KEYS) window.localStorage.removeItem(key)
  } catch {
    /* localStorage 不可用时忽略 */
  }
}

/** 旧版只存在 localStorage 的通知：首次同步时补传数据库，全部成功后再删本地键 */
function readLegacyNotices(): NoticeItem[] {
  try {
    const raw = window.localStorage.getItem(LEGACY_NOTICES_KEY)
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

function clearLegacyNotices(): void {
  try {
    window.localStorage.removeItem(LEGACY_NOTICES_KEY)
  } catch {
    /* 忽略 */
  }
}

/** 旧版记录过的待删除会话 id：启动时补做服务端软删除，随后清掉本地键 */
function takeLegacyDeletedIds(): string[] {
  try {
    const raw = window.localStorage.getItem(LEGACY_DELETED_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    return Array.isArray(parsed)
      ? parsed.filter((item): item is string => typeof item === 'string').slice(-1000)
      : []
  } catch {
    return []
  }
}

function clearLegacyDeletedIds(): void {
  try {
    window.localStorage.removeItem(LEGACY_DELETED_KEY)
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

function titleFromMessages(messages: ChatMessage[]): string {
  const first = messages.find((message) => message.role === 'user' && message.text.trim())
  return first ? clip(first.text) : '新对话'
}

const REFERENCE_TYPES = new Set<ChatReference['type']>(['skill', 'metric', 'table', 'knowledge', 'task'])

/** 还原随回答落库的显式引用；旧数据没有该字段时返回 undefined。 */
function savedReferences(raw: unknown): ChatReference[] | undefined {
  if (!Array.isArray(raw)) return undefined
  const refs = raw
    .map((item) => {
      if (!item || typeof item !== 'object') return null
      const record = item as Record<string, unknown>
      const type = String(record.type || '') as ChatReference['type']
      const label = String(record.label || '').trim()
      const value = String(record.value || '').trim()
      if (!REFERENCE_TYPES.has(type) || !label || !value) return null
      return { type, label, value } satisfies ChatReference
    })
    .filter((item): item is ChatReference => item !== null)
  return refs.length ? refs : undefined
}

/** 还原随回答落库的分析上下文；字段缺失/类型不对时返回 null 不影响主流程。 */
function savedAnalysisContext(raw: unknown): AnalysisContext | null {
  if (!raw || typeof raw !== 'object') return null
  const record = raw as Record<string, unknown>
  const context: AnalysisContext = {}
  const textFields: Array<keyof AnalysisContext> = [
    'date_start',
    'date_end',
    'data_source',
    'channel',
    'plan',
  ]
  for (const field of textFields) {
    const value = String(record[field] ?? '').trim()
    if (value) context[field] = value
  }
  return Object.keys(context).length ? context : null
}

/** 服务端 turns 还原成前端消息：一轮 = 提问 + 回答（AnswerCard 依赖 response.report） */
export function turnsToMessages(sessionId: string, turns: SessionTurn[]): ChatMessage[] {
  const messages: ChatMessage[] = []
  // 跨轮次收集附件最新的视觉重识别状态，刷新后早期用户气泡仍能显示「已重新识别 · 第 N 轮」
  const visionById = new Map<string, VisionRecheckUpdate>()
  const visionByName = new Map<string, VisionRecheckUpdate>()
  for (const turn of turns) {
    const updates = turn.response?.vision_recheck?.updates
    if (!Array.isArray(updates)) continue
    for (const item of updates) {
      if (!item || typeof item !== 'object') continue
      if (item.file_id) visionById.set(item.file_id, item)
      if (item.filename) visionByName.set(item.filename, item)
    }
  }
  for (const turn of turns) {
    const ts = serverTimeToTs(turn.created_at)
    const question = turn.question.trim()
    const responseData = turn.response
    // 回答模式与附件名都随 response 入库：刷新后用户气泡仍显示附件文件名和模式徽标
    const savedMode =
      responseData?.thinking_mode === 'deep' || responseData?.thinking_mode === 'auto'
        ? responseData.thinking_mode
        : undefined
    const savedAttachments: AttachmentMeta[] = (
      Array.isArray(responseData?.attachments) ? responseData.attachments : []
    )
      .map((name) => String(name || '').trim())
      .filter(Boolean)
      .map((name, index) => {
        const update = visionByName.get(name)
        return {
          id: `saved:${turn.seq}:${index}`,
          name,
          size: 0,
          mime: '',
          kind: /\.(mp4|mov|webm|m4v|mkv)$/i.test(name)
            ? 'video'
            : /\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(name)
              ? 'image'
              : 'document',
          file_id: update?.file_id || undefined,
          vision_rounds: update?.vision_rounds,
          vision_updated_at: update?.vision_updated_at,
        }
      })
    const savedRefs = savedReferences(responseData?.references)
    // 看板下钻携带的分析上下文随 response 落库：刷新后回答卡片仍能识别统计范围
    const savedAnalysis = savedAnalysisContext(responseData?.analysis_context)
    if (question) {
      messages.push({
        id: `${sessionId}:${turn.seq}:u`,
        role: 'user',
        text: question,
        status: 'success',
        ts,
        turnSeq: turn.seq,
        attachments: savedAttachments.length ? savedAttachments : undefined,
        references: savedRefs,
        thinkingMode: savedMode,
        analysisContext: savedAnalysis ?? undefined,
      })
    }
    const answer = (turn.response?.report || turn.answer || '').trim()
    if (answer || turn.response) {
      const fallbackResponse: NonNullable<ChatMessage['response']> = {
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
      }
      // 数据库存了完整回答响应时直接还原（结果表格、异常、追问、思考过程等），
      // 老会话只有文本时仍走最小卡片兜底
      const response = turn.response
        ? { ...fallbackResponse, ...turn.response, question: turn.response.question || question }
        : fallbackResponse
      messages.push({
        id: `${sessionId}:${turn.seq}:a`,
        role: 'assistant',
        text: response.report || answer,
        question,
        status: 'success',
        ts,
        // 追踪码落库后，历史回答也能复制定位；老数据为空则按原样不显示
        requestId: response.request_id || turn.request_id || undefined,
        turnSeq: turn.seq,
        thinkingMode: savedMode,
        analysisContext: savedAnalysis ?? undefined,
        feedback: turn.feedback,
        feedbackReason: turn.feedback_reason || undefined,
        response,
      })
    }
  }
  return messages
}

/** 把本轮后端返回的视觉重识别轮次回写到对应用户气泡的附件（本会话内即时生效）。 */
function applyVisionRecheckUpdates(
  conversation: Conversation | undefined,
  assistantMessageId: string,
  response?: ChatResponse,
): void {
  const updates = response?.vision_recheck?.updates
  if (!conversation || !Array.isArray(updates) || !updates.length) return
  const byId = new Map(updates.filter((item) => item?.file_id).map((item) => [item.file_id, item]))
  const byName = new Map(
    updates.filter((item) => item?.filename).map((item) => [item.filename, item]),
  )
  const targetIndex = conversation.messages.findIndex((item) => item.id === assistantMessageId)
  const before = targetIndex >= 0 ? conversation.messages.slice(0, targetIndex).reverse() : []
  for (const message of before) {
    if (message.role !== 'user' || !message.attachments?.length) continue
    let changed = false
    for (const attachment of message.attachments) {
      const update =
        (attachment.file_id && byId.get(attachment.file_id)) || byName.get(attachment.name)
      if (!update) continue
      if (!attachment.file_id && update.file_id) attachment.file_id = update.file_id
      attachment.vision_rounds = update.vision_rounds
      attachment.vision_updated_at = update.vision_updated_at
      changed = true
    }
    if (changed) break
  }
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

export const useChatStore = defineStore('chat', () => {
  // 重数据（会话/消息/回收站/通知）全部以数据库为准：本地只保留当前页面内存态，
  // 启动时服务端同步会话列表，点开历史会话再按需拉取 turns。
  purgeLegacyLocalChatData()
  const rememberedActiveId = readSessionStorage(ACTIVE_CONVERSATION_KEY)
  const conversations = ref<Conversation[]>([createConversation()])
  const trash = ref<TrashedConversation[]>([])
  const activeId = ref<string>(conversations.value[0].id)
  // 旧版本地删除记录一次性补做服务端软删除；之后只保留本页内存去重，不再写回 localStorage
  const deletedSessionIds = ref<string[]>(takeLegacyDeletedIds())
  // 服务端会话列表同步中标记，避免重复请求
  const syncingSessions = ref(false)
  const trashSyncing = ref(false)
  // 正在从数据库加载某会话历史消息的标记（切换会话时避免先闪一下欢迎卡）
  const hydratingIds = ref<Record<string, boolean>>({})
  const hydratePromises = new Map<string, Promise<boolean>>()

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
  const activeHydrating = computed(() => Boolean(hydratingIds.value[activeConversation.value?.id ?? '']))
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

  // 当前会话 ID 仅当前标签页记住：刷新后可回到原会话，关闭标签页即清
  watch(activeId, (value) => writeSessionStorage(ACTIVE_CONVERSATION_KEY, value))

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
    // 恢复服务端会话沿用原 id；若列表里已有同 id（软删竞态留下的旧占位），先移除占位，
    // 否则改随机 id 后既无法拉取服务端消息，也会把原会话一直留在删除标记里。
    if (conversation.serverBacked) {
      const staleActive = activeId.value === conversation.id
      conversations.value = conversations.value.filter((entry) => entry.id !== conversation.id)
      if (staleActive) activeId.value = ''
      void restoreSessionRemote(id).catch(() => undefined)
    } else if (conversations.value.some((entry) => entry.id === conversation.id)) {
      conversation.id = newId()
    }
    deletedSessionIds.value = deletedSessionIds.value.filter((entry) => entry !== id)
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

  /** 进行中回答的快照：刷新后用于恢复气泡并续传后端流（后端数据库为准） */
  const activeTurn = ref<PersistedActiveTurn | null>(null)
  let liveStateRevision = 0
  let liveStateWriteChain: Promise<void> = Promise.resolve()

  /** 把当前实时状态同步到后端（串行写入，updated 前的旧写入自动跳过） */
  function persistLiveState(): void {
    const state: PersistedLiveState = {
      activeConversationId: activeId.value,
      active: activeTurn.value ?? undefined,
      queue: queue.value.map(persistableQueuedItem),
      savedAt: Date.now(),
    }
    const revision = ++liveStateRevision
    liveStateWriteChain = liveStateWriteChain
      .catch(() => undefined)
      .then(async () => {
        if (revision !== liveStateRevision) return
        try {
          if (state.active || state.queue.length) {
            await saveChatLiveState(state as unknown as Record<string, unknown>)
          } else {
            await clearChatLiveState()
          }
        } catch {
          /* 后端暂不可达时忽略，后续状态变化会再次同步 */
        }
      })
  }

  // 排队问题任何改动（新增/编辑/删除/调序/出队）都同步写入后端
  watch(
    queue,
    () => {
      persistLiveState()
    },
    { deep: true },
  )

  /** 右侧面板定位消息用：id + 时间戳保证重复点击同一结果也能再次触发滚动 */
  const highlight = ref<{ id: string; ts: number } | null>(null)

  function highlightMessage(id: string): void {
    highlight.value = { id, ts: Date.now() }
  }

  // 通知以数据库为准：页面只保留内存列表，不再写 localStorage
  const notices = ref<NoticeItem[]>([])
  const unreadNotices = computed(
    () =>
      notices.value.filter(
        (item) =>
          !item.read && !item.dismissed && !(item.snoozeUntil && item.snoozeUntil > Date.now()),
      ).length,
  )
  /** 网络失败暂未入库的通知，下次同步时重试（仅本次页面会话有效） */
  const pendingNotices: NoticeItem[] = []

  /**
   * 通知中心同步：服务端为准。
   *
   * 首次升级会把旧版 localStorage 里的通知补传数据库，全部成功后删除本地键；
   * 之后通知只在数据库与当前页面内存中流转。
   */
  async function syncNoticesFromServer(): Promise<void> {
    let server: NoticeItem[] = []
    try {
      server = (await getNotices(50)).map((item) => ({
        id: item.id,
        ts: item.ts,
        type: item.type,
        title: item.title,
        detail: item.detail,
        read: item.read,
        entityType: item.entity_type || undefined,
        entityId: item.entity_id || undefined,
        route: item.route || undefined,
        actions: item.actions?.length ? item.actions : undefined,
        snoozeUntil: item.snooze_until ? Date.parse(item.snooze_until) || undefined : undefined,
        dismissed: item.dismissed || undefined,
      }))
    } catch {
      // 后端不可达时先用旧版本地通知兜底展示，不阻塞页面
      const legacy = readLegacyNotices()
      if (legacy.length && !notices.value.length) notices.value = legacy
      return
    }
    const serverIds = new Set(server.map((item) => item.id))
    // 1) 历史本地通知一次性迁移入库
    const legacy = readLegacyNotices()
    if (legacy.length) {
      let allOk = true
      for (const item of legacy) {
        if (serverIds.has(item.id)) continue
        try {
          await createNotice({
            id: item.id,
            type: item.type,
            title: item.title,
            detail: item.detail,
            ts: item.ts,
          })
          server.push(item)
          serverIds.add(item.id)
        } catch {
          allOk = false
        }
      }
      if (allOk) clearLegacyNotices()
    }
    // 2) 本次页面会话中网络失败的通知重试入库
    for (let index = pendingNotices.length - 1; index >= 0; index -= 1) {
      const item = pendingNotices[index]
      if (serverIds.has(item.id)) {
        pendingNotices.splice(index, 1)
        continue
      }
      try {
        await createNotice({
          id: item.id,
          type: item.type,
          title: item.title,
          detail: item.detail,
          ts: item.ts,
        })
        server.push(item)
        serverIds.add(item.id)
        pendingNotices.splice(index, 1)
      } catch {
        /* 下次同步继续重试 */
      }
    }
    notices.value = server.sort((left, right) => right.ts - left.ts).slice(0, 20)
  }

  /** 路由 + 实体信息（M06）：让通知点击能直达任务报告 / 简报正文 */
  interface NoticeTarget {
    entityType?: string
    entityId?: string
    route?: string
    actions?: NoticeAction[]
  }

  function pushNotice(
    type: NoticeItem['type'],
    title: string,
    detail: string,
    target?: NoticeTarget,
  ): void {
    const item: NoticeItem = {
      id: newId(),
      ts: Date.now(),
      type,
      title,
      detail,
      read: false,
      entityType: target?.entityType,
      entityId: target?.entityId,
      route: target?.route,
      actions: target?.actions,
    }
    notices.value = [item, ...notices.value].slice(0, 20)
    void createNotice({
      id: item.id,
      type,
      title,
      detail,
      ts: item.ts,
      entity_type: target?.entityType,
      entity_id: target?.entityId,
      route: target?.route,
      actions: target?.actions,
    }).catch(() => {
      // 后端不可用时暂存页面内存，下次同步重试入库
      pendingNotices.push(item)
    })
  }

  /** 通知动作（M06）：handle=已读；snooze=稍后提醒（延后未读）；dismiss=忽略 */
  function actNotice(id: string, action: 'snooze' | 'dismiss' | 'handle', minutes = 60): void {
    const target = notices.value.find((item) => item.id === id)
    if (action === 'snooze') {
      if (target) {
        target.read = false
        target.snoozeUntil = Date.now() + minutes * 60 * 1000
      }
    } else if (action === 'dismiss') {
      if (target) {
        target.read = true
        target.dismissed = true
      }
    } else if (target) {
      target.read = true
    }
    void actNoticeRemote(id, action, minutes).catch(() => {
      /* 失败保留本地状态，下次同步以服务端为准 */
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

  /** 视频/图片解析时携带的近期对话背景（不含当前问题，当前问题单独传递） */
  function visionDialogueContext(conversation: Conversation | undefined, messageId: string): string {
    if (!conversation) return ''
    const index = conversation.messages.findIndex((message) => message.id === messageId)
    const before = index >= 0 ? conversation.messages.slice(0, index) : conversation.messages
    const history = before
      .filter((message) => message.status !== 'pending' && message.status !== 'error')
      .map((message) => ({
        role: message.role,
        text: (message.text || message.response?.report || '').trim().replace(/\s+/g, ' '),
      }))
      .filter((message) => message.text)
    // 最后一条用户消息就是本轮正在发送的问题，已经单独作为 question 传递，避免重复
    if (history.length && history[history.length - 1].role === 'user') history.pop()
    const lines = history.slice(-4).map((message) => {
      const content = message.text.slice(0, 220)
      return `${message.role === 'user' ? '用户' : '助手'}：${content}`
    })
    return lines.join('\n').slice(0, 1600)
  }

  /** 视觉解析上下文 = 引用/上下文摘要 + 近期对话，避免用户引用旧回答时视觉模型丢失背景 */
  function visionParseContext(
    conversation: Conversation | undefined,
    messageId: string,
    contextSeed = '',
  ): string {
    const seed = contextSeed.trim().replace(/\s+/g, ' ').slice(0, 400)
    const dialogue = visionDialogueContext(conversation, messageId)
    return [seed ? `引用/补充上下文：${seed}` : '', dialogue]
      .filter(Boolean)
      .join('\n')
      .slice(0, 1600)
  }

  /** 发送前把本地文件逐个换成后端 file_id；已解析过的附件直接复用。 */
  async function uploadAttachments(
    attachments?: AttachmentMeta[],
    requestId?: string,
    question = '',
    conversationContext = '',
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
      const parsed = await parseFile(item.file as File, requestId, question, conversationContext)
      if (!parsed.file_id) {
        throw new Error(`附件「${item.name}」上传失败，请重试`)
      }
      if (parsed.credit) {
        try {
          useAuthStore().applyCreditUsage(parsed.credit)
        } catch {
          /* 非标准环境（无 pinia）下忽略 */
        }
      }
      item.file_id = parsed.file_id
      if (parsed.video) item.video = parsed.video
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

  /** 当前正在生成的回答消息：优先当前会话，其次任意会话（输入框暂停按钮用） */
  const streamingMessage = computed<ChatMessage | null>(() => {
    const active = activeConversation.value
    const inActive = active?.messages.find(
      (message) => message.status === 'pending' && !message.task,
    )
    if (inActive) return inActive
    for (const item of conversations.value) {
      const found = item.messages.find(
        (message) => message.status === 'pending' && !message.task,
      )
      if (found) return found
    }
    return null
  })

  /** 输入框暂停按钮：中止当前正在生成的回答 */
  function stopActive(): boolean {
    const target = streamingMessage.value
    if (!target) return false
    stop(target.id)
    return true
  }

  function isAbortError(error: unknown): boolean {
    return error instanceof DOMException && error.name === 'AbortError'
  }

  /** 单机模式开启 API_TOKEN 后 401：弹窗收集令牌，写入 sessionStorage（仅当前标签页） */
  async function promptApiToken(): Promise<string | null> {
    // 账号体系开启时 401 表示登录失效，不应再让用户填 API_TOKEN
    if (useAuthStore().authEnabled) return null
    try {
      const { value } = await ElMessageBox.prompt(
        '后端已开启访问鉴权（API_TOKEN），请输入访问令牌后重试。令牌仅保存在当前标签页，关闭后自动清除。',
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
    options?: { resume?: { streamId: string; attachmentIds: string[] } },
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
    // 本次回答的后台流 ID：断线重连、停止生成共用；刷新恢复时沿用原 request_id
    const streamId = options?.resume?.streamId || newId()
    streamIds.set(id, streamId)
    // 先把本轮追踪码挂到消息上：即使流式中断、没有完整 response，也能定位问题
    target.requestId = streamId
    // 附件只上传一次；401 重试、刷新恢复时复用 file_id
    let attachmentIds: string[] | null = options?.resume ? options.resume.attachmentIds : null

    /** 记下当前进行中的一轮：刷新后据此恢复界面并续传后端流（不重跑模型） */
    const rememberActiveTurn = (): void => {
      if (!conversation) return
      const index = conversation.messages.findIndex((message) => message.id === id)
      const before = index >= 0 ? conversation.messages.slice(0, index).reverse() : []
      const userMessage =
        before.find((message) => message.role === 'user') ?? {
          id: `${id}:u`,
          role: 'user' as const,
          text: payload.question || '',
          status: 'success' as const,
          ts: target.ts ?? Date.now(),
          attachments: target.attachments,
        }
      activeTurn.value = {
        conversationId: conversation.id,
        conversationTitle: conversation.title,
        userMessage: persistableMessage(userMessage),
        assistantMessage: persistableMessage(target),
        payload: {
          question: payload.question,
          session_id: payload.session_id,
          skill: payload.skill,
          references: payload.references,
          context_seed: payload.context_seed,
          source: payload.source,
          thinking_mode: payload.thinking_mode,
          analysis_context: payload.analysis_context,
        },
        requestId: streamId,
        attachmentIds: attachmentIds ?? undefined,
        savedAt: Date.now(),
      }
      persistLiveState()
    }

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
      // 先落一次快照：即便在上传附件期间刷新，也能恢复出当前问题气泡（不会整轮消失）
      rememberActiveTurn()
      if (attachmentIds === null) {
        attachmentIds = await uploadAttachments(
          attachments,
          streamId,
          payload.question,
          visionParseContext(conversation, id, payload.context_seed),
        )
      }
      // 上传完成后补全 attachment_ids，续传时请求体需与原来一致
      rememberActiveTurn()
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
      // 本轮回答已由后端写入数据库：后续删除/重算/重新生成需要同步操作服务端记录
      if (conversation) conversation.serverBacked = true
      // 统计范围变化时同步会话级上下文：后续追问继续使用最新范围（M01）
      const actualStart = target.response?.date_start ?? ''
      const actualEnd = target.response?.date_end ?? ''
      if (conversation && actualStart && actualEnd) {
        const carried = target.analysisContext
        conversation.analysisContext = {
          ...(carried ?? {}),
          date_start: actualStart,
          date_end: actualEnd,
        }
      }
      target.reconnecting = false
      target.reconnectAttempt = undefined
      target.status = 'success'
      target.requestId = target.response?.request_id || target.requestId || streamId
      target.contextMeta = target.response?.context_meta
      applyVisionRecheckUpdates(conversation, target.id, target.response)
      // 流式正文与最终 report 一致时保留，收尾不重排；不一致（降级/补齐）才交给 response 重渲染
      const finalReport = (target.response?.report ?? '').trim()
      if ((target.streamText ?? '').trim() !== finalReport) target.streamText = undefined
      if (target.thinkingStartedAt && !target.thinkingMs) {
        target.thinkingMs = Date.now() - target.thinkingStartedAt
      }
      // 思考正文留到会话结束：折叠后仍可点开回看，落盘前会剥掉
      const anomalies = target.response?.anomalies ?? []
      if (target.response?.timed_out) {
        pushNotice('error', '本轮处理超时', '已输出已完成与未完成步骤，回复「继续」可在下一轮接着处理')
      }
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
      // 本轮扣费明细：即时刷新顶栏积分胶囊；余额用完时提示一次
      try {
        const auth = useAuthStore()
        const usage = target.response?.credit
        auth.applyCreditUsage(usage)
        if (usage && !usage.exempt && usage.credits !== null && usage.credits <= 0) {
          pushNotice('error', '积分已用完', '请联系超级管理员分配积分后再继续使用 AI')
        }
      } catch {
        /* 非标准环境（无 pinia）下忽略 */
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

    // 积分用完：本地直接拦截，不发起请求（后端仍以 402 兜底）
    try {
      const auth = useAuthStore()
      if (auth.authEnabled && auth.loggedIn && !auth.hasCredits) {
        fail('积分不足，请联系超级管理员分配积分')
        return false
      }
    } catch {
      /* 非标准环境（无 pinia）下忽略 */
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
            fail(
              useAuthStore().authEnabled
                ? '登录已过期，请重新登录后再试'
                : '需要 API 访问令牌：可在「设置 → 数据管理」填写后重试',
            )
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
        } else if (error instanceof ApiError && error.status === 402) {
          // 积分不足：刷新余额并给出明确提示，不再重试
          try {
            void useAuthStore().refreshCredits()
          } catch {
            /* 忽略 */
          }
          fail(error.message || '积分不足，请联系超级管理员分配积分')
        } else {
          fail(error instanceof Error ? error.message : '请求失败，请稍后重试')
        }
      }
    } finally {
      dropPendingStream()
      controllers.delete(id)
      streamIds.delete(id)
      if (activeTurn.value?.requestId === streamId && activeTurn.value.assistantMessage?.id === id) {
        activeTurn.value = null
        persistLiveState()
      }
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
    const conv = options?.conversationId
      ? conversations.value.find((item) => item.id === options.conversationId) ??
        activeConversation.value ??
        conversations.value[0]
      : activeConversation.value ?? conversations.value[0]
    if (!conv) return false
    // 数据库会话首次打开的消息是异步拉的：发送前先补齐历史，避免新消息覆盖/丢失旧上下文展示
    if (conv.serverBacked && !conv.messages.length) {
      await hydrateConversation(conv.id)
    }
    // 仅附件消息给一个默认问题，后端 ChatRequest.question 要求非空
    const question = text || (attachments?.length ? '请分析附件内容' : '')
    const quote = options?.quote
    const contextSeed = composeContextSeed(quote, conv.contextSeed)
    // 分析上下文：显式传入优先，否则沿用会话当前上下文（看板下钻后追问保持同一范围）
    const analysisContext = options?.analysisContext ?? conv.analysisContext
    const turnMeta = {
      quote,
      references: options?.references,
      skill: options?.skill,
      source: options?.source,
      contextSeed,
      thinkingMode: options?.thinkingMode,
      analysisContext,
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
        analysis_context: analysisContext,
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
          analysisContext: next.analysisContext,
          conversationId: next.conversationId,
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
          analysisContext: options?.analysisContext,
          conversationId: conv?.id,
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
      analysisContext: item.analysisContext,
      conversationId: item.conversationId,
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

  /** 调整排队顺序：把 from 位置的项移动到目标下标 to（移动后的最终位置）。 */
  function moveQueued(from: number, to: number): void {
    const items = queue.value
    if (from < 0 || from >= items.length) return
    const target = Math.max(0, Math.min(items.length - 1, to))
    if (target === from) return
    const next = items.slice()
    const [moved] = next.splice(from, 1)
    next.splice(target, 0, moved)
    queue.value = next
  }

  function removeQueued(id: string): void {
    queue.value = queue.value.filter((item) => item.id !== id)
  }

  async function resend(id: string): Promise<void> {
    const conv = activeConversation.value
    if (!conv) return
    // 重新生成期间禁止并发：同一会话已有回答在生成或正在删除旧轮次时直接忽略连点
    if (loading.value || resending.value) return
    const index = conv.messages.findIndex((message) => message.id === id)
    if (index < 0) return
    const target = conv.messages[index]
    if (target.role !== 'assistant' || (!target.question && !target.attachments?.length)) return
    resending.value = true
    try {
      await resendInner(conv, id)
    } finally {
      resending.value = false
    }
  }

  const resending = ref(false)

  async function resendInner(conv: Conversation, id: string): Promise<void> {
    const index = conv.messages.findIndex((message) => message.id === id)
    if (index < 0) return
    const target = conv.messages[index]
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
    const analysisContext = target.analysisContext ?? previousUser?.analysisContext
    // 重新生成沿用本轮回答模式，避免深度思考的结论被快速模式覆盖
    const thinkingMode = target.thinkingMode ?? previousUser?.thinkingMode
    // 优先复用原始发送时的 context_seed；没有则按引用和任务续开重建
    const contextSeed = target.contextSeed ?? composeContextSeed(quote, conv.contextSeed)
    // 数据库会话重新生成前先删掉旧轮次，避免刷新后旧回答和新回答同时出现
    if (conv.serverBacked) {
      const oldRequestIds = [
        ...new Set(
          [target.requestId, target.response?.request_id || ''].filter(
            (value): value is string => Boolean(value),
          ),
        ),
      ]
      const oldSeq = target.turnSeq
      if (oldRequestIds.length || oldSeq) {
        try {
          await deleteSessionTurns(conv.id, {
            request_ids: oldRequestIds,
            seqs: oldSeq ? [oldSeq] : [],
          })
        } catch {
          /* 旧记录删除失败不阻断重新生成，刷新后以数据库为准 */
        }
      }
    }
    // 等待删除旧轮次期间列表可能变动：重新定位确保原位替换准确
    const currentIndex = conv.messages.findIndex((message) => message.id === id)
    if (currentIndex < 0) return
    conv.messages.splice(currentIndex, 1)
    const assistantId = newId()
    // 原位插入新的 pending 气泡：重试历史消息时回答不会跑到对话末尾
    conv.messages.splice(currentIndex, 0, {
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
      analysisContext,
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
        analysis_context: analysisContext,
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
  /** 跨页预填携带的分析上下文（看板下钻统计范围/渠道/计划），发送时随问题一起提交 */
  const pendingAnalysisContext = ref<AnalysisContext | null>(null)
  function navigateCompose(question: string, context?: AnalysisContext): void {
    const text = question.trim()
    if (!text) return
    pendingPrefill.value = text
    pendingAnalysisContext.value = context ?? null
    if (router.currentRoute.value.path !== '/chat') void router.push('/chat')
  }
  function takePendingPrefill(): string {
    const text = pendingPrefill.value
    pendingPrefill.value = ''
    return text
  }
  function takePendingAnalysisContext(): AnalysisContext | null {
    const context = pendingAnalysisContext.value
    pendingAnalysisContext.value = null
    return context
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
      const pair = conv.messages.slice(index, index + count)
      // 删除进行中的问答前先中止后台生成并取消流式会话：否则流跑完后端仍落库，刷新又会冒出来
      for (const message of pair) {
        if (message.status !== 'pending') continue
        const streamId = streamIds.get(message.id) || message.requestId || ''
        controllers.get(message.id)?.abort()
        if (streamId) void cancelChatStream(streamId)
      }
      const requestIds = [
        ...new Set(
          pair
            .map((message) => message.requestId || message.response?.request_id || '')
            .filter(Boolean),
        ),
      ]
      const seqs = [
        ...new Set(
          pair
            .map((message) => message.turnSeq)
            .filter((seq): seq is number => typeof seq === 'number' && seq > 0),
        ),
      ]
      conv.messages.splice(index, count)
      conv.updatedAt = Date.now()
      // 数据库是会话权威来源：不清服务端轮次的话刷新后这组问答会重新出现
      if (conv.serverBacked && (requestIds.length || seqs.length)) {
        void deleteSessionTurns(conv.id, { request_ids: requestIds, seqs }).catch(() => undefined)
      }
      return true
    }
    return false
  }

  /** 把整个对话导出为 Markdown / 纯文本 / JSON 文件 */
  function exportConversation(
    id: string,
    format: ConversationExportFormat = 'md',
  ): boolean {
    const conv = conversations.value.find((item) => item.id === id)
    if (!conv) return false
    const safeName = conv.title.replace(/[\\/:*?"<>|]/g, '_').slice(0, 40) || '对话'
    if (format === 'json') {
      const payload = {
        title: conv.title,
        exported_at: new Date().toISOString(),
        messages: conv.messages.map((message) => ({
          role: message.role,
          status: message.status,
          question: message.role === 'user' ? message.text : message.question || '',
          answer:
            message.role === 'user'
              ? ''
              : message.response?.report || message.error || '',
          attachments: (message.attachments ?? []).map((item) => item.name),
          request_id: message.response?.request_id || message.requestId || '',
          created_at: message.ts ?? null,
        })),
      }
      downloadText(
        `ad-agent-${safeName}`,
        JSON.stringify(payload, null, 2),
        'application/json;charset=utf-8',
        'json',
      )
      return true
    }
    const markdown = format === 'md'
    const lines: string[] = [markdown ? `# ${conv.title}` : conv.title, '']
    for (const message of conv.messages) {
      if (message.role === 'user') {
        lines.push(markdown ? '## 提问' : '【提问】', '', message.text || '（仅附件）', '')
        const names = (message.attachments ?? []).map((item) => item.name).filter(Boolean)
        if (names.length) lines.push(`> 附件：${names.join('、')}`, '')
      } else if (message.status === 'success') {
        lines.push(markdown ? '### 回答' : '【回答】', '', message.response?.report || '（无报告内容）', '')
      } else if (message.status === 'error') {
        lines.push(markdown ? '### 回答（失败）' : '【回答（失败）】', '', message.error || '请求失败', '')
      }
    }
    const content = lines.join('\n')
    if (markdown) {
      downloadText(`ad-agent-${safeName}`, content)
    } else {
      downloadText(`ad-agent-${safeName}`, content, 'text/plain;charset=utf-8', 'txt')
    }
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
      const requestId = message.response?.request_id || message.requestId || ''
      if (feedback === null) {
        message.feedback = undefined
        message.feedbackReason = undefined
        // 取消评价时同步撤回服务端评分，否则旧的点踩/点赞会一直留在反馈表里
        if (requestId) void cancelFeedback(requestId)
      } else {
        // 切换评价方向（点赞↔点踩）也要先撤旧记录：后端按 INSERT 追加，
        // 不撤的话同一轮会同时存在 good 和 bad 两条，污染统计与回流样本
        if (message.feedback && message.feedback !== feedback && requestId) {
          void cancelFeedback(requestId)
        }
        message.feedback = feedback
        message.feedbackReason = reason
      }
      return
    }
  }

  // 本次页面会话中已尝试同步的删除记录，避免重复请求
  const flushedDeletedIds = new Set<string>()

  /** 把浏览器里旧的删除记录补做服务端软删除，成功后清掉旧本地键。 */
  function flushDeletedSessionsToServer(): void {
    if (!deletedSessionIds.value.length) return
    for (const id of deletedSessionIds.value) {
      if (flushedDeletedIds.has(id)) continue
      flushedDeletedIds.add(id)
      void deleteSessionRemote(id)
        .then(() => {
          if (deletedSessionIds.value.every((entry) => flushedDeletedIds.has(entry))) {
            clearLegacyDeletedIds()
          }
        })
        .catch(() => flushedDeletedIds.delete(id))
    }
  }

  /**
   * 服务端会话同步：侧栏以数据库为准。
   *
   * 后端 /sessions 列出 chat_session；服务端会话先以空消息占位进侧栏，
   * 点开时再按需拉取 /sessions/{id}/turns（含完整回答响应），不再把消息缓存到浏览器。
   * 本地只保留刚创建还没提问的新对话、定时任务专属对话。
   */
  async function syncSessionsFromServer(): Promise<number> {
    if (syncingSessions.value) return 0
    syncingSessions.value = true
    try {
      const { items } = await getSessions(200)
      const deleted = new Set(deletedSessionIds.value)
      // 只对本地占位会话按「标题+日期」去重；服务端会话按 session_id 判定，
      // 否则同一天同名但内容不同的两个会话会被误判重复而漏显示
      const seen = new Set(
        conversations.value
          .filter((item) => !item.serverBacked)
          .map((item) => `${item.title}|${dayKey(item.updatedAt)}`),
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
        // 本地占位会话按「标题+日期」去重防重复；服务端会话以 session_id 判定，
        // 不再加标题 key——否则同日同标题的两个真实会话第二个会被吞掉
        const key = `${title}|${dayKey(ts)}`
        if (seen.has(key)) {
          const clash = conversations.value.find(
            (conv) => !conv.serverBacked && conv.title === title && dayKey(conv.updatedAt) === dayKey(ts),
          )
          if (clash) continue
        }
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

      // 服务端空会话不保留，但保留当前会话，避免“新建对话”按钮失灵
      const active = activeConversation.value
      let kept = conversations.value.filter(
        (conv) => conv.serverBacked || conv.messages.length > 0 || conv.id === active?.id,
      )
      if (kept.length > MAX_CONVERSATIONS) {
        kept = [...kept]
          .sort((a, b) => b.updatedAt - a.updatedAt)
          .slice(0, MAX_CONVERSATIONS)
        if (active && !kept.some((item) => item.id === active.id)) kept.push(active)
      }
      const changed = added > 0 || kept.length !== conversations.value.length
      conversations.value = kept

      // 刷新后同一标签页恢复上次打开的数据库会话；如果用户已经开始新提问则不打扰
      if (
        rememberedActiveId &&
        activeId.value !== rememberedActiveId &&
        !activeConversation.value?.messages.length
      ) {
        const target = conversations.value.find((item) => item.id === rememberedActiveId)
        if (target?.serverBacked) {
          activeId.value = target.id
          void hydrateConversation(target.id)
        }
      }
      return changed ? added : 0
    } catch {
      // 后端不可用时保持当前页面已有视图，不清空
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
    const inflight = hydratePromises.get(id)
    if (inflight) return inflight
    hydratingIds.value = { ...hydratingIds.value, [id]: true }
    const task = (async () => {
      try {
        const { turns } = await getSessionTurns(id, 100)
        if (!turns.length) return false
        // 请求期间用户可能已开始提问：出现 pending 消息就不覆盖
        if (conv.messages.some((message) => message.status === 'pending')) return false
        const messages = turnsToMessages(id, turns)
        conv.messages = messages
        // 刷新后恢复会话级分析上下文：最近一轮携带的统计范围，后续追问继续沿用（M01）
        const lastContext = [...messages]
          .reverse()
          .find((message) => message.analysisContext)?.analysisContext
        if (lastContext) conv.analysisContext = lastContext
        if (!conv.title || conv.title === '新对话' || conv.title === '对话') {
          conv.title = title?.trim() || titleFromMessages(messages)
        }
        const firstTs = messages[0]?.ts
        if (firstTs) conv.createdAt = Math.min(conv.createdAt, firstTs)
        conv.serverBacked = true
        return true
      } catch {
        // 网络失败时保留占位会话，下次点开可重试
        return false
      } finally {
        const next = { ...hydratingIds.value }
        delete next[id]
        hydratingIds.value = next
        hydratePromises.delete(id)
      }
    })()
    hydratePromises.set(id, task)
    return task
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
    pendingNotices.splice(0, pendingNotices.length)
    void clearNoticesRemote().catch(() => {
      /* 失败时下次同步会从服务端拉回，避免“假清空” */
    })
  }

  /**
   * 页面加载后恢复：从后端拉回当前账号的实时状态，排队问题原样回到输入框上方；
   * 正在回复的回答恢复气泡并用原 request_id 续传后端流（后端 Agent 独立线程执行，不会重跑模型）。
   */
  async function restoreLiveChatState(): Promise<void> {
    let snapshot: PersistedLiveState | null = null
    try {
      const raw = await getChatLiveState()
      if (raw && typeof raw === 'object') {
        const savedAt = Number(raw.savedAt || 0)
        if (!savedAt || Date.now() - savedAt <= LIVE_STATE_TTL_MS) {
          snapshot = raw as unknown as PersistedLiveState
        }
      }
    } catch {
      return
    }
    if (!snapshot) return
    // 拉取期间用户已经开始新的提问/排队：以当前界面为准，不用旧快照覆盖
    if (activeTurn.value || queue.value.length || loading.value) return
    // 1. 恢复排队问题（未上传完成的本地附件刷新后无法恢复，只能保留文字并提示）
    const restoredQueue: QueuedItem[] = []
    let dropped = 0
    for (const raw of Array.isArray(snapshot.queue) ? snapshot.queue : []) {
      if (!raw || typeof raw !== 'object') continue
      const text = typeof raw.text === 'string' ? raw.text : ''
      const attachments = persistableAttachments(raw.attachments)
      if (!text.trim() && !attachments?.length) {
        dropped += 1
        continue
      }
      restoredQueue.push({
        id: typeof raw.id === 'string' && raw.id ? raw.id : newId(),
        text,
        attachments,
        references: Array.isArray(raw.references) ? raw.references : undefined,
        skill: raw.skill,
        source: raw.source,
        quote: raw.quote,
        thinkingMode: raw.thinkingMode,
        // 回到入队时的会话：不恢复的话出队会发到当前选中的其他会话
        conversationId: typeof raw.conversationId === 'string' && raw.conversationId ? raw.conversationId : undefined,
      })
    }
    if (restoredQueue.length) queue.value = restoredQueue
    if (dropped > 0) {
      pushNotice('error', '部分排队消息未恢复', '刷新前尚未上传完成的附件无法恢复，请重新添加后发送')
    }
    const active = snapshot.active
    if (!active?.requestId || !active.conversationId || !active.assistantMessage?.id) {
      if (queue.value.length && !loading.value) pumpQueue()
      return
    }
    // 2. 同步恢复进行中的会话与 pending 气泡，避免 hydrate 把本轮覆盖掉
    let conv = conversations.value.find((item) => item.id === active.conversationId)
    if (!conv) {
      conv = {
        id: active.conversationId,
        title: active.conversationTitle || '对话',
        messages: [],
        createdAt: active.userMessage?.ts ?? active.assistantMessage.ts ?? Date.now(),
        updatedAt: Date.now(),
        serverBacked: false,
      }
      conversations.value = [conv, ...conversations.value].slice(0, MAX_CONVERSATIONS)
    }
    const restoredAssistant: ChatMessage = {
      ...active.assistantMessage,
      status: 'pending',
      error: undefined,
      streamText: undefined,
      streamThinking: undefined,
      progress: undefined,
      requestId: active.requestId,
    }
    const restoredMessages = [active.userMessage, restoredAssistant].filter(
      (message): message is ChatMessage => Boolean(message?.id),
    )
    for (const message of restoredMessages) {
      if (!conv.messages.some((item) => item.id === message.id)) conv.messages.push(message)
    }
    if (rememberedActiveId === active.conversationId || !rememberedActiveId) {
      activeId.value = active.conversationId
    }
    activeTurn.value = { ...active, assistantMessage: restoredAssistant }
    void recoverActiveTurn(conv, restoredAssistant, active)
  }

  /** 恢复中的回答：合并历史轮次 → 确认后端流仍存在 → 用原请求续传事件 */
  async function recoverActiveTurn(
    conv: Conversation,
    assistant: ChatMessage,
    active: PersistedActiveTurn,
  ): Promise<void> {
    try {
      const { turns } = await getSessionTurns(active.conversationId, 100)
      const history = turnsToMessages(active.conversationId, turns)
      if (history.length) {
        // 后端其实已经跑完并落库：直接用数据库历史，不再重连
        const alreadySaved = history.some(
          (message) =>
            message.role === 'assistant' &&
            (message.requestId === active.requestId ||
              message.response?.request_id === active.requestId),
        )
        if (alreadySaved) {
          conv.messages = history
          conv.serverBacked = true
          activeTurn.value = null
          persistLiveState()
          pumpQueue()
          return
        }
        const existingIds = new Set(conv.messages.map((item) => item.id))
        conv.messages = [
          ...history.filter((item) => !existingIds.has(item.id)),
          ...conv.messages,
        ]
        conv.serverBacked = true
        if (!conv.title || conv.title === '新对话' || conv.title === '对话') {
          conv.title = active.conversationTitle || titleFromMessages(history)
        }
      }
    } catch {
      /* 新会话（首轮完成前没有历史）或网络失败：不影响本轮恢复 */
    }
    // 气泡可能已被删除（连同对话）：放弃恢复并继续推进队列
    if (!conv.messages.some((message) => message.id === assistant.id)) {
      activeTurn.value = null
      persistLiveState()
      pumpQueue()
      return
    }
    let resumable = false
    try {
      const status = await getChatStreamStatus(active.requestId)
      resumable = status.exists
    } catch {
      resumable = false
    }
    if (!resumable) {
      // 后端重启过或流式会话已过期：无法续传，明确提示并允许重试
      assistant.status = 'error'
      assistant.error = '页面刷新后原回答已中断，请点击重新生成或重新提问'
      activeTurn.value = null
      persistLiveState()
      pumpQueue()
      return
    }
    await run(assistant.id, active.payload, assistant.attachments, {
      resume: { streamId: active.requestId, attachmentIds: active.attachmentIds ?? [] },
    })
  }

  // 页面加载时从后端恢复刷新前的排队问题与进行中回答
  void restoreLiveChatState()

  return {
    messages,
    activeHydrating,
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
    actNotice,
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
    takePendingAnalysisContext,
    stop,
    streamingMessage,
    stopActive,
    ask,
    resend,
    sendQueuedNow,
    updateQueued,
    moveQueued,
    removeQueued,
    loadExamples,
    syncSessionsFromServer,
    syncingSessions,
    flushDeletedSessionsToServer,
    hydrateConversation,
  }
})
