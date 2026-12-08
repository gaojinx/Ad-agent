import type {
  ChatRequest,
  ChatResponse,
  DashboardSummary,
  EvalSummary,
  ExampleResponse,
  HealthResponse,
  ModelProfile,
  ScheduledTask,
  ScheduledTaskPayload,
  SettingsResponse,
  SettingsTestResult,
  SettingsUpdate,
  TaskListResponse,
} from './types'
import { http } from './http'

type RawObject = Record<string, unknown>

function normalizeChat(raw: RawObject): ChatResponse {
  const rows = Array.isArray(raw.rows) ? (raw.rows as Record<string, unknown>[]) : []
  const columns = Array.isArray(raw.columns) ? (raw.columns as string[]) : []
  return {
    request_id: String(raw.request_id ?? ''),
    question: String(raw.question ?? ''),
    intent: raw.intent === 'unsafe' || raw.intent === 'out_of_scope' ? raw.intent : 'in_scope',
    intent_reason: String(raw.intent_reason ?? ''),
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
  const { data } = await http.post<RawObject>(`/tasks/${id}/run`)
  return normalizeTask(data)
}
