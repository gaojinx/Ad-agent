import type {
  ChatRequest,
  ChatResponse,
  DashboardSummary,
  DbTestResult,
  EvalSummary,
  ExampleResponse,
  HealthResponse,
  ModelProfile,
  ParsedAttachment,
  PeriodChange,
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
  return {
    request_id: String(raw.request_id ?? ''),
    question: String(raw.question ?? ''),
    intent: raw.intent === 'unsafe' || raw.intent === 'out_of_scope' ? raw.intent : 'in_scope',
    intent_reason: String(raw.intent_reason ?? ''),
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
    trace: Array.isArray(raw.trace) ? (raw.trace as ChatResponse['trace']) : [],
    latency_ms: Number(raw.latency_ms ?? 0),
    model: String(raw.model ?? ''),
    created_at: String(raw.created_at ?? ''),
  }
}

function normalizeHealth(raw: RawObject): HealthResponse {
  const database = raw.database as { ok?: boolean } | undefined
  const llm = raw.llm as { configured?: boolean; model?: string } | undefined
  const embedding = raw.embedding as { enabled?: boolean } | undefined
  return {
    status: raw.status === 'degraded' ? 'degraded' : 'ok',
    db: database?.ok ?? Boolean(raw.db),
    llm: llm?.configured ?? Boolean(raw.llm),
    embedding: embedding?.enabled ?? Boolean(raw.embedding),
    model: llm?.model ?? (typeof raw.model === 'string' ? raw.model : ''),
  }
}

export async function postChat(payload: ChatRequest): Promise<ChatResponse> {
  // LLM 全链路含重试可能超过默认 30s，单独放宽
  const { data } = await http.post<RawObject>('/chat', payload, { timeout: 180_000 })
  return normalizeChat(data)
}

export interface ChatStreamHandlers {
  onNode?: (event: StreamNodeEvent) => void
  /** 传入 AbortController.signal 可中断流式请求（停止生成） */
  signal?: AbortSignal
}

/** 消费 /chat/stream 的 SSE：逐节点回调进度，最终返回与 /chat 一致的响应。 */
export async function postChatStream(
  payload: ChatRequest,
  handlers: ChatStreamHandlers = {},
): Promise<ChatResponse> {
  const base = (import.meta.env.VITE_API_BASE ?? '/api').replace(/\/$/, '')
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
  }
  const token = getSettingsToken()
  if (token) headers['X-Settings-Token'] = token
  const apiToken = getApiToken()
  if (apiToken) headers.Authorization = `Bearer ${apiToken}`

  const response = await fetch(`${base}/chat/stream`, {
    method: 'POST',
    headers,
    body: JSON.stringify(payload),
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
  let result: ChatResponse | null = null

  const consume = (chunk: string) => {
    const line = chunk.split('\n').find((item) => item.startsWith('data:'))
    if (!line) return
    const event = JSON.parse(line.slice(5).trim()) as
      | (StreamNodeEvent & { type: 'node' })
      | { type: 'done'; response: RawObject }
      | { type: 'error'; message?: string }
    if (event.type === 'node') handlers.onNode?.(event)
    else if (event.type === 'done') result = normalizeChat(event.response)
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

export async function parseFile(file: File): Promise<ParsedAttachment> {
  const form = new FormData()
  form.append('file', file)
  // 不手动设置 Content-Type，交给 axios/浏览器补齐 multipart boundary
  const { data } = await http.post<RawObject>('/files/parse', form, { timeout: 60_000 })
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

function asArray<T>(value: unknown): T[] {
  return Array.isArray(value) ? (value as T[]) : []
}

export async function getDashboardSummary(days: number): Promise<DashboardSummary> {
  const { data } = await http.get<RawObject>('/dashboard/summary', { params: { days } })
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
  return {
    id: String(raw.id ?? ''),
    name: String(raw.name ?? ''),
    question: String(raw.question ?? ''),
    frequency: raw.frequency === 'weekdays' ? 'weekdays' : 'daily',
    time: String(raw.time ?? '09:00'),
    enabled: Boolean(raw.enabled),
    next_run_at: String(raw.next_run_at ?? ''),
    last_run_at: String(raw.last_run_at ?? ''),
    last_status: String(raw.last_status ?? ''),
    last_error: String(raw.last_error ?? ''),
    last_report: String(raw.last_report ?? ''),
    last_latency_ms: Number(raw.last_latency_ms ?? 0),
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
