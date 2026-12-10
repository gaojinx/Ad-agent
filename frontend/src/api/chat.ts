import type {
  ChatRequest,
  ChatResponse,
  ContextCompactRequest,
  ContextCompactResponse,
  DashboardSummary,
  DbTestResult,
  EvalSummary,
  McpServerProfile,
  McpServersResponse,
  McpTestResult,
  ExampleResponse,
  HealthResponse,
  KnowledgeItem,
  ModelProfile,
  ParsedAttachment,
  PendingKnowledgeItem,
  PeriodChange,
  ImportResult,
  ImportTablesResponse,
  SessionSearchResponse,
  UsageSummary,
  ScheduledTask,
  ScheduledTaskPayload,
  SessionListResponse,
  SessionTurnsResponse,
  SettingsResponse,
  SettingsTestResult,
  SettingsUpdate,
  SkillItem,
  SkillListResponse,
  SkillTrashResponse,
  StreamNodeEvent,
  TaskListResponse,
  TaskTrashResponse,
  TrashedSkill,
  TrashedTask,
} from './types'
import { ApiError, getApiToken, getSettingsToken, http } from './http'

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
    report: String(raw.report ?? ''),
    follow_up: String(raw.follow_up ?? ''),
    suggestions,
    trace: Array.isArray(raw.trace) ? (raw.trace as ChatResponse['trace']) : [],
    latency_ms: Number(raw.latency_ms ?? 0),
    model: String(raw.model ?? ''),
    context_meta:
      raw.context_meta && typeof raw.context_meta === 'object'
        ? (raw.context_meta as ChatResponse['context_meta'])
        : undefined,
    created_at: String(raw.created_at ?? ''),
  }
}

function normalizeHealth(raw: RawObject): HealthResponse {
  const database = raw.database as { ok?: boolean } | undefined
  const llm = raw.llm as { configured?: boolean; model?: string } | undefined
  const embedding = raw.embedding as { enabled?: boolean } | undefined
  const vision = raw.vision as { configured?: boolean } | undefined
  return {
    status: raw.status === 'degraded' ? 'degraded' : 'ok',
    db: database?.ok ?? Boolean(raw.db),
    llm: llm?.configured ?? Boolean(raw.llm),
    embedding: embedding?.enabled ?? Boolean(raw.embedding),
    vision: vision?.configured,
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
    if (error.code === 'STREAM_EMPTY') return true
    return error.status === 502 || error.status === 503 || error.status === 504
  }
  return (
    error instanceof TypeError ||
    (error instanceof Error && /network|fetch|load failed|connection/i.test(error.message))
  )
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms))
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
  let lastEventId = 0
  let result: ChatResponse | null = null
  let reconnectAttempt = 0

  const connect = async (): Promise<ChatResponse> => {
    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    }
    if (token) headers['X-Settings-Token'] = token
    if (apiToken) headers.Authorization = `Bearer ${apiToken}`
    if (lastEventId > 0) headers['Last-Event-ID'] = String(lastEventId)

    const response = await fetch(`${base}/chat/stream`, {
      method: 'POST',
      headers,
      body: JSON.stringify({ ...payload, request_id: requestId }),
      signal: handlers.signal,
    })
    if (!response.ok || !response.body) {
      let detail = `请求失败（HTTP ${response.status}）`
      try {
        const data = (await response.json()) as { detail?: string }
        if (data?.detail) detail = String(data.detail)
      } catch {
        /* 非 JSON 错误体忽略 */
      }
      throw new ApiError(detail, `HTTP_${response.status}`, response.status)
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
        | { type: 'done'; response: RawObject }
        | { type: 'error'; message?: string }
      if (Number.isFinite(seq) && seq > 0) lastEventId = seq
      if (event.type === 'node' || event.type === 'node_start') {
        handlers.onNode?.({ ...event, seq })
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
      await wait(Math.min(600 * 2 ** (reconnectAttempt - 1), 5000))
      if (handlers.signal?.aborted) {
        throw new DOMException('Aborted', 'AbortError')
      }
    }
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

export async function parseFile(file: File, requestId?: string): Promise<ParsedAttachment> {
  const form = new FormData()
  form.append('file', file)
  // 不手动设置 Content-Type，交给 axios/浏览器补齐 multipart boundary
  const { data } = await http.post<RawObject>('/files/parse', form, {
    timeout: 60_000,
    headers: requestId ? { 'X-Request-Id': requestId } : undefined,
  })
  return {
    file_id: String(data.file_id ?? ''),
    filename: String(data.filename ?? file.name),
    kind: String(data.kind ?? ''),
    row_count: Number(data.row_count ?? 0),
  }
}

export async function getHealth(): Promise<HealthResponse> {
  // 健康检查需要快速失败，缩短超时并配合 GET 自动重试
  const { data } = await http.get<RawObject>('/health', { timeout: 8_000 })
  return normalizeHealth(data)
}

/** 上报回答反馈：好评建议回流为生成正例，点踩回流为负例（失败静默，不打断交互） */
export function submitFeedback(payload: {
  request_id?: string
  question?: string
  report?: string
  rating: 'good' | 'bad'
  reason?: string
}): Promise<void> {
  return http
    .post('/feedback', payload, { timeout: 10_000 })
    .then(() => undefined)
    .catch(() => undefined)
}

export async function getExamples(): Promise<ExampleResponse> {
  const { data } = await http.get<ExampleResponse>('/examples')
  return data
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
    llm_context_window: Number(raw.llm_context_window ?? 128000),
    vision_model: String(raw.vision_model ?? ''),
    vision_configured: Boolean(raw.vision_configured),
    sql_timeout_sec: Number(raw.sql_timeout_sec ?? 10),
    sql_max_rows: Number(raw.sql_max_rows ?? 500),
    mysql_host: String(raw.mysql_host ?? ''),
    mysql_port: Number(raw.mysql_port ?? 3306),
    mysql_db: String(raw.mysql_db ?? ''),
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

export async function testSettings(): Promise<SettingsTestResult> {
  const { data } = await http.post<RawObject>('/settings/test')
  return {
    ok: Boolean(data.ok),
    latency_ms: Number(data.latency_ms ?? 0),
    model: String(data.model ?? ''),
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
  }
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

export async function updateSkill(name: string, enabled: boolean): Promise<SkillListResponse> {
  const { data } = await http.put<RawObject>(`/skills/${encodeURIComponent(name)}`, { enabled })
  return skillList(data)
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
    execution_mode: raw.execution_mode === 'script' ? 'script' : 'smart',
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
  mode: 'smart' | 'script',
): Promise<ScheduledTask> {
  const { data } = await http.put<RawObject>(`/tasks/${id}/mode`, { mode })
  return normalizeTask(data)
}

export async function runTask(id: string): Promise<ScheduledTask> {
  // 任务执行走完整 Agent 链路（P95 可达 50s+），与 /chat 一样放宽超时
  const { data } = await http.post<RawObject>(`/tasks/${id}/run`, undefined, { timeout: 180_000 })
  return normalizeTask(data)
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

/* ---------- 会话上下文（服务端持久化记录） ---------- */

export async function getSessions(limit = 50): Promise<SessionListResponse> {
  const { data } = await http.get<RawObject>('/sessions', { params: { limit } })
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return {
    items: items.map((item) => ({
      session_id: String(item.session_id ?? ''),
      title: String(item.title ?? ''),
      turn_count: Number(item.turn_count ?? 0),
      updated_at: String(item.updated_at ?? ''),
    })),
  }
}

export async function getSessionTurns(sessionId: string, limit = 50): Promise<SessionTurnsResponse> {
  const { data } = await http.get<RawObject>(`/sessions/${encodeURIComponent(sessionId)}/turns`, {
    params: { limit },
  })
  const turns = Array.isArray(data.turns) ? (data.turns as RawObject[]) : []
  return {
    session_id: String(data.session_id ?? sessionId),
    turns: turns.map((turn) => ({
      seq: Number(turn.seq ?? 0),
      question: String(turn.question ?? ''),
      rewritten: String(turn.rewritten ?? ''),
      answer: String(turn.answer ?? ''),
      sql: String(turn.sql ?? ''),
      intent: String(turn.intent ?? ''),
      created_at: String(turn.created_at ?? ''),
    })),
  }
}

/* ---------- 真实数据导入（Excel/CSV -> imp_ 表，即刻可问数） ---------- */

export async function importData(
  file: File,
  displayName = '',
): Promise<ImportResult> {
  const form = new FormData()
  form.append('file', file)
  if (displayName.trim()) form.append('display_name', displayName.trim())
  // multipart 需覆盖实例默认 JSON Content-Type，让浏览器自动生成 boundary
  const { data } = await http.post<RawObject>('/data/import', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 120_000,
  })
  const columns = Array.isArray(data.columns) ? (data.columns as RawObject[]) : []
  return {
    table_name: String(data.table_name ?? ''),
    display_name: String(data.display_name ?? ''),
    row_count: Number(data.row_count ?? 0),
    date_column: data.date_column ? String(data.date_column) : null,
    columns: columns.map((col) => ({
      name: String(col.name ?? ''),
      type: String(col.type ?? ''),
      original: String(col.original ?? ''),
    })),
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
      created_at: String(item.created_at ?? ''),
    })),
  }
}

export async function deleteImportedTable(name: string): Promise<void> {
  await http.delete(`/data/tables/${encodeURIComponent(name)}`)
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
