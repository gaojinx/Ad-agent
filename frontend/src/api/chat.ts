import type {
  BudgetSuggestions,
  BudgetSuggestion,
  AdminOpsOverview,
  AnswerQualityReport,
  AttachmentDetail,
  AuditLogItem,
  BackupStatus,
  BackupVerifyResult,
  ChatReference,
  ChatRequest,
  ChatResponse,
  ContextCompactRequest,
  ContextCompactResponse,
  CreditUsage,
  DashboardSummary,
  DbTestResult,
  DigestOverview,
  DigestResult,
  DigestSubscriptionPayload,
  EvalCaseInput,
  EvalCaseSaved,
  EvalCaseSuggestion,
  EvalSummary,
  McpBuiltinTool,
  McpServerProfile,
  McpServersResponse,
  McpTestResult,
  MetricAlertLastResult,
  MetricAlertPayload,
  MetricAlertRule,
  MetricAlertsOverview,
  TargetEvaluation,
  TargetItem,
  TargetPayload,
  TargetsOverview,
  TargetTrend,
  ExampleResponse,
  FeedbackRecordsResponse,
  FeedbackStats,
  HealthResponse,
  KnowledgeConsolidateItem,
  KnowledgeConsolidatePlan,
  KnowledgeConsolidateResult,
  KnowledgeWebLearnCancelResult,
  KnowledgeWebLearnResult,
  KnowledgeWebLearnStatus,
  KnowledgeItem,
  MemoryItem,
  MemoryListResponse,
  ModelListRequest,
  ModelListResult,
  ModelCapability,
  ModelProfile,
  ParsedAttachment,
  PromotedAttachment,
  PendingKnowledgeItem,
  PeriodChange,
  DataQualityResponse,
  ImportBatchItem,
  ImportBatchUndoResult,
  ImportFilePreview,
  ImportResult,
  ImportTablesResponse,
  ImportPreview,
  DemoDataResult,
  SessionSearchResponse,
  UsageSummary,
  ScheduledTask,
  ScheduledTaskPayload,
  SessionListResponse,
  SessionScope,
  SessionTrashResponse,
  SessionTurnsResponse,
  SettingsResponse,
  SettingsTestRequest,
  SettingsTestResult,
  SettingsUpdate,
  PublicShareResponse,
  RestoreDrillPayload,
  RestoreDrillRecord,
  ShareLinkItem,
  SkillCreatePayload,
  SkillEditPayload,
  SkillItem,
  SkillVersionItem,
  SkillListResponse,
  SkillTrashResponse,
  StreamNodeEvent,
  TraceDetail,
  StreamDeltaEvent,
  StreamToolEvent,
  TaskFixResult,
  TaskListResponse,
  TaskTrashResponse,
  TrashedSkill,
  TrashedTask,
} from './types'
import {
  ApiError,
  getApiToken,
  getAuthToken,
  getSettingsToken,
  getUserId,
  handleAuthExpired,
  http,
} from './http'

type RawObject = Record<string, unknown>

function normalizeChat(raw: RawObject): ChatResponse {
  const rows = Array.isArray(raw.rows) ? (raw.rows as Record<string, unknown>[]) : []
  const columns = Array.isArray(raw.columns) ? (raw.columns as string[]) : []
  const suggestions = Array.isArray(raw.suggestions)
    ? (raw.suggestions as RawObject[])
        .filter((item) => item && typeof item === 'object' && item.question)
        .map((item) => ({
          label: String(item.label ?? ''),
          question: String(item.question),
        }))
    : []
  return {
    request_id: String(raw.request_id ?? ''),
    session_id: raw.session_id ? String(raw.session_id) : undefined,
    question: String(raw.question ?? ''),
    intent: raw.intent === 'unsafe' || raw.intent === 'out_of_scope' ? raw.intent : 'in_scope',
    intent_reason: String(raw.intent_reason ?? ''),
    intent_title: String(raw.intent_title ?? ''),
    invalid_question: Boolean(raw.invalid_question),
    clarify_question: Boolean(raw.clarify_question),
    general_answer: Boolean(raw.general_answer),
    mcp_server: String(raw.mcp_server ?? ''),
    mcp_tool: String(raw.mcp_tool ?? ''),
    action_type: (
      [
        'create_skill',
        'create_task',
        'run_task',
        'enable_task',
        'disable_task',
        'view_task',
        'update_task',
      ] as const
    ).includes(raw.action_type as never)
      ? (raw.action_type as ChatResponse['action_type'])
      : '',
    action_name: String(raw.action_name ?? ''),
    attachments: Array.isArray(raw.attachments) ? (raw.attachments as unknown[]).map(String) : [],
    references: Array.isArray(raw.references)
      ? (raw.references as RawObject[])
          .map((item) => {
            const type = String(item?.type ?? '') as ChatReference['type']
            const label = String(item?.label ?? '').trim()
            const value = String(item?.value ?? '').trim()
            if (!['skill', 'metric', 'table', 'knowledge', 'task'].includes(type) || !label || !value) {
              return null
            }
            return { type, label, value } satisfies ChatReference
          })
          .filter((item): item is ChatReference => item !== null)
      : undefined,
    skill: String(raw.skill ?? ''),
    sql: String(raw.sql ?? ''),
    sql_valid: Boolean(raw.sql_valid),
    validate_msg: String(raw.validate_msg ?? ''),
    retry_count: Number(raw.retry_count ?? 0),
    columns,
    column_meta: Array.isArray(raw.column_meta) ? (raw.column_meta as ChatResponse['column_meta']) : [],
    rows,
    row_count: Number(raw.row_count ?? rows.length),
    truncated: Boolean(raw.truncated),
    data_warning: String(raw.data_warning ?? ''),
    anomalies: Array.isArray(raw.anomalies) ? (raw.anomalies as ChatResponse['anomalies']) : [],
    period_changes: Array.isArray(raw.period_changes)
      ? (raw.period_changes as PeriodChange[]).filter(
          (item) => item && typeof item === 'object' && typeof item.change === 'number',
        )
      : [],
    time_matched: raw.time_matched !== false,
    date_start: String(raw.date_start ?? ''),
    date_end: String(raw.date_end ?? ''),
    tables_used: Array.isArray(raw.tables_used) ? (raw.tables_used as unknown[]).map(String) : [],
    data_latest: String(raw.data_latest ?? ''),
    range_note: String(raw.range_note ?? ''),
    report: String(raw.report ?? ''),
    follow_up: String(raw.follow_up ?? ''),
    suggestions,
    trace: Array.isArray(raw.trace) ? (raw.trace as ChatResponse['trace']) : [],
    latency_ms: Number(raw.latency_ms ?? 0),
    model: String(raw.model ?? ''),
    answer_profile: String(raw.answer_profile ?? ''),
    fallback_used: Boolean(raw.fallback_used),
    thinking_mode:
      raw.thinking_mode === 'fast' || raw.thinking_mode === 'deep' || raw.thinking_mode === 'auto'
        ? raw.thinking_mode
        : undefined,
    thinking_resolved:
      raw.thinking_resolved === 'deep' || raw.thinking_resolved === 'fast'
        ? raw.thinking_resolved
        : undefined,
    thinking_reason: String(raw.thinking_reason ?? ''),
    reasoning:
      raw.reasoning && typeof raw.reasoning === 'object'
        ? (raw.reasoning as ChatResponse['reasoning'])
        : undefined,
    web_decision:
      raw.web_decision && typeof raw.web_decision === 'object'
        ? (raw.web_decision as ChatResponse['web_decision'])
        : undefined,
    timed_out: Boolean(raw.timed_out),
    timeout_sec: Number(raw.timeout_sec ?? 0),
    link_lookup:
      raw.link_lookup && typeof raw.link_lookup === 'object'
        ? (raw.link_lookup as ChatResponse['link_lookup'])
        : undefined,
    knowledge_refs: Array.isArray(raw.knowledge_refs)
      ? (raw.knowledge_refs as unknown[])
          .filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
          .map((item) => ({
            name: String(item.name ?? ''),
            title: String(item.title ?? ''),
            auto: Boolean(item.auto),
          }))
          .filter((item) => item.title)
      : [],
    playbook:
      raw.playbook && typeof raw.playbook === 'object' && String((raw.playbook as Record<string, unknown>).name ?? '')
        ? {
            id: String((raw.playbook as Record<string, unknown>).id ?? ''),
            name: String((raw.playbook as Record<string, unknown>).name ?? ''),
            steps: Array.isArray((raw.playbook as Record<string, unknown>).steps)
              ? ((raw.playbook as Record<string, unknown>).steps as unknown[]).map(String)
              : [],
            failed: Number((raw.playbook as Record<string, unknown>).failed ?? 0),
          }
        : undefined,
    web_lookup:
      raw.web_lookup && typeof raw.web_lookup === 'object'
        ? (raw.web_lookup as ChatResponse['web_lookup'])
        : undefined,
    vision_recheck:
      raw.vision_recheck && typeof raw.vision_recheck === 'object'
        ? (raw.vision_recheck as ChatResponse['vision_recheck'])
        : undefined,
    context_meta:
      raw.context_meta && typeof raw.context_meta === 'object'
        ? (raw.context_meta as ChatResponse['context_meta'])
        : undefined,
    correction_learned:
      raw.correction_learned &&
      typeof raw.correction_learned === 'object' &&
      String((raw.correction_learned as Record<string, unknown>).correct_behavior ?? '').trim()
        ? {
            trigger: String((raw.correction_learned as Record<string, unknown>).trigger ?? ''),
            correct_behavior: String(
              (raw.correction_learned as Record<string, unknown>).correct_behavior ?? '',
            ).trim(),
            target_node: String(
              (raw.correction_learned as Record<string, unknown>).target_node ?? '',
            ),
            target_node_label: String(
              (raw.correction_learned as Record<string, unknown>).target_node_label ?? '',
            ),
          }
        : undefined,
    corrections_applied: Array.isArray(raw.corrections_applied)
      ? (raw.corrections_applied as RawObject[])
          .filter(
            (item) =>
              item &&
              typeof item === 'object' &&
              String(item.correct_behavior ?? '').trim(),
          )
          .map((item) => ({
            id: String(item.id ?? ''),
            trigger: String(item.trigger ?? ''),
            correct_behavior: String(item.correct_behavior ?? '').trim(),
            target_node: String(item.target_node ?? ''),
            target_node_label: String(item.target_node_label ?? ''),
            source: String(item.source ?? 'auto'),
          }))
      : [],
    credit:
      raw.credit && typeof raw.credit === 'object'
        ? (raw.credit as ChatResponse['credit'])
        : null,
    created_at: String(raw.created_at ?? ''),
  }
}

function normalizeHealth(raw: RawObject): HealthResponse {
  const database = raw.database as { ok?: boolean } | undefined
  const llm = raw.llm as { configured?: boolean; model?: string } | undefined
  const embedding = raw.embedding as { enabled?: boolean } | undefined
  const vision = raw.vision as { configured?: boolean } | undefined
  const video = raw.video as { configured?: boolean } | undefined
  return {
    status: raw.status === 'degraded' ? 'degraded' : 'ok',
    db: database?.ok ?? Boolean(raw.db),
    llm: llm?.configured ?? Boolean(raw.llm),
    embedding: embedding?.enabled ?? Boolean(raw.embedding),
    vision: vision?.configured,
    video: video?.configured,
    model: llm?.model ?? (typeof raw.model === 'string' ? raw.model : ''),
  }
}

export async function postChat(payload: ChatRequest): Promise<ChatResponse> {
  // LLM 全链路含重试可能超过默认 30s，单独放宽
  const { data } = await http.post<RawObject>('/chat', payload, { timeout: 180_000 })
  return normalizeChat(data)
}

/** 用当前模型把任务对话最近消息压成续开摘要。 */
export async function compactContext(
  payload: ContextCompactRequest,
): Promise<ContextCompactResponse> {
  const { data } = await http.post<ContextCompactResponse>('/context/compact', payload, {
    timeout: 90_000,
  })
  return data
}

export interface ChatStreamHandlers {
  onNode?: (event: StreamNodeEvent) => void
  /** 模型思考增量（深度思考） */
  onThinking?: (text: string) => void
  /** 正文增量（逐 token） */
  onContent?: (text: string) => void
  /** 工具调用过程状态变化 */
  onTool?: (event: StreamToolEvent) => void
  /** 重试/降级：丢弃已渲染的流式正文 */
  onReset?: () => void
  /** 网络中断后准备第 N 次重连（从 1 开始）；UI 可展示“正在重连” */
  onReconnect?: (attempt: number) => void
  /** 传入 AbortController.signal 可中断流式请求（停止生成） */
  signal?: AbortSignal
}

const MAX_STREAM_RECONNECTS = 6

function createRequestId(): string {
  if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) {
    return crypto.randomUUID().replace(/-/g, '')
  }
  return `${Date.now()}${Math.random().toString(16).slice(2)}`.slice(0, 32)
}

function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
}

/** 只对网络抖动、网关错误和“流提前结束”重连；业务错误不重试。 */
function isRetryableStreamError(error: unknown): boolean {
  if (isAbort(error)) return false
  if (error instanceof ApiError) {
    if (error.code === 'STREAM_EMPTY' || error.code === 'BACKEND_UNAVAILABLE') return true
    return error.status === 502 || error.status === 503 || error.status === 504
  }
  return (
    error instanceof TypeError ||
    (error instanceof Error && /network|fetch|load failed|connection/i.test(error.message))
  )
}

/** 可被 AbortSignal 打断的等待：点「停止」时重连退避不会拖慢关闭。 */
function wait(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('Aborted', 'AbortError'))
      return
    }
    const timer = window.setTimeout(() => {
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    const onAbort = () => {
      window.clearTimeout(timer)
      reject(new DOMException('Aborted', 'AbortError'))
    }
    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

/** 消费 /chat/stream 的 SSE：逐节点回调进度，最终返回与 /chat 一致的响应。
 *
 * Agent 在后端独立线程执行。连接意外断开时，使用同一个 request_id 和
 * Last-Event-ID 自动重连，只补发缺失事件，不会重新跑模型。
 */
export async function postChatStream(
  payload: ChatRequest,
  handlers: ChatStreamHandlers = {},
): Promise<ChatResponse> {
  const base = (import.meta.env.VITE_API_BASE ?? '/api').replace(/\/$/, '')
  const requestId = payload.request_id || createRequestId()
  const token = getSettingsToken()
  const apiToken = getApiToken()
  const authToken = getAuthToken()
  let lastEventId = 0
  let result: ChatResponse | null = null
  let reconnectAttempt = 0

  const connect = async (): Promise<ChatResponse> => {
    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    }
    if (token) headers['X-Settings-Token'] = token
    if (authToken) headers['X-Auth-Token'] = authToken
    if (apiToken) headers.Authorization = `Bearer ${apiToken}`
    const userId = getUserId()
    if (userId) headers['X-User-Id'] = userId
    if (lastEventId > 0) headers['Last-Event-ID'] = String(lastEventId)

    const response = await fetch(`${base}/chat/stream`, {
      method: 'POST',
      headers,
      // 登录态走 HttpOnly Cookie，SSE 也必须带上凭据
      credentials: 'include',
      body: JSON.stringify({ ...payload, request_id: requestId }),
      signal: handlers.signal,
    })
    if (!response.ok || !response.body) {
      const contentType = response.headers.get('content-type') ?? ''
      const jsonError = contentType.includes('json')
      let detail = `请求失败（HTTP ${response.status}）`
      if (jsonError) {
        try {
          const data = (await response.json()) as { detail?: string }
          if (data?.detail) detail = String(data.detail)
        } catch {
          /* 非 JSON 错误体忽略 */
        }
      }
      // SSE 不经过 axios 拦截器：401 时同样清理登录态并广播过期，路由会跳登录页
      if (response.status === 401) handleAuthExpired()
      // Vite/网关在后端未启动时返回 HTML 500，这不是业务错误，按可重连处理
      const gatewayDown = response.status >= 500 && !jsonError
      throw new ApiError(
        gatewayDown ? '后端服务暂不可用，正在自动重连…' : detail,
        gatewayDown ? 'BACKEND_UNAVAILABLE' : `HTTP_${response.status}`,
        response.status,
      )
    }

    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''

    const consume = (chunk: string) => {
      const lines = chunk.split('\n')
      const dataLine = lines.find((item) => item.startsWith('data:'))
      if (!dataLine) return
      const idLine = lines.find((item) => item.startsWith('id:'))
      const seq = idLine ? Number(idLine.slice(3).trim()) : 0
      const event = JSON.parse(dataLine.slice(5).trim()) as
        | (StreamNodeEvent & { type: 'node' | 'node_start' })
        | StreamDeltaEvent
        | { type: 'done'; response: RawObject }
        | { type: 'error'; message?: string }
      if (Number.isFinite(seq) && seq > 0) lastEventId = seq
      if (event.type === 'node' || event.type === 'node_start') {
        handlers.onNode?.({ ...event, seq })
      } else if (event.type === 'thinking') {
        handlers.onThinking?.(event.text)
      } else if (event.type === 'content') {
        handlers.onContent?.(event.text)
      } else if (event.type === 'tool') {
        handlers.onTool?.(event)
      } else if (event.type === 'reset') {
        handlers.onReset?.()
      } else if (event.type === 'done') result = normalizeChat(event.response)
      else if (event.type === 'error') {
        throw new ApiError(String(event.message ?? 'Agent 执行失败'), 'STREAM_ERROR')
      }
    }

    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let index = buffer.indexOf('\n\n')
      while (index >= 0) {
        consume(buffer.slice(0, index))
        buffer = buffer.slice(index + 2)
        index = buffer.indexOf('\n\n')
      }
    }
    if (buffer.trim()) consume(buffer)
    if (!result) throw new ApiError('流式响应未返回最终结果', 'STREAM_EMPTY')
    return result
  }

  for (;;) {
    try {
      return await connect()
    } catch (error) {
      // 已拿到 done 事件但连接在收尾时断开：直接使用已收到的结果
      if (result) return result
      if (handlers.signal?.aborted || isAbort(error)) throw error
      if (!isRetryableStreamError(error) || reconnectAttempt >= MAX_STREAM_RECONNECTS) throw error
      reconnectAttempt += 1
      handlers.onReconnect?.(reconnectAttempt)
      await wait(Math.min(600 * 2 ** (reconnectAttempt - 1), 5000), handlers.signal)
      if (handlers.signal?.aborted) {
        throw new DOMException('Aborted', 'AbortError')
      }
    }
  }
}

export interface ChatStreamStatus {
  exists: boolean
  done: boolean
  cancelled: boolean
  timed_out: boolean
}

/** 当前账号进行中的回答与排队追问（按账号落库，刷新/换标签后恢复） */
export async function getChatLiveState(): Promise<Record<string, unknown>> {
  const { data } = await http.get<RawObject>('/chat/live-state', { timeout: 5_000 })
  const state = data.state
  return state && typeof state === 'object' ? (state as Record<string, unknown>) : {}
}

export async function saveChatLiveState(
  state: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  const { data } = await http.put<RawObject>(
    '/chat/live-state',
    { state },
    { timeout: 5_000 },
  )
  const saved = data.state
  return saved && typeof saved === 'object' ? (saved as Record<string, unknown>) : {}
}

export async function clearChatLiveState(): Promise<void> {
  try {
    await http.delete('/chat/live-state', { timeout: 5_000 })
  } catch {
    /* 清理失败不影响本地退出流程 */
  }
}

/** 查询流式会话是否仍在后端：刷新页面后用于判断原回答能否续传 */
export async function getChatStreamStatus(streamId: string): Promise<ChatStreamStatus> {
  const { data } = await http.get<RawObject>(
    `/chat/stream/${encodeURIComponent(streamId)}/status`,
    { timeout: 5_000 },
  )
  return {
    exists: Boolean(data.exists),
    done: Boolean(data.done),
    cancelled: Boolean(data.cancelled),
    timed_out: Boolean(data.timed_out),
  }
}

/** 停止后端的后台生成；连接已断开时也可调用。失败静默，不影响本地“已停止”状态。 */
export async function cancelChatStream(streamId: string): Promise<void> {
  if (!streamId) return
  try {
    await http.post(`/chat/stream/${encodeURIComponent(streamId)}/cancel`, undefined, {
      timeout: 5_000,
    })
  } catch {
    /* 停止接口失败时本地仍按用户意图结束 */
  }
}

/** 附件解析是纯上传、可安全重试：后端重启/网关 500 时自动重试，避免整轮对话直接失败。 */
const MAX_PARSE_ATTEMPTS = 5

function isRetryableParseError(error: unknown): boolean {
  if (error instanceof ApiError) {
    if (error.code === 'NETWORK_ERROR') return true
    return error.status === 500 || error.status === 502 || error.status === 503 || error.status === 504
  }
  return (
    error instanceof TypeError ||
    (error instanceof Error && /network|fetch|load failed|connection/i.test(error.message))
  )
}

/** 查询操作审计日志（管理员及以上） */
export async function getAuditLogs(params?: {
  limit?: number
  action?: string
  keyword?: string
  user_id?: string
  path_prefix?: string
}): Promise<{ items: AuditLogItem[] }> {
  const { data } = await http.get<{ items: AuditLogItem[] }>('/audit', { params })
  return { items: Array.isArray(data.items) ? data.items : [] }
}

export type AuditExportFormat = 'csv' | 'xlsx' | 'json'

/** 按当前筛选条件导出审计日志（支持 CSV / Excel / JSON，最多 5000 条） */
export async function exportAuditLogs(params?: {
  limit?: number
  action?: string
  keyword?: string
  user_id?: string
  path_prefix?: string
  format?: AuditExportFormat
}): Promise<Blob> {
  const { data } = await http.get<Blob>('/audit/export', {
    params,
    responseType: 'blob',
    timeout: 30_000,
  })
  return data
}

/** 把已上传的表格附件一键导入为可 SQL 查询的 imp_ 数据表（全量数据） */
export async function promoteAttachment(fileId: string): Promise<PromotedAttachment> {
  const { data } = await http.post<RawObject>(`/files/${encodeURIComponent(fileId)}/promote`, undefined, {
    timeout: 60_000,
  })
  return {
    file_id: String(data.file_id ?? fileId),
    filename: String(data.filename ?? ''),
    table_name: String(data.table_name ?? ''),
    display_name: String(data.display_name ?? ''),
    row_count: Number(data.row_count ?? 0),
    columns: Array.isArray(data.columns) ? (data.columns as PromotedAttachment['columns']) : [],
  }
}

/** 查看附件当前识别文本与多轮补充笔记（用于「已重新识别」摘要弹窗） */
export async function getAttachmentDetail(fileId: string): Promise<AttachmentDetail> {
  const { data } = await http.get<AttachmentDetail>(`/files/${encodeURIComponent(fileId)}`)
  return {
    file_id: String(data.file_id ?? fileId),
    filename: String(data.filename ?? ''),
    kind: String(data.kind ?? ''),
    text: String(data.text ?? ''),
    truncated: Boolean(data.truncated),
    visual_cache: String(data.visual_cache ?? ''),
    vision_rounds: Number(data.vision_rounds ?? 0),
    vision_updated_at: String(data.vision_updated_at ?? ''),
    visual_notes: Array.isArray(data.visual_notes) ? data.visual_notes : [],
    video: data.video && typeof data.video === 'object' ? data.video : null,
  }
}

export async function parseFile(
  file: File,
  requestId?: string,
  question = '',
  conversationContext = '',
): Promise<ParsedAttachment> {
  const form = new FormData()
  form.append('file', file)
  const trimmedQuestion = question.trim()
  if (trimmedQuestion) form.append('question', trimmedQuestion)
  const trimmedContext = conversationContext.trim()
  if (trimmedContext) form.append('conversation_context', trimmedContext)
  const isVideo = /\.(mp4|mov|webm|m4v|mkv)$/i.test(file.name)
  // 图片与视频一样走视觉模型并预扣积分：网关 500 后重试会重复调模型、重复计费，不自动重试
  const isImage = /\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(file.name)
  // 视频解析要抽帧并等待视觉模型返回，耗时明显长于普通附件；且不做自动重试，避免重复扣费与长时间卡住
  const maxAttempts = isVideo || isImage ? 1 : MAX_PARSE_ATTEMPTS
  const timeout = isVideo ? 240_000 : 60_000
  let lastError: unknown

  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    try {
      // 不手动设置 Content-Type，交给 axios/浏览器补齐 multipart boundary
      const { data } = await http.post<RawObject>('/files/parse', form, {
        timeout,
        headers: requestId ? { 'X-Request-Id': requestId } : undefined,
      })
      return {
        file_id: String(data.file_id ?? ''),
        filename: String(data.filename ?? file.name),
        kind: String(data.kind ?? ''),
        row_count: Number(data.row_count ?? 0),
        video:
          data.video && typeof data.video === 'object'
            ? (data.video as ParsedAttachment['video'])
            : null,
        credit:
          data.credit && typeof data.credit === 'object'
            ? (data.credit as CreditUsage)
            : null,
      }
    } catch (error) {
      lastError = error
      if (!isRetryableParseError(error) || attempt === maxAttempts) break
      await wait(Math.min(500 * 2 ** (attempt - 1), 8_000))
    }
  }

  // 积分不足/余额相关错误直接展示后端的中文提示，不包成“解析失败”混淆原因
  if (lastError instanceof ApiError && lastError.status === 402) throw lastError
  const reason = lastError instanceof Error ? lastError.message : '未知错误'
  throw new ApiError(
    `${isVideo ? '视频' : '附件'}「${file.name}」解析失败：${reason}。请稍后重试或重新上传`,
    'PARSE_FAILED',
    lastError instanceof ApiError ? lastError.status : undefined,
  )
}

export async function getHealth(): Promise<HealthResponse> {
  // 健康检查需要快速失败，缩短超时并配合 GET 自动重试
  const { data } = await http.get<RawObject>('/health', { timeout: 8_000 })
  return normalizeHealth(data)
}

/** 上报回答反馈：好评建议回流为生成正例，点踩回流为负例；返回是否真正落库 */
export async function submitFeedback(payload: {
  request_id?: string
  question?: string
  report?: string
  rating: 'good' | 'bad'
  reason?: string
}): Promise<boolean> {
  try {
    const { data } = await http.post<{ ok?: boolean }>('/feedback', payload, { timeout: 10_000 })
    return Boolean(data?.ok)
  } catch {
    return false
  }
}

/** 撤回答反馈：取消点赞/点踩时同步删掉服务端评分（失败静默） */
export function cancelFeedback(requestId: string): Promise<void> {
  const key = (requestId || '').trim()
  if (!key) return Promise.resolve()
  return http
    .delete(`/feedback/request/${encodeURIComponent(key)}`, { timeout: 10_000 })
    .then(() => undefined)
    .catch(() => undefined)
}


/* ---------- 建议级采纳与执行闭环（M02） ---------- */

export interface SuggestionActionPayload {
  /** 稳定建议标识（缺省由后端按「标签+问题」哈希生成） */
  suggestion_id?: string
  request_id?: string
  question?: string
  label?: string
  suggestion_text?: string
  origin?: 'chat' | 'dashboard'
  status?: 'adopted' | 'ignored' | 'tracked'
  target_object?: string
  metric?: string
  date_start?: string
  date_end?: string
  revisit_days?: number
}

export interface SuggestionActionItem {
  suggestion_id: string
  request_id: string
  owner_id: string
  question: string
  label: string
  suggestion_text: string
  origin: 'chat' | 'dashboard' | string
  status: 'adopted' | 'ignored' | 'tracked' | string
  adopter: string
  adopted_at: string
  target_object: string
  metric: string
  metric_before: string
  date_start: string
  date_end: string
  revisit_days: number
  revisit_at: string
  revisit_done: string
  metric_after: string
  revisit_summary: string
}

/** 记录建议动作：每条建议独立采纳 / 忽略 / 设为跟踪任务（3/7 天回访） */
export async function submitSuggestionAction(
  payload: SuggestionActionPayload,
): Promise<SuggestionActionItem> {
  const { data } = await http.post<{ item: SuggestionActionItem }>('/suggestion-actions', payload, {
    timeout: 15_000,
  })
  return data.item
}

/** 建议动作明细：反馈页按建议维度展示（scope=all 仅管理员） */
export async function getSuggestionActions(
  limit = 100,
  scope: 'mine' | 'all' = 'mine',
): Promise<SuggestionActionItem[]> {
  const { data } = await http.get<{ items: SuggestionActionItem[] }>('/suggestion-actions', {
    params: { limit, scope },
    timeout: 15_000,
  })
  return Array.isArray(data.items) ? data.items : []
}

export async function getFeedbackRecords(params: {
  rating?: '' | 'good' | 'bad'
  q?: string
  limit?: number
  offset?: number
} = {}): Promise<FeedbackRecordsResponse> {
  const { data } = await http.get<FeedbackRecordsResponse>('/feedback/records', {
    params: {
      rating: params.rating || undefined,
      q: params.q?.trim() || undefined,
      limit: params.limit ?? 20,
      offset: params.offset ?? 0,
    },
  })
  return data
}

/** 回答质量看板：点踩原因分布 + 耗时/降级/缓存命中聚合 */
/** 管理员运营看板：按用户/模型聚合积分消耗、Token、活跃会话与点踩率 */
export async function getAdminOpsOverview(days = 7): Promise<AdminOpsOverview> {
  const { data } = await http.get<AdminOpsOverview>('/admin/ops/overview', {
    params: { days },
  })
  return data
}

/** 管理员：数据库备份概览、上次校验与恢复演练记录 */
export async function getBackupStatus(): Promise<BackupStatus> {
  const { data } = await http.get<BackupStatus>('/admin/backup/status')
  return data
}

/** 管理员：只读校验备份文件（不传文件名则校验最新一份） */
export async function verifyBackupFile(filename = ''): Promise<BackupVerifyResult> {
  const { data } = await http.post<BackupVerifyResult>(
    '/admin/backup/verify',
    { filename },
    { timeout: 60_000 },
  )
  return data
}

/** 管理员：登记一次恢复演练结果 */
export async function createRestoreDrill(payload: RestoreDrillPayload): Promise<RestoreDrillRecord> {
  const { data } = await http.post<{ item: RestoreDrillRecord }>('/admin/backup/drills', payload)
  return data.item
}

export async function getAnswerQuality(days = 7): Promise<AnswerQualityReport> {
  const { data } = await http.get<AnswerQualityReport>('/feedback/quality', {
    params: { days },
  })
  return data
}

/** 按追踪码查某一轮回答的节点耗时明细 */
export async function getTraceDetail(requestId: string): Promise<TraceDetail> {
  const { data } = await http.get<TraceDetail>(
    `/feedback/trace/${encodeURIComponent(requestId)}`,
  )
  return data
}

/** 点踩反馈回流评测集：按问题与原因给出默认断言（管理员） */
export async function getEvalCaseSuggestion(
  question: string,
  reason = '',
): Promise<EvalCaseSuggestion> {
  const { data } = await http.get<EvalCaseSuggestion>('/eval/cases/suggestion', {
    params: { question, reason },
  })
  return data
}

/** 点踩反馈回流评测集：保存为 eval_case（相同问题去重更新） */
export async function saveEvalCaseFromFeedback(payload: EvalCaseInput): Promise<{
  ok: boolean
  case: EvalCaseSaved
  created: boolean
  updated: boolean
}> {
  const { data } = await http.post('/eval/cases/from-feedback', payload)
  return data
}

/** 列出评测用例（管理员） */
export async function listEvalCases(limit = 200): Promise<{ items: EvalCaseSaved[]; total: number }> {
  const { data } = await http.get('/eval/cases', { params: { limit } })
  return data
}

/** 编辑评测用例（管理员） */
export async function updateEvalCase(
  caseId: number,
  payload: EvalCaseInput,
): Promise<{ ok: boolean; case: EvalCaseSaved }> {
  const { data } = await http.put(`/eval/cases/${caseId}`, payload)
  return data
}

/** 删除评测用例（管理员） */
export async function deleteEvalCase(caseId: number): Promise<number> {
  const { data } = await http.delete(`/eval/cases/${caseId}`)
  return Number(data.case_id ?? caseId)
}

/** 记录一次追问推荐点击（失败不影响主流程） */
export async function trackFollowupClick(payload: {
  request_id: string
  question: string
  label: string
  index: number
  total: number
}): Promise<void> {
  try {
    await http.post('/followups/click', payload)
  } catch {
    // 埋点失败静默忽略，不打断用户提问
  }
}

export async function updateFeedbackRecord(
  recordId: number,
  patch: { advice_quality?: string; adopted?: string; outcome?: string },
): Promise<FeedbackStats> {
  const { data } = await http.patch<{ ok: boolean; id: number } & FeedbackStats>(
    `/feedback/records/${recordId}`,
    patch,
  )
  return data
}

export async function deleteFeedbackRecord(recordId: number): Promise<number> {
  const { data } = await http.delete<{ ok: boolean; id: number }>(`/feedback/records/${recordId}`)
  return data.id
}

export async function clearFeedbackRecords(rating: 'good' | 'bad'): Promise<number> {
  const { data } = await http.delete<{ ok: boolean; deleted: number }>('/feedback/records', {
    params: { rating },
  })
  return data.deleted
}

export async function getExamples(): Promise<ExampleResponse> {
  const { data } = await http.get<ExampleResponse>('/examples')
  return data
}

const MODEL_CAPABILITY_KEYS: ModelCapability[] = ['text', 'vision', 'video']

function normalizeModelCapabilities(raw: unknown): ModelCapability[] {
  const values = Array.isArray(raw)
    ? raw.map((item) => String(item ?? '').trim().toLowerCase())
    : []
  const picked = new Set(
    values.filter((item): item is ModelCapability =>
      MODEL_CAPABILITY_KEYS.includes(item as ModelCapability),
    ),
  )
  if (!picked.size) picked.add('text')
  if (picked.has('video')) picked.add('vision')
  return MODEL_CAPABILITY_KEYS.filter((key) => picked.has(key))
}

function normalizeProfiles(raw: unknown): ModelProfile[] {
  if (!Array.isArray(raw)) return []
  return raw
    .filter((item): item is Record<string, unknown> => !!item && typeof item === 'object')
    .map((item) => ({
      name: String(item.name ?? ''),
      base_url: String(item.base_url ?? ''),
      model: String(item.model ?? ''),
      timeout_sec: Number(item.timeout_sec ?? 60),
      context_window: Number(item.context_window ?? 128000),
      credit_weight: Number(item.credit_weight ?? 1),
      capabilities: normalizeModelCapabilities(item.capabilities),
      api_key_masked: String(item.api_key_masked ?? ''),
      configured: Boolean(item.configured),
    }))
}

function normalizeSettings(raw: RawObject): SettingsResponse {
  return {
    llm_base_url: String(raw.llm_base_url ?? ''),
    llm_model: String(raw.llm_model ?? ''),
    llm_timeout_sec: Number(raw.llm_timeout_sec ?? 60),
    llm_api_key_masked: String(raw.llm_api_key_masked ?? ''),
    llm_configured: Boolean(raw.llm_configured),
    llm_models: normalizeProfiles(raw.llm_models),
    llm_active_model: String(raw.llm_active_model ?? ''),
    llm_vision_profile: String(raw.llm_vision_profile ?? ''),
    llm_video_profile: String(raw.llm_video_profile ?? ''),
    llm_web_profile: String(raw.llm_web_profile ?? ''),
    llm_fallback_profile: String(raw.llm_fallback_profile ?? ''),
    llm_context_window: Number(raw.llm_context_window ?? 128000),
    web_search_enabled: raw.web_search_enabled === undefined ? true : Boolean(raw.web_search_enabled),
    web_search_provider: String(raw.web_search_provider ?? 'bocha'),
    web_search_api_key_masked: String(raw.web_search_api_key_masked ?? ''),
    web_search_keys_masked:
      raw.web_search_keys_masked && typeof raw.web_search_keys_masked === 'object'
        ? (raw.web_search_keys_masked as Record<string, string>)
        : {},
    web_search_configured: Boolean(raw.web_search_configured),
    web_search_max_results: Number(raw.web_search_max_results ?? 8),
    web_search_recency: String(raw.web_search_recency ?? 'oneMonth'),
    web_search_doubao_model: String(raw.web_search_doubao_model ?? ''),
    vision_model: String(raw.vision_model ?? ''),
    vision_configured: Boolean(raw.vision_configured),
    video_model: String(raw.video_model ?? ''),
    video_configured: Boolean(raw.video_configured),
    sql_timeout_sec: Number(raw.sql_timeout_sec ?? 10),
    sql_max_rows: Number(raw.sql_max_rows ?? 500),
    mysql_host: String(raw.mysql_host ?? ''),
    mysql_port: Number(raw.mysql_port ?? 3306),
    mysql_db: String(raw.mysql_db ?? ''),
    notify_webhook_masked: String(raw.notify_webhook_masked ?? ''),
    notify_webhook_configured: Boolean(raw.notify_webhook_configured),
    notify_webhook_enabled: raw.notify_webhook_enabled === undefined ? true : Boolean(raw.notify_webhook_enabled),
    notify_webhook_platform: String(raw.notify_webhook_platform ?? ''),
    oceanengine_base_url: String(raw.oceanengine_base_url ?? ''),
    oceanengine_access_token_masked: String(raw.oceanengine_access_token_masked ?? ''),
    oceanengine_access_token_configured: Boolean(raw.oceanengine_access_token_configured),
    oceanengine_advertiser_id: String(raw.oceanengine_advertiser_id ?? ''),
    oceanengine_timeout_sec: Number(raw.oceanengine_timeout_sec ?? 30),
    bilibili_base_url: String(raw.bilibili_base_url ?? 'https://cm.bilibili.com'),
    bilibili_client_id: String(raw.bilibili_client_id ?? ''),
    bilibili_client_secret_masked: String(raw.bilibili_client_secret_masked ?? ''),
    bilibili_client_secret_configured: Boolean(raw.bilibili_client_secret_configured),
    bilibili_redirect_uri: String(raw.bilibili_redirect_uri ?? ''),
    bilibili_access_token_masked: String(raw.bilibili_access_token_masked ?? ''),
    bilibili_access_token_configured: Boolean(raw.bilibili_access_token_configured),
    bilibili_refresh_token_masked: String(raw.bilibili_refresh_token_masked ?? ''),
    bilibili_refresh_token_configured: Boolean(raw.bilibili_refresh_token_configured),
    bilibili_token_expires_at: String(raw.bilibili_token_expires_at ?? ''),
    bilibili_refresh_expires_at: String(raw.bilibili_refresh_expires_at ?? ''),
    bilibili_account_ids: String(raw.bilibili_account_ids ?? ''),
    bilibili_subject_type: String(raw.bilibili_subject_type ?? ''),
    bilibili_subject_id: String(raw.bilibili_subject_id ?? ''),
    bilibili_scope: String(raw.bilibili_scope ?? ''),
    bilibili_timeout_sec: Number(raw.bilibili_timeout_sec ?? 30),
    im_bot_enabled: Boolean(raw.im_bot_enabled),
    im_bot_verify_token_masked: String(raw.im_bot_verify_token_masked ?? ''),
    im_bot_verify_token_configured: Boolean(raw.im_bot_verify_token_configured),
    im_bot_reply_webhook_masked: String(raw.im_bot_reply_webhook_masked ?? ''),
    im_bot_reply_webhook_configured: Boolean(raw.im_bot_reply_webhook_configured),
    im_bot_allowed_users: String(raw.im_bot_allowed_users ?? ''),
    im_bot_account_username: String(raw.im_bot_account_username ?? ''),
    source: raw.source === 'browser' ? 'browser' : 'backend',
  }
}

export async function getSettings(): Promise<SettingsResponse> {
  const { data } = await http.get<RawObject>('/settings')
  return normalizeSettings(data)
}

export async function updateSettings(payload: SettingsUpdate): Promise<SettingsResponse> {
  const { data } = await http.put<RawObject>('/settings', payload)
  return normalizeSettings(data)
}

/** 填写模型 API Key 后立即保存（只更新该配置的密钥，不依赖整页保存） */
export async function saveModelApiKey(payload: {
  name: string
  api_key: string
}): Promise<{ ok: boolean; name: string; api_key_masked: string; configured: boolean }> {
  const { data } = await http.post<RawObject>('/settings/model-key', payload)
  return {
    ok: Boolean(data.ok),
    name: String(data.name ?? payload.name),
    api_key_masked: String(data.api_key_masked ?? ''),
    configured: Boolean(data.configured),
  }
}

/** 填写联网搜索 API Key 后立即保存到对应搜索源 */
export async function saveWebSearchApiKey(payload: {
  provider: string
  api_key: string
}): Promise<{ ok: boolean; provider: string; api_key_masked: string; configured: boolean }> {
  const { data } = await http.post<RawObject>('/settings/web-search-key', payload)
  return {
    ok: Boolean(data.ok),
    provider: String(data.provider ?? payload.provider),
    api_key_masked: String(data.api_key_masked ?? ''),
    configured: Boolean(data.configured),
  }
}

export async function testSettings(
  payload: SettingsTestRequest = {},
): Promise<SettingsTestResult> {
  const { data } = await http.post<RawObject>('/settings/test', payload)
  return {
    ok: Boolean(data.ok),
    latency_ms: Number(data.latency_ms ?? 0),
    model: String(data.model ?? ''),
    error: String(data.error ?? ''),
  }
}

/** 用指定或已保存的 Key 试跑一次联网检索，验证可用性。 */
export async function testWebSearchApi(payload: {
  provider?: string
  api_key?: string
  max_results?: number
  recency?: string
  model?: string
}): Promise<{ ok: boolean; count: number; error: string }> {
  const { data } = await http.post<RawObject>('/settings/web-search/test', payload)
  return {
    ok: Boolean(data.ok),
    count: Number(data.count ?? 0),
    error: String(data.error ?? ''),
  }
}

/** 测试通知外发 webhook：同步发一条测试消息，失败原因直接返回。 */
export async function testNotifyWebhook(payload: {
  url?: string
}): Promise<{ ok: boolean; platform: string; message: string }> {
  const { data } = await http.post<RawObject>('/settings/notify/test', payload)
  return {
    ok: Boolean(data.ok),
    platform: String(data.platform ?? ''),
    message: String(data.message ?? ''),
  }
}

export async function listSettingsModels(payload: ModelListRequest): Promise<ModelListResult> {
  const { data } = await http.post<RawObject>('/settings/models', payload)
  const models = Array.isArray(data.models) ? data.models.map((item) => String(item)) : []
  const capabilities: Record<string, ModelCapability[]> = {}
  if (data.capabilities && typeof data.capabilities === 'object') {
    for (const [name, raw] of Object.entries(
      data.capabilities as Record<string, unknown>,
    )) {
      const values = Array.isArray(raw)
        ? raw.map((item) => String(item ?? '').trim().toLowerCase())
        : []
      const picked = new Set(
        values.filter((item): item is ModelCapability =>
          MODEL_CAPABILITY_KEYS.includes(item as ModelCapability),
        ),
      )
      if (!picked.size) continue
      if (picked.has('video')) picked.add('vision')
      capabilities[name] = MODEL_CAPABILITY_KEYS.filter((key) => picked.has(key))
    }
  }
  return {
    ok: Boolean(data.ok),
    models,
    capabilities,
    error: String(data.error ?? ''),
  }
}

export async function testDbConnection(): Promise<DbTestResult> {
  const { data } = await http.post<RawObject>('/settings/test-db')
  return {
    ok: Boolean(data.ok),
    latency_ms: Number(data.latency_ms ?? 0),
    message: String(data.message ?? ''),
  }
}

/* ---------- MCP 外部工具 ---------- */

function normalizeMcpServer(raw: RawObject): McpServerProfile {
  const strMap = (value: unknown): Record<string, string> => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>).map(([key, item]) => [key, String(item ?? '')]),
    )
  }
  return {
    name: String(raw.name ?? ''),
    transport: raw.transport === 'http' ? 'http' : 'stdio',
    command: String(raw.command ?? ''),
    args: Array.isArray(raw.args) ? (raw.args as unknown[]).map(String) : [],
    env: strMap(raw.env),
    url: String(raw.url ?? ''),
    headers: strMap(raw.headers),
    enabled: raw.enabled !== false,
    timeout_sec: Number(raw.timeout_sec ?? 30),
    allowed_tools: Array.isArray(raw.allowed_tools)
      ? (raw.allowed_tools as unknown[]).map(String)
      : [],
  }
}

function normalizeMcpBuiltinTool(tool: RawObject): McpBuiltinTool {
  return {
    name: String(tool.name ?? ''),
    description: String(tool.description ?? ''),
    category: String(tool.category ?? 'other'),
    category_label: String(tool.category_label ?? '其他'),
    enabled: tool.enabled !== false,
  }
}

export async function getMcpGatewayCatalog(): Promise<McpBuiltinTool[]> {
  const { data } = await http.get<RawObject>('/mcp/gateway/catalog')
  const tools = Array.isArray(data.tools) ? (data.tools as RawObject[]) : []
  return tools.map(normalizeMcpBuiltinTool)
}

/** 设置页工具管理：读取全部内置工具（含停用状态） */
export async function getMcpGatewayTools(): Promise<McpBuiltinTool[]> {
  const { data } = await http.get<RawObject>('/mcp/gateway/tools')
  const tools = Array.isArray(data.tools) ? (data.tools as RawObject[]) : []
  return tools.map(normalizeMcpBuiltinTool)
}

/** 设置页工具管理：保存停用工具清单，返回更新后的完整目录 */
export async function updateMcpGatewayTools(
  disabledTools: string[],
): Promise<McpBuiltinTool[]> {
  const { data } = await http.put<RawObject>('/mcp/gateway/tools', {
    disabled_tools: disabledTools,
  })
  const tools = Array.isArray(data.tools) ? (data.tools as RawObject[]) : []
  return tools.map(normalizeMcpBuiltinTool)
}

export async function getMcpServers(): Promise<McpServersResponse> {
  const { data } = await http.get<RawObject>('/mcp/servers')
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return { items: items.map(normalizeMcpServer) }
}

export async function updateMcpServers(servers: McpServerProfile[]): Promise<McpServersResponse> {
  const { data } = await http.put<RawObject>('/mcp/servers', { servers })
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return { items: items.map(normalizeMcpServer) }
}

export async function testMcpServer(name: string): Promise<McpTestResult> {
  // stdio 场景 npx 首次下载可能较慢，放宽超时
  const { data } = await http.post<RawObject>(
    `/mcp/servers/${encodeURIComponent(name)}/test`,
    undefined,
    { timeout: 120_000 },
  )
  const tools = Array.isArray(data.tools) ? (data.tools as RawObject[]) : []
  return {
    ok: Boolean(data.ok),
    latency_ms: Number(data.latency_ms ?? 0),
    tools: tools.map((tool) => ({
      name: String(tool.name ?? ''),
      description: String(tool.description ?? ''),
      params: Array.isArray(tool.params)
        ? (tool.params as RawObject[]).map((param) => ({
            name: String(param.name ?? ''),
            type: String(param.type ?? 'string'),
            description: String(param.description ?? ''),
            required: Boolean(param.required),
          }))
        : [],
    })),
    error: String(data.error ?? ''),
  }
}

function asArray<T>(value: unknown): T[] {
  return Array.isArray(value) ? (value as T[]) : []
}

/** 计划级预算建议（只读）：降/观察/稳/加四档 + 理由，人工在投放平台执行 */
export async function getBudgetSuggestions(days = 7): Promise<BudgetSuggestions> {
  const { data } = await http.get<RawObject>('/budget/suggestions', { params: { days } })
  return {
    ok: data.ok !== false,
    days: Number(data.days ?? days),
    date_start: String(data.date_start ?? ''),
    date_end: String(data.date_end ?? ''),
    roi_floor: Number(data.roi_floor ?? 1.2),
    cpl_threshold: Number(data.cpl_threshold ?? 120),
    summary: (data.summary as Record<string, number>) ?? {},
    items: asArray<BudgetSuggestion>(data.items),
    note: String(data.note ?? ''),
  }
}

export async function getDashboardSummary(
  days: number,
  startDate?: string,
  endDate?: string,
): Promise<DashboardSummary> {
  const params: Record<string, string | number> = { days }
  if (startDate && endDate) {
    params.start_date = startDate
    params.end_date = endDate
  }
  const { data } = await http.get<RawObject>('/dashboard/summary', { params })
  return {
    ok: data.ok !== false,
    days: Number(data.days ?? days),
    start_date: String(data.start_date ?? ''),
    end_date: String(data.end_date ?? ''),
    generated_at: String(data.generated_at ?? ''),
    kpis: asArray(data.kpis),
    trend: asArray(data.trend),
    channels: asArray(data.channels),
    plans: asArray(data.plans),
    anomalies: asArray(data.anomalies),
    targets: asArray<TargetEvaluation>(data.targets),
  }
}

/* ---------- 投放目标 / 预算与达成率 ---------- */

export async function getTargetsOverview(): Promise<TargetsOverview> {
  const { data } = await http.get<RawObject>('/targets')
  return {
    targets: asArray<TargetItem>(data.targets),
    metrics: asArray(data.metrics),
    ops: asArray(data.ops),
    scopes: asArray(data.scopes),
    periods: asArray(data.periods),
    channels: asArray(data.channels),
  }
}

/** 投放计划（M08）：目标配置用对象选择器，显示计划名 / 渠道 / 状态 */
export interface PlanOption {
  plan_id: number
  plan_name: string
  channel: string
  channel_label: string
  status: string
  status_label: string
  budget: number
  start_date: string
  end_date: string
}

export async function searchPlans(q = '', limit = 20): Promise<PlanOption[]> {
  const { data } = await http.get<{ items?: PlanOption[] }>('/targets/plans/search', {
    params: { q, limit },
    timeout: 10_000,
  })
  return Array.isArray(data.items) ? data.items : []
}

export async function createTarget(payload: TargetPayload): Promise<TargetItem> {
  const { data } = await http.post<RawObject>('/targets', payload)
  return data as unknown as TargetItem
}

export async function updateTarget(targetId: string, payload: TargetPayload): Promise<TargetItem> {
  const { data } = await http.put<RawObject>(`/targets/${encodeURIComponent(targetId)}`, payload)
  return data as unknown as TargetItem
}

export async function deleteTarget(targetId: string): Promise<void> {
  await http.delete(`/targets/${encodeURIComponent(targetId)}`)
}

export async function getTargetTrend(
  targetId: string,
  refDate?: string,
): Promise<TargetTrend> {
  const params: RawObject = {}
  if (refDate) params.ref_date = refDate
  const { data } = await http.get<RawObject>(`/targets/${encodeURIComponent(targetId)}/trend`, {
    params,
  })
  const points = Array.isArray(data.points) ? (data.points as RawObject[]) : []
  const rawProjection =
    data.projection && typeof data.projection === 'object' ? (data.projection as RawObject) : null
  return {
    id: String(data.id ?? targetId),
    name: String(data.name ?? ''),
    metric: String(data.metric ?? ''),
    metric_label: String(data.metric_label ?? ''),
    unit: String(data.unit ?? ''),
    op: String(data.op ?? ''),
    target_value: Number(data.target_value ?? 0),
    target_text: String(data.target_text ?? ''),
    period_type: String(data.period_type ?? ''),
    period_label: String(data.period_label ?? ''),
    period_start: String(data.period_start ?? ''),
    period_end: String(data.period_end ?? ''),
    scope_type: String(data.scope_type ?? 'all'),
    scope_value: String(data.scope_value ?? ''),
    scope_label: String(data.scope_label ?? ''),
    points: points.map((item) => ({
      date: String(item.date ?? ''),
      actual: Number(item.actual ?? 0),
      actual_text: String(item.actual_text ?? ''),
      pct: item.pct === null || item.pct === undefined ? null : Number(item.pct),
      achieved: Boolean(item.achieved),
    })),
    projection: rawProjection
      ? {
          days_total: Number(rawProjection.days_total ?? 0),
          days_elapsed: Number(rawProjection.days_elapsed ?? 0),
          days_left: Number(rawProjection.days_left ?? 0),
          value: Number(rawProjection.value ?? 0),
          value_text: String(rawProjection.value_text ?? ''),
          pct:
            rawProjection.pct === null || rawProjection.pct === undefined
              ? null
              : Number(rawProjection.pct),
          will_achieve: Boolean(rawProjection.will_achieve),
          finished: Boolean(rawProjection.finished),
          text: String(rawProjection.text ?? ''),
        }
      : null,
  }
}

/* ---------- 定时投放简报（日报 / 周报） ---------- */

function normalizeDigestResult(raw: unknown): DigestResult | null {
  if (!raw || typeof raw !== 'object') return null
  const value = raw as RawObject
  return {
    ok: Boolean(value.ok),
    title: String(value.title ?? ''),
    detail: String(value.detail ?? ''),
    frequency: value.frequency ? String(value.frequency) : undefined,
    frequency_label: value.frequency_label ? String(value.frequency_label) : undefined,
    start_date: value.start_date ? String(value.start_date) : undefined,
    end_date: value.end_date ? String(value.end_date) : undefined,
    sent_at: value.sent_at ? String(value.sent_at) : undefined,
    notified_count:
      value.notified_count === undefined ? undefined : Number(value.notified_count),
    generated_at: value.generated_at ? String(value.generated_at) : undefined,
  }
}

export async function getDigestOverview(): Promise<DigestOverview> {
  const { data } = await http.get<RawObject>('/reports/digest/subscription')
  const sub = (data.subscription ?? {}) as RawObject
  return {
    subscription: {
      enabled: Boolean(sub.enabled),
      frequency: String(sub.frequency ?? 'daily'),
      time: String(sub.time ?? '09:00'),
      weekday: Number(sub.weekday ?? 0),
    },
    frequencies: asArray(data.frequencies),
    weekdays: asArray(data.weekdays),
    last_result: normalizeDigestResult(data.last_result),
    last_sent_date: String(data.last_sent_date ?? ''),
    history: asArray(data.history),
  }
}

export async function saveDigestSubscription(
  payload: DigestSubscriptionPayload,
): Promise<DigestOverview> {
  const { data } = await http.put<RawObject>('/reports/digest/subscription', payload)
  const sub = (data.subscription ?? {}) as RawObject
  return {
    subscription: {
      enabled: Boolean(sub.enabled),
      frequency: String(sub.frequency ?? payload.frequency),
      time: String(sub.time ?? payload.time),
      weekday: Number(sub.weekday ?? payload.weekday),
    },
    frequencies: asArray(data.frequencies),
    weekdays: asArray(data.weekdays),
    last_result: normalizeDigestResult(data.last_result),
    last_sent_date: String(data.last_sent_date ?? ''),
    history: asArray(data.history),
  }
}

export async function previewDigest(frequency = ''): Promise<DigestResult> {
  const params: RawObject = {}
  if (frequency) params.frequency = frequency
  const { data } = await http.post<RawObject>('/reports/digest/preview', null, { params })
  return normalizeDigestResult(data) ?? { ok: false, title: '', detail: '' }
}

export async function sendDigestNow(): Promise<DigestResult> {
  const { data } = await http.post<RawObject>('/reports/digest/send')
  return normalizeDigestResult(data) ?? { ok: false, title: '', detail: '' }
}

/* ---------- 业务指标主动巡检 ---------- */

function normalizeAlertLastResult(raw: unknown): MetricAlertLastResult | null {
  if (!raw || typeof raw !== 'object') return null
  const value = raw as RawObject
  return {
    checked_at: String(value.checked_at ?? ''),
    today: value.today ? String(value.today) : undefined,
    data_date: String(value.data_date ?? ''),
    breaches: asArray(value.breaches),
    notified: Number(value.notified ?? 0),
    new_count: value.new_count === undefined ? undefined : Number(value.new_count),
    rule_count: value.rule_count === undefined ? undefined : Number(value.rule_count),
    error: value.error ? String(value.error) : undefined,
    skipped: value.skipped === undefined ? undefined : Boolean(value.skipped),
  }
}

function normalizeMetricAlerts(raw: RawObject): MetricAlertsOverview {
  return {
    rules: asArray<MetricAlertRule>(raw.rules),
    last_result: normalizeAlertLastResult(raw.last_result),
    history: asArray(raw.history),
    metrics: asArray(raw.metrics),
    ops: asArray(raw.ops),
    scopes: asArray(raw.scopes),
    channels: asArray(raw.channels),
  }
}

export async function getMetricAlerts(): Promise<MetricAlertsOverview> {
  const { data } = await http.get<RawObject>('/alerts/rules')
  return normalizeMetricAlerts(data)
}

export async function createMetricAlert(payload: MetricAlertPayload): Promise<MetricAlertRule> {
  const { data } = await http.post<RawObject>('/alerts/rules', payload)
  return data as unknown as MetricAlertRule
}

export async function updateMetricAlert(
  ruleId: string,
  payload: MetricAlertPayload,
): Promise<MetricAlertRule> {
  const { data } = await http.put<RawObject>(`/alerts/rules/${encodeURIComponent(ruleId)}`, payload)
  return data as unknown as MetricAlertRule
}

export async function deleteMetricAlert(ruleId: string): Promise<void> {
  await http.delete(`/alerts/rules/${encodeURIComponent(ruleId)}`)
}

export async function runMetricAlerts(): Promise<MetricAlertLastResult> {
  const { data } = await http.post<RawObject>('/alerts/run')
  const result = normalizeAlertLastResult(data)
  if (!result) throw new Error('巡检返回格式不正确')
  return result
}

export async function getEvalSummary(): Promise<EvalSummary> {
  const { data } = await http.get<RawObject>('/eval/summary')
  return {
    ok: data.ok !== false,
    updated_at: String(data.updated_at ?? ''),
    report_md: String(data.report_md ?? ''),
    core_metrics: asArray(data.core_metrics),
    configs: asArray(data.configs),
    case_types: asArray(data.case_types),
    latest_run: (data.latest_run as EvalSummary['latest_run']) ?? null,
    cases: asArray(data.cases),
  }
}

function normalizeSkill(raw: RawObject): SkillItem {
  return {
    name: String(raw.name ?? ''),
    title: String(raw.title ?? ''),
    description: String(raw.description ?? ''),
    keywords: Array.isArray(raw.keywords) ? (raw.keywords as string[]) : [],
    priority: Number(raw.priority ?? 0),
    enabled: raw.enabled !== false,
    guidance: String(raw.guidance ?? ''),
    source: String(raw.source ?? ''),
    auto: Boolean(raw.auto),
  }
}

function skillList(raw: RawObject): SkillListResponse {
  const items = Array.isArray(raw.items) ? (raw.items as RawObject[]) : []
  return { items: items.map(normalizeSkill) }
}

export async function getSkills(): Promise<SkillListResponse> {
  const { data } = await http.get<RawObject>('/skills')
  return skillList(data)
}

export async function getKnowledge(): Promise<{ items: KnowledgeItem[] }> {
  const { data } = await http.get<RawObject>('/knowledge')
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return {
    items: items.map((item) => ({
      name: String(item.name ?? ''),
      title: String(item.title ?? item.name ?? ''),
      keywords: Array.isArray(item.keywords) ? item.keywords.map(String) : [],
      summary: String(item.summary ?? ''),
      auto: Boolean(item.auto),
      enabled: item.enabled === undefined ? true : Boolean(item.enabled),
    })),
  }
}

export async function getPendingKnowledge(): Promise<{ items: PendingKnowledgeItem[] }> {
  const { data } = await http.get<RawObject>('/knowledge/pending')
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return {
    items: items.map((item) => ({
      name: String(item.name ?? ''),
      title: String(item.title ?? item.name ?? ''),
      keywords: Array.isArray(item.keywords) ? item.keywords.map(String) : [],
      summary: String(item.summary ?? ''),
      auto: Boolean(item.auto),
      body: String(item.body ?? ''),
      created_at: String(item.created_at ?? ''),
      sources: Array.isArray(item.sources) ? item.sources.map(String) : [],
    })),
  }
}

export async function approvePendingKnowledge(name: string): Promise<void> {
  await http.post(`/knowledge/pending/${encodeURIComponent(name)}/approve`)
}

export async function rejectPendingKnowledge(name: string): Promise<void> {
  await http.delete(`/knowledge/pending/${encodeURIComponent(name)}`)
}

export async function deleteAutoKnowledge(name: string): Promise<void> {
  await http.delete(`/knowledge/${encodeURIComponent(name)}`)
}

/** 启用 / 停用自动知识（M11）：停用后保留在库中但不参与回答引用 */
export async function setKnowledgeEnabled(name: string, enabled: boolean): Promise<void> {
  await http.put(`/knowledge/${encodeURIComponent(name)}/enabled`, { enabled })
}

/** AI 整合预览：调用大模型生成自动知识的去重合并方案（不改动知识库，模型耗时较长单独放宽超时） */
export async function previewKnowledgeConsolidation(): Promise<KnowledgeConsolidatePlan> {
  const { data } = await http.post<RawObject>('/knowledge/consolidate/preview', {}, { timeout: 180_000 })
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return {
    items: items.map((item) => ({
      name: String(item.name ?? ''),
      title: String(item.title ?? item.name ?? ''),
      keywords: Array.isArray(item.keywords) ? item.keywords.map(String) : [],
      body: String(item.body ?? ''),
      summary: String(item.summary ?? ''),
      source_names: Array.isArray(item.source_names) ? item.source_names.map(String) : [],
      from_titles: Array.isArray(item.from_titles) ? item.from_titles.map(String) : [],
      changed: Boolean(item.changed),
    })),
    before_count: Number(data.before_count ?? 0),
    after_count: Number(data.after_count ?? 0),
    merged_groups: Number(data.merged_groups ?? 0),
    removed_count: Number(data.removed_count ?? 0),
    updated_count: Number(data.updated_count ?? 0),
    unchanged_count: Number(data.unchanged_count ?? 0),
    changed: Boolean(data.changed),
    model: String(data.model ?? ''),
  }
}

/** 应用 AI 整合方案：改写合并后的自动知识并删除被合并的冗余条目（后端先备份原文件） */
export async function applyKnowledgeConsolidation(
  items: Pick<KnowledgeConsolidateItem, 'name' | 'title' | 'keywords' | 'body' | 'source_names'>[],
): Promise<KnowledgeConsolidateResult> {
  const { data } = await http.post<RawObject>('/knowledge/consolidate/apply', { items }, { timeout: 60_000 })
  return {
    ok: Boolean(data.ok),
    before_count: Number(data.before_count ?? 0),
    after_count: Number(data.after_count ?? 0),
    removed: Array.isArray(data.removed) ? data.removed.map(String) : [],
    updated: Array.isArray(data.updated) ? data.updated.map(String) : [],
    unchanged: Array.isArray(data.unchanged) ? data.unchanged.map(String) : [],
    backup: String(data.backup ?? ''),
  }
}

function parseKnowledgeWebLearnStatus(data: RawObject): KnowledgeWebLearnStatus {
  return {
    weekly_limit: Number(data.weekly_limit ?? 1),
    monthly_limit: Number(data.monthly_limit ?? 3),
    weekly_used: Number(data.weekly_used ?? 0),
    monthly_used: Number(data.monthly_used ?? 0),
    weekly_remaining: Number(data.weekly_remaining ?? 0),
    monthly_remaining: Number(data.monthly_remaining ?? 0),
    can_learn: Boolean(data.can_learn),
    reason: String(data.reason ?? ''),
    next_available_at: String(data.next_available_at ?? ''),
    next_available_text: String(data.next_available_text ?? ''),
    ready: data.ready === undefined ? true : Boolean(data.ready),
    setup_hint: String(data.setup_hint ?? ''),
    online: Boolean(data.online),
    web_search_ready: Boolean(data.web_search_ready),
    running: Boolean(data.running),
    cancelling: Boolean(data.cancelling),
    limit_seconds: Number(data.limit_seconds ?? 3600),
    elapsed_seconds: Number(data.elapsed_seconds ?? 0),
    remaining_seconds: Number(data.remaining_seconds ?? 0),
    last_click_at: String(data.last_click_at ?? ''),
    last_result:
      data.last_result && typeof data.last_result === 'object'
        ? (data.last_result as KnowledgeWebLearnStatus['last_result'])
        : undefined,
  }
}

export async function getKnowledgeWebLearnStatus(): Promise<KnowledgeWebLearnStatus> {
  const { data } = await http.get<RawObject>('/knowledge/web-learn/status')
  return parseKnowledgeWebLearnStatus(data)
}

/** 切换 AI 学习的外部数据获取方式：true=联网检索，false=AI 自身推荐链接 */
export async function setKnowledgeWebLearnMode(online: boolean): Promise<KnowledgeWebLearnStatus> {
  const { data } = await http.post<RawObject>('/knowledge/web-learn/mode', { online })
  return parseKnowledgeWebLearnStatus(data)
}

/** 手动暂停正在执行的 AI 学习（点击时已消耗的次数不退回） */
export async function cancelKnowledgeWebLearn(): Promise<KnowledgeWebLearnCancelResult> {
  const { data } = await http.post<RawObject>('/knowledge/web-learn/cancel')
  const statusData =
    data.status && typeof data.status === 'object' ? (data.status as RawObject) : {}
  return {
    ok: Boolean(data.ok),
    message: String(data.message ?? ''),
    status: parseKnowledgeWebLearnStatus(statusData),
  }
}

/** 触发 AI 外部学习：按模式联网检索或推荐 GitHub/文章链接，读取正文后写入待审核区（单次最长 1 小时） */
export async function runKnowledgeWebLearn(): Promise<KnowledgeWebLearnResult> {
  const { data } = await http.post<RawObject>(
    '/knowledge/web-learn/run',
    {},
    { timeout: 3_700_000 },
  )
  const rawItems = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return {
    ok: Boolean(data.ok),
    learned: Number(data.learned ?? 0),
    items: rawItems.map((item) => ({
      name: String(item.name ?? ''),
      title: String(item.title ?? ''),
      summary: String(item.summary ?? ''),
    })),
    mode: String(data.mode ?? 'ai'),
    queries: Array.isArray(data.queries) ? data.queries.map(String) : [],
    links: Array.isArray(data.links) ? data.links.map(String) : [],
    sources_found: Number(data.sources_found ?? 0),
    pages_read: Number(data.pages_read ?? 0),
    message: String(data.message ?? ''),
    cancelled: Boolean(data.cancelled),
    cancelled_reason: String(data.cancelled_reason ?? ''),
    quota:
      data.quota && typeof data.quota === 'object'
        ? parseKnowledgeWebLearnStatus(data.quota as RawObject)
        : {
            weekly_limit: 1,
            monthly_limit: 3,
            weekly_used: 1,
            monthly_used: 1,
            weekly_remaining: 0,
            monthly_remaining: 0,
            can_learn: false,
            reason: '',
            next_available_at: '',
            next_available_text: '',
          },
  }
}

export async function updateSkill(
  name: string,
  payload: boolean | SkillEditPayload,
): Promise<SkillListResponse> {
  const body = typeof payload === 'boolean' ? { enabled: payload } : payload
  const { data } = await http.put<RawObject>(`/skills/${encodeURIComponent(name)}`, body)
  return skillList(data)
}

export async function createSkill(payload: SkillCreatePayload): Promise<SkillListResponse> {
  const { data } = await http.post<RawObject>('/skills', payload)
  return skillList(data)
}

export async function getSkillVersions(name: string): Promise<SkillVersionItem[]> {
  const { data } = await http.get<RawObject>(`/skills/${encodeURIComponent(name)}/versions`)
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return items.map((item) => ({
    version: String(item.version ?? ''),
    size: Number(item.size ?? 0),
    created_at: String(item.created_at ?? ''),
    preview: String(item.preview ?? ''),
  }))
}

export async function rollbackSkill(name: string, version: string): Promise<SkillListResponse> {
  const { data } = await http.post<RawObject>(
    `/skills/${encodeURIComponent(name)}/versions/${encodeURIComponent(version)}/restore`,
  )
  return skillList(data)
}

/** 待审核的自动学习技能（M11）：管理员审核通过后才参与路由 */
export async function getPendingSkills(): Promise<SkillListResponse> {
  const { data } = await http.get<RawObject>('/skills/pending')
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return { items: items as unknown as SkillListResponse['items'] }
}

export async function approvePendingSkill(dirName: string): Promise<SkillListResponse> {
  const { data } = await http.post<RawObject>(
    `/skills/pending/${encodeURIComponent(dirName)}/approve`,
  )
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return { items: items as unknown as SkillListResponse['items'] }
}

export async function rejectPendingSkill(dirName: string): Promise<void> {
  await http.delete(`/skills/pending/${encodeURIComponent(dirName)}`)
}

export async function reloadSkills(): Promise<SkillListResponse> {
  const { data } = await http.post<RawObject>('/skills/reload')
  return skillList(data)
}

function normalizeTrashedSkill(raw: RawObject): TrashedSkill {
  return { ...normalizeSkill(raw), deleted_at: String(raw.deleted_at ?? '') }
}

export async function getSkillTrash(): Promise<SkillTrashResponse> {
  const { data } = await http.get<RawObject>('/skills/trash')
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return { items: items.map(normalizeTrashedSkill) }
}

export async function trashSkill(name: string): Promise<SkillListResponse> {
  const { data } = await http.delete<RawObject>(`/skills/${encodeURIComponent(name)}`)
  return skillList(data)
}

export async function restoreSkill(name: string): Promise<SkillItem> {
  const { data } = await http.post<RawObject>(`/skills/trash/${encodeURIComponent(name)}/restore`)
  return normalizeSkill(data)
}

export async function purgeSkill(name: string): Promise<void> {
  await http.delete(`/skills/trash/${encodeURIComponent(name)}`)
}

export async function emptySkillTrash(): Promise<number> {
  const { data } = await http.delete<RawObject>('/skills/trash')
  return Number(data.removed ?? 0)
}

function normalizeTask(raw: RawObject): ScheduledTask {
  const id = String(raw.id ?? '')
  const rawScript = raw.script as RawObject | null | undefined
  const rawSync = raw.sync as RawObject | null | undefined
  const sync =
    rawSync && String(rawSync.source ?? '').trim()
      ? {
          source: String(rawSync.source ?? '').trim(),
          table_name: String(rawSync.table_name ?? '').trim(),
          display_name: String(rawSync.display_name ?? ''),
          lookback_days: Number(rawSync.lookback_days ?? 7) || 7,
        }
      : null
  return {
    id,
    code: String(raw.code ?? '') || '#-',
    seq: Number(raw.seq ?? 0) || undefined,
    name: String(raw.name ?? ''),
    question: String(raw.question ?? ''),
    frequency:
      raw.frequency === 'weekdays' ? 'weekdays' : raw.frequency === 'weekly' ? 'weekly' : 'daily',
    weekday: Number(raw.weekday ?? 0),
    time: String(raw.time ?? '09:00'),
    enabled: Boolean(raw.enabled),
    next_run_at: String(raw.next_run_at ?? ''),
    last_run_at: String(raw.last_run_at ?? ''),
    last_request_id: String(raw.last_request_id ?? ''),
    last_status: String(raw.last_status ?? ''),
    last_error: String(raw.last_error ?? ''),
    last_report: String(raw.last_report ?? ''),
    last_latency_ms: Number(raw.last_latency_ms ?? 0),
    last_execution: String(raw.last_execution ?? '') as ScheduledTask['last_execution'],
    execution_mode: (['script', 'sync', 'demo'] as const).includes(
      raw.execution_mode as 'script' | 'sync' | 'demo',
    )
      ? (raw.execution_mode as 'script' | 'sync' | 'demo')
      : 'smart',
    sync,
    sync_last_date: String(raw.sync_last_date ?? ''),
    // 归属账号（管理员视图区分任务属于哪个账号，M05）：后端 _task_payload 已返回
    owner_id: String(raw.owner_id ?? ''),
    owner_name: String(raw.owner_name ?? ''),
    script: rawScript
      ? {
          version: Number(rawScript.version ?? 2),
          language: 'python',
          code: String(rawScript.code ?? ''),
          file: String(rawScript.file ?? '') || undefined,
          date_rule: rawScript.date_rule === 'fixed' ? 'fixed' : 'question',
          date_start: String(rawScript.date_start ?? ''),
          date_end: String(rawScript.date_end ?? ''),
          columns: Array.isArray(rawScript.columns)
            ? (rawScript.columns as unknown[]).map(String)
            : [],
          source_question: String(rawScript.source_question ?? ''),
          created_at: String(rawScript.created_at ?? ''),
          validated_at: String(rawScript.validated_at ?? ''),
          sample_rows: Number(rawScript.sample_rows ?? 0),
          sample_report: String(rawScript.sample_report ?? ''),
        }
      : null,
    script_status: (raw.script_status === 'ready' || raw.script_status === 'failed'
      ? raw.script_status
      : '') as ScheduledTask['script_status'],
    script_error: String(raw.script_error ?? ''),
    // 后端对同名同频任务返回已有记录并标记 duplicate：前端据此提示「已存在」而不是再插一条
    duplicate: raw.duplicate === true,
  }
}

export async function getTasks(): Promise<TaskListResponse> {
  const { data } = await http.get<RawObject>('/tasks')
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return { items: items.map(normalizeTask) }
}

export async function createTask(payload: ScheduledTaskPayload): Promise<ScheduledTask> {
  const { data } = await http.post<RawObject>('/tasks', payload)
  return normalizeTask(data)
}

export async function updateTask(id: string, payload: ScheduledTaskPayload): Promise<ScheduledTask> {
  const { data } = await http.put<RawObject>(`/tasks/${id}`, payload)
  return normalizeTask(data)
}

export async function deleteTask(id: string): Promise<void> {
  await http.delete(`/tasks/${id}`)
}

export async function createTaskScript(id: string): Promise<ScheduledTask> {
  const { data } = await http.post<RawObject>(`/tasks/${id}/script`, undefined, {
    timeout: 180_000,
  })
  return normalizeTask(data)
}

export async function setTaskMode(
  id: string,
  mode: 'smart' | 'script' | 'sync' | 'demo',
): Promise<ScheduledTask> {
  const { data } = await http.put<RawObject>(`/tasks/${id}/mode`, { mode })
  return normalizeTask(data)
}

export async function runTask(
  id: string,
  options?: { date_start: string; date_end: string },
): Promise<ScheduledTask> {
  // 任务执行走完整 Agent 链路（P95 可达 50s+），与 /chat 一样放宽超时
  const { data } = await http.post<RawObject>(
    `/tasks/${id}/run`,
    options ?? undefined,
    { timeout: 180_000 },
  )
  return normalizeTask(data)
}

/** 让 AI 读取任务报错并执行安全修复（可能需要调用模型 + 校验脚本 + 重试任务）。 */
export async function fixTaskWithAi(id: string): Promise<TaskFixResult> {
  const { data } = await http.post<RawObject>(`/tasks/${id}/ai-fix`, undefined, {
    timeout: 240_000,
  })
  const rawTask = (data.task ?? {}) as RawObject
  return {
    fixed: Boolean(data.fixed),
    action: String(data.action ?? ''),
    diagnosis: String(data.diagnosis ?? ''),
    fix_summary: String(data.fix_summary ?? ''),
    suggestion: String(data.suggestion ?? ''),
    actions: Array.isArray(data.actions) ? (data.actions as unknown[]).map(String) : [],
    retried: Boolean(data.retried),
    ai_used: Boolean(data.ai_used),
    task: normalizeTask(rawTask),
  }
}

function normalizeTrashedTask(raw: RawObject): TrashedTask {
  return { ...normalizeTask(raw), deleted_at: String(raw.deleted_at ?? '') }
}

export async function getTaskTrash(): Promise<TaskTrashResponse> {
  const { data } = await http.get<RawObject>('/tasks/trash')
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return { items: items.map(normalizeTrashedTask) }
}

export async function restoreTask(id: string): Promise<ScheduledTask> {
  const { data } = await http.post<RawObject>(`/tasks/trash/${id}/restore`)
  return normalizeTask(data)
}

export async function purgeTask(id: string): Promise<void> {
  await http.delete(`/tasks/trash/${id}`)
}

export async function emptyTaskTrash(): Promise<number> {
  const { data } = await http.delete<RawObject>('/tasks/trash')
  return Number(data.removed ?? 0)
}

/* ---------- 全局对象搜索（M12）：定时任务 / 知识 / 计划 ---------- */

export interface GlobalSearchItem {
  type: 'task' | 'knowledge' | 'plan' | string
  id: string
  title: string
  subtitle: string
  meta: string
  route: string
}

export async function searchGlobal(q: string, limit = 5): Promise<GlobalSearchItem[]> {
  if (!q.trim()) return []
  try {
    const { data } = await http.get<{ items?: GlobalSearchItem[] }>('/search/global', {
      params: { q: q.trim(), limit },
      timeout: 10_000,
    })
    return Array.isArray(data.items) ? data.items : []
  } catch {
    return []
  }
}

/* ---------- 会话上下文（服务端持久化记录） ---------- */

export async function getSessions(
  limit = 50,
  scope: SessionScope = 'mine',
  offset = 0,
): Promise<SessionListResponse> {
  const { data } = await http.get<RawObject>('/sessions', { params: { limit, scope, offset } })
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return {
    items: items.map((item) => ({
      session_id: String(item.session_id ?? ''),
      title: String(item.title ?? ''),
      turn_count: Number(item.turn_count ?? 0),
      updated_at: String(item.updated_at ?? ''),
      pinned: Boolean(item.pinned),
      owner_id: String(item.owner_id ?? ''),
      owner_name: String(item.owner_name ?? ''),
      owner_role: String(item.owner_role ?? ''),
    })),
    has_more: Boolean(data.has_more),
  }
}

export async function getSessionTurns(
  sessionId: string,
  limit = 50,
  scope: SessionScope = 'mine',
): Promise<SessionTurnsResponse> {
  const { data } = await http.get<RawObject>(`/sessions/${encodeURIComponent(sessionId)}/turns`, {
    params: { limit, scope },
  })
  const turns = Array.isArray(data.turns) ? (data.turns as RawObject[]) : []
  return {
    session_id: String(data.session_id ?? sessionId),
    turns: turns.map((turn) => {
      const rawResponse =
        turn.response && typeof turn.response === 'object' && !Array.isArray(turn.response)
          ? (turn.response as RawObject)
          : null
      const feedback =
        turn.feedback === 'up' || turn.feedback === 'down' ? turn.feedback : undefined
      return {
        seq: Number(turn.seq ?? 0),
        question: String(turn.question ?? ''),
        rewritten: String(turn.rewritten ?? ''),
        answer: String(turn.answer ?? ''),
        sql: String(turn.sql ?? ''),
        intent: String(turn.intent ?? ''),
        created_at: String(turn.created_at ?? ''),
        request_id: String(turn.request_id ?? ''),
        // 数据库里的完整响应与反馈状态必须透传，否则历史卡片/点赞高亮还原失效
        response: rawResponse ? normalizeChat(rawResponse) : undefined,
        feedback,
        feedback_reason:
          typeof turn.feedback_reason === 'string' && turn.feedback_reason
            ? turn.feedback_reason
            : undefined,
      }
    }),
  }
}

/** 删除会话里的指定轮次（按追踪码或轮次序号），保持数据库与页面一致 */
export async function deleteSessionTurns(
  sessionId: string,
  payload: { request_ids?: string[]; seqs?: number[] },
): Promise<number> {
  const { data } = await http.delete<RawObject>(`/sessions/${encodeURIComponent(sessionId)}/turns`, {
    data: payload,
  })
  return Number(data.removed ?? 0)
}

export async function createSessionShare(
  sessionId: string,
  expiresDays = 7,
  title?: string,
  password?: string,
): Promise<ShareLinkItem> {
  const { data } = await http.post<RawObject>(
    `/sessions/${encodeURIComponent(sessionId)}/share`,
    { expires_days: expiresDays, title, password: password?.trim() || '' },
  )
  return normalizeShareLink((data.share ?? {}) as RawObject)
}

function normalizeShareLink(raw: RawObject): ShareLinkItem {
  return {
    token: String(raw.token ?? ''),
    title: String(raw.title ?? ''),
    owner_name: String(raw.owner_name ?? ''),
    session_id: String(raw.session_id ?? ''),
    created_at: String(raw.created_at ?? ''),
    expires_at: String(raw.expires_at ?? ''),
    revoked: Boolean(raw.revoked),
    views: Number(raw.views ?? 0),
    expired: Boolean(raw.expired),
    turn_count: Number(raw.turn_count ?? 0),
    path: String(raw.path ?? ''),
    protected: Boolean(raw.protected),
    revoked_at: String(raw.revoked_at ?? ''),
    last_viewed_at: String(raw.last_viewed_at ?? ''),
    access_log: Array.isArray(raw.access_log)
      ? (raw.access_log as RawObject[]).map((item) => ({
          at: String(item.at ?? ''),
          ip: String(item.ip ?? ''),
          ua: String(item.ua ?? ''),
        }))
      : [],
  }
}

export async function getShares(scope: SessionScope = 'mine'): Promise<ShareLinkItem[]> {
  const { data } = await http.get<RawObject>('/shares', { params: { scope } })
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return items.map(normalizeShareLink)
}

export async function revokeShare(token: string): Promise<void> {
  await http.delete(`/shares/${encodeURIComponent(token)}`)
}

export async function getPublicShare(token: string, password?: string): Promise<PublicShareResponse> {
  const { data } = await http.get<RawObject>(`/share/${encodeURIComponent(token)}`, {
    headers: password ? { 'X-Share-Password': password } : undefined,
  })
  const turns = Array.isArray(data.turns) ? (data.turns as RawObject[]) : []
  return {
    title: String(data.title ?? '投放分析报告'),
    created_at: String(data.created_at ?? ''),
    expires_at: String(data.expires_at ?? ''),
    views: Number(data.views ?? 0),
    turns: turns.map((turn) => ({
      seq: turn.seq === null || turn.seq === undefined ? null : Number(turn.seq),
      question: String(turn.question ?? ''),
      answer: String(turn.answer ?? ''),
      created_at: String(turn.created_at ?? ''),
    })),
  }
}

/** 会话元信息（重命名/置顶）：服务端持久化，清缓存后仍保留 */
export async function updateSessionMeta(
  sessionId: string,
  payload: { title?: string; pinned?: boolean },
): Promise<void> {
  await http.patch(`/sessions/${encodeURIComponent(sessionId)}`, payload)
}

/** 软删除：移入服务端回收站，30 天内可恢复 */
export async function deleteSessionRemote(sessionId: string): Promise<void> {
  await http.delete(`/sessions/${encodeURIComponent(sessionId)}`)
}

export async function getSessionTrash(limit = 100): Promise<SessionTrashResponse> {
  const { data } = await http.get<RawObject>('/sessions/trash', { params: { limit } })
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return {
    items: items.map((item) => ({
      session_id: String(item.session_id ?? ''),
      title: String(item.title ?? ''),
      turn_count: Number(item.turn_count ?? 0),
      updated_at: String(item.updated_at ?? ''),
      deleted_at: String(item.deleted_at ?? ''),
    })),
  }
}

export async function restoreSessionRemote(sessionId: string): Promise<void> {
  await http.post(`/sessions/${encodeURIComponent(sessionId)}/restore`)
}

export async function purgeSessionRemote(sessionId: string): Promise<void> {
  await http.delete(`/sessions/trash/${encodeURIComponent(sessionId)}`)
}

export async function clearSessionTrashRemote(): Promise<void> {
  await http.delete('/sessions/trash')
}

/* ---------- 真实数据导入（Excel/CSV -> imp_ 表，即刻可问数） ---------- */
export interface ImportDataOptions {
  /** 平台名：同一平台按日期合并到一张表 */
  platform?: string
  /** 指定已有目标表；留空按平台自动匹配/新建 */
  tableName?: string
  displayName?: string
  /** 默认 true：按日期合并；false 时保留旧的整表覆盖逻辑 */
  merge?: boolean
  replace?: boolean
  /** 导入预览里确认的工作表（Excel） */
  sheetName?: string
  /** 导入预览里确认的表头行（0 基，与文件原始行序一致） */
  headerRow?: number
  /** 导入预览里确认的「原列名 → 目标字段」映射 */
  columnMap?: Record<string, string>
  /** 是否跳过合计/汇总行，默认 true */
  skipTotalRows?: boolean
}

export interface ImportPreviewOptions {
  sheetName?: string
  headerRow?: number
  platform?: string
  tableName?: string
}

/** 导入前预览：工作表列表 / 表头行 / 列映射建议 / 合计行检测 / 样例数据 */
export async function previewImportFile(
  file: File,
  options: ImportPreviewOptions = {},
): Promise<ImportFilePreview> {
  const form = new FormData()
  form.append('file', file)
  if (options.sheetName?.trim()) form.append('sheet_name', options.sheetName.trim())
  if (options.headerRow !== undefined && options.headerRow !== null) {
    form.append('header_row', String(options.headerRow))
  }
  if (options.platform?.trim()) form.append('platform', options.platform.trim())
  if (options.tableName?.trim()) form.append('table_name', options.tableName.trim())
  const { data } = await http.post<RawObject>('/data/import/preview', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 60_000,
  })
  const rawDetect =
    data.platform_detect && typeof data.platform_detect === 'object'
      ? (data.platform_detect as RawObject)
      : null
  const platform_detect = rawDetect
    ? {
        template_id: String(rawDetect.template_id ?? ''),
        label: String(rawDetect.label ?? ''),
        hint: String(rawDetect.hint ?? ''),
        confidence: Number(rawDetect.confidence ?? 0),
        alias_hits: Number(rawDetect.alias_hits ?? 0),
        alias_total: Number(rawDetect.alias_total ?? 0),
        alias_rate: Number(rawDetect.alias_rate ?? 0),
      }
    : undefined
  const sheets = Array.isArray(data.sheets) ? (data.sheets as RawObject[]) : []
  const mapping = Array.isArray(data.mapping) ? (data.mapping as RawObject[]) : []
  const toMatrix = (value: unknown): (string | number | boolean | null)[][] =>
    Array.isArray(value)
      ? (value as unknown[]).map((row) =>
          Array.isArray(row) ? (row as (string | number | boolean | null)[]) : [],
        )
      : []
  const rawQuality =
    data.quality && typeof data.quality === 'object' ? (data.quality as RawObject) : null
  const quality = rawQuality
    ? {
        data_rows: Number(rawQuality.data_rows ?? 0),
        date_start: String(rawQuality.date_start ?? ''),
        date_end: String(rawQuality.date_end ?? ''),
        missing_date_rows: Number(rawQuality.missing_date_rows ?? 0),
        invalid_date_rows: Number(rawQuality.invalid_date_rows ?? 0),
        future_date_rows: Number(rawQuality.future_date_rows ?? 0),
        missing_days: Number(rawQuality.missing_days ?? 0),
        duplicate_rows: Number(rawQuality.duplicate_rows ?? 0),
        invalid_numeric: Array.isArray(rawQuality.invalid_numeric)
          ? (rawQuality.invalid_numeric as RawObject[]).map((item) => ({
              field: String(item.field ?? ''),
              label: String(item.label ?? item.field ?? ''),
              count: Number(item.count ?? 0),
            }))
          : [],
        negative_values: Array.isArray(rawQuality.negative_values)
          ? (rawQuality.negative_values as RawObject[]).map((item) => ({
              field: String(item.field ?? ''),
              label: String(item.label ?? item.field ?? ''),
              count: Number(item.count ?? 0),
            }))
          : [],
      }
    : undefined
  const rawOverlap =
    data.overlap && typeof data.overlap === 'object' ? (data.overlap as RawObject) : null
  const overlap = rawOverlap
    ? {
        table_name: String(rawOverlap.table_name ?? ''),
        rows: Number(rawOverlap.rows ?? 0),
        dates: Array.isArray(rawOverlap.dates) ? (rawOverlap.dates as unknown[]).map(String) : [],
      }
    : null
  return {
    filename: String(data.filename ?? file.name),
    kind: String(data.kind ?? ''),
    platform_detect,
    sheets: sheets.map((item) => ({ name: String(item.name ?? '') })),
    sheet: String(data.sheet ?? ''),
    header_row: Number(data.header_row ?? 0),
    header_row_guessed: Boolean(data.header_row_guessed),
    raw_rows: toMatrix(data.raw_rows),
    columns: Array.isArray(data.columns) ? (data.columns as unknown[]).map(String) : [],
    mapping: mapping.map((item) => ({
      original: String(item.original ?? ''),
      name: String(item.name ?? ''),
      hit: String(item.hit ?? ''),
    })),
    sample_rows: toMatrix(data.sample_rows),
    row_count: Number(data.row_count ?? 0),
    data_rows: Number(data.data_rows ?? 0),
    total_rows: Number(data.total_rows ?? 0),
    date_column: data.date_column ? String(data.date_column) : null,
    quality,
    overlap,
    warnings: Array.isArray(data.warnings) ? (data.warnings as unknown[]).map(String) : [],
  }
}

export async function importData(
  file: File,
  options: ImportDataOptions = {},
): Promise<ImportResult> {
  const form = new FormData()
  form.append('file', file)
  if (options.platform?.trim()) form.append('platform', options.platform.trim())
  if (options.tableName?.trim()) form.append('table_name', options.tableName.trim())
  if (options.displayName?.trim()) form.append('display_name', options.displayName.trim())
  if (options.merge !== false) form.append('merge', 'true')
  if (options.replace) form.append('replace', 'true')
  if (options.sheetName?.trim()) form.append('sheet_name', options.sheetName.trim())
  if (options.headerRow !== undefined && options.headerRow !== null) {
    form.append('header_row', String(options.headerRow))
  }
  if (options.columnMap && Object.keys(options.columnMap).length) {
    form.append('column_map', JSON.stringify(options.columnMap))
  }
  if (options.skipTotalRows === false) form.append('skip_total_rows', 'false')
  // multipart 需覆盖实例默认 JSON Content-Type，让浏览器自动生成 boundary
  const { data } = await http.post<RawObject>('/data/import', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 120_000,
  })
  const columns = Array.isArray(data.columns) ? (data.columns as RawObject[]) : []
  return {
    table_name: String(data.table_name ?? ''),
    display_name: String(data.display_name ?? ''),
    platform: String(data.platform ?? ''),
    row_count: Number(data.row_count ?? 0),
    imported_rows: Number(data.imported_rows ?? data.row_count ?? 0),
    replaced_rows: Number(data.replaced_rows ?? 0),
    date_column: data.date_column ? String(data.date_column) : null,
    dates: Array.isArray(data.dates) ? (data.dates as unknown[]).map((item) => String(item)) : [],
    created: Boolean(data.created),
    columns: columns.map((col) => ({
      name: String(col.name ?? ''),
      type: String(col.type ?? ''),
      original: String(col.original ?? ''),
    })),
  }
}

/** 立即重建模拟投放数据（仅 ad_* 核心表；imp_* 导入表不受影响） */
export async function generateDemoData(append = false): Promise<DemoDataResult> {
  const form = new FormData()
  if (append) form.append('append', 'true')
  const { data } = await http.post<RawObject>('/demo-data/generate', form, {
    timeout: 120_000,
  })
  return {
    plans: Number(data.plans ?? 0),
    creatives: Number(data.creatives ?? 0),
    stats: Number(data.stats ?? 0),
    date_start: String(data.date_start ?? ''),
    date_end: String(data.date_end ?? ''),
    anomalies: String(data.anomalies ?? ''),
  }
}

/** 预览导入表前 N 行（后端仅放行已登记的 imp_ 表） */
export async function previewImportedTable(
  tableName: string,
  limit = 20,
): Promise<ImportPreview> {
  const { data } = await http.get<RawObject>(
    `/data/tables/${encodeURIComponent(tableName)}/preview`,
    { params: { limit } },
  )
  const rows = Array.isArray(data.rows) ? (data.rows as RawObject[]) : []
  return {
    table_name: String(data.table_name ?? tableName),
    display_name: String(data.display_name ?? ''),
    row_count: Number(data.row_count ?? 0),
    columns: Array.isArray(data.columns) ? (data.columns as string[]) : [],
    labels: (data.labels && typeof data.labels === 'object'
      ? (data.labels as Record<string, string>)
      : {}) as Record<string, string>,
    rows: rows.map((row) => {
      const flat: Record<string, unknown> = {}
      for (const key of Object.keys(row)) flat[key] = row[key]
      return flat
    }),
  }
}

export async function getImportedTables(): Promise<ImportTablesResponse> {
  const { data } = await http.get<RawObject>('/data/tables')
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return {
    items: items.map((item) => ({
      table_name: String(item.table_name ?? ''),
      display_name: String(item.display_name ?? ''),
      source_file: String(item.source_file ?? ''),
      row_count: Number(item.row_count ?? 0),
      platform: String(item.platform ?? ''),
      last_import_at: String(item.last_import_at ?? ''),
      created_at: String(item.created_at ?? ''),
      is_attachment: Boolean(item.is_attachment),
    })),
  }
}

/** 清理原附件已过期/被清理的附件临时表（imp_att_*） */
export async function cleanupAttachmentTables(): Promise<{ dropped: string[]; count: number }> {
  const { data } = await http.post<RawObject>('/data/attachment-tables/cleanup')
  const dropped = Array.isArray(data.dropped) ? (data.dropped as string[]) : []
  return { dropped, count: Number(data.count ?? dropped.length) }
}

export async function deleteImportedTable(name: string): Promise<void> {
  await http.delete(`/data/tables/${encodeURIComponent(name)}`)
}

/** 数据质量检查：只读获取当前问题清单（新鲜度/空表/行数突变） */
export async function getDataQuality(): Promise<DataQualityResponse> {
  const { data } = await http.get<RawObject>('/data/quality')
  return normalizeDataQuality(data)
}

/** 立即执行一次数据质量检查（会发送未提醒过的告警） */
export async function checkDataQuality(): Promise<DataQualityResponse> {
  const { data } = await http.post<RawObject>('/data/quality/check')
  return normalizeDataQuality(data)
}

function normalizeDataQuality(raw: RawObject): DataQualityResponse {
  const issues = Array.isArray(raw.issues) ? (raw.issues as RawObject[]) : []
  return {
    issues: issues.map((item) => ({
      code: String(item.code ?? ''),
      table: String(item.table ?? ''),
      severity: String(item.severity ?? 'warning'),
      title: String(item.title ?? '数据质量提醒'),
      detail: String(item.detail ?? ''),
    })),
    checked_at: raw.checked_at ? String(raw.checked_at) : undefined,
    today: raw.today ? String(raw.today) : undefined,
    notified: raw.notified === undefined ? undefined : Number(raw.notified),
    new_alerts: raw.new_alerts === undefined ? undefined : Number(raw.new_alerts),
    skipped: raw.skipped === undefined ? undefined : Boolean(raw.skipped),
    error: raw.error ? String(raw.error) : undefined,
  }
}

/* ---------- LLM 用量统计（trace 日志按天聚合） ---------- */

export async function getUsageSummary(days = 7): Promise<UsageSummary> {
  const { data } = await http.get<RawObject>('/usage/summary', { params: { days } })
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return {
    days: Number(data.days ?? days),
    items: items.map((item) => ({
      date: String(item.date ?? ''),
      prompt_tokens: Number(item.prompt_tokens ?? 0),
      completion_tokens: Number(item.completion_tokens ?? 0),
      total_tokens: Number(item.total_tokens ?? 0),
      requests: Number(item.requests ?? 0),
    })),
    today_tokens: Number(data.today_tokens ?? 0),
    total_tokens: Number(data.total_tokens ?? 0),
    requests: Number(data.requests ?? 0),
    note: String(data.note ?? ''),
  }
}

/* ---------- 跨会话搜索（服务端 chat_turn 全库 LIKE） ---------- */

export async function searchSessions(q: string, limit = 20): Promise<SessionSearchResponse> {
  const { data } = await http.get<RawObject>('/sessions/search', { params: { q, limit } })
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return {
    items: items.map((item) => ({
      session_id: String(item.session_id ?? ''),
      title: String(item.title ?? ''),
      seq: Number(item.seq ?? 0),
      question: String(item.question ?? ''),
      answer: String(item.answer ?? ''),
      created_at: String(item.created_at ?? ''),
    })),
  }
}

/* ---------- 用户长期记忆 ---------- */

function normalizeMemory(item: RawObject): MemoryItem {
  return {
    id: String(item.id ?? ''),
    user_id: String(item.user_id ?? ''),
    content: String(item.content ?? ''),
    kind: String(item.kind ?? 'fact'),
    importance: Number(item.importance ?? 0),
    source_session_id: String(item.source_session_id ?? ''),
    source_request_id: String(item.source_request_id ?? ''),
    created_at: String(item.created_at ?? ''),
    updated_at: String(item.updated_at ?? ''),
    last_used_at: item.last_used_at ? String(item.last_used_at) : null,
    expires_at: item.expires_at ? String(item.expires_at) : null,
    deleted_at: item.deleted_at ? String(item.deleted_at) : null,
  }
}

export async function listMemories(): Promise<MemoryListResponse> {
  const { data } = await http.get<RawObject>('/memory')
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return {
    items: items.map(normalizeMemory),
    count: Number(data.count ?? items.length),
    user_id: String(data.user_id ?? ''),
  }
}

export async function deleteMemory(id: string): Promise<void> {
  await http.delete(`/memory/${encodeURIComponent(id)}`)
}

export async function clearMemories(): Promise<number> {
  const { data } = await http.delete<RawObject>('/memory')
  return Number(data.deleted ?? 0)
}

/* ---------- 导入批次记录与一键撤销 ---------- */

export async function getImportHistory(limit = 30): Promise<ImportBatchItem[]> {
  const { data } = await http.get<RawObject>('/data/import/history', { params: { limit } })
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return items.map((item) => ({
    id: String(item.id ?? ''),
    created_at: String(item.created_at ?? ''),
    operator: String(item.operator ?? ''),
    filename: String(item.filename ?? ''),
    sheet_name: String(item.sheet_name ?? ''),
    table_name: String(item.table_name ?? ''),
    display_name: String(item.display_name ?? ''),
    platform: String(item.platform ?? ''),
    mode: String(item.mode ?? ''),
    mode_label: String(item.mode_label ?? item.mode ?? ''),
    imported_rows: Number(item.imported_rows ?? 0),
    replaced_rows: Number(item.replaced_rows ?? 0),
    total_rows: Number(item.total_rows ?? 0),
    dates: Array.isArray(item.dates) ? (item.dates as unknown[]).map(String) : [],
    has_backup: Boolean(item.has_backup),
    can_undo: Boolean(item.can_undo),
    undo_reason: String(item.undo_reason ?? ''),
    undone: Boolean(item.undone),
    undone_at: String(item.undone_at ?? ''),
  }))
}

export async function undoImportBatch(batchId: string): Promise<ImportBatchUndoResult> {
  const { data } = await http.post<RawObject>(
    `/data/import/history/${encodeURIComponent(batchId)}/undo`,
  )
  return {
    ok: Boolean(data.ok ?? true),
    batch_id: String(data.batch_id ?? batchId),
    table_name: String(data.table_name ?? ''),
    mode: String(data.mode ?? ''),
    mode_label: String(data.mode_label ?? ''),
    removed_rows: Number(data.removed_rows ?? 0),
    restored_rows: Number(data.restored_rows ?? 0),
    dates: Array.isArray(data.dates) ? (data.dates as unknown[]).map(String) : [],
    undone_at: String(data.undone_at ?? ''),
  }
}
