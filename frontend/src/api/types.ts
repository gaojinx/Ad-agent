export type Intent = 'in_scope' | 'out_of_scope' | 'unsafe'

export type ColumnType = 'string' | 'number' | 'currency' | 'percent' | 'date'

export type AnomalyLevel = 'high' | 'low'

export type TraceStatus = 'success' | 'failed' | 'skipped'

export interface ColumnMeta {
  key: string
  label: string
  type: ColumnType
  precision?: number
}

export interface Anomaly {
  metric: string
  metric_label?: string
  object: string
  value: number
  threshold: number
  level: AnomalyLevel
  ratio?: number
  unit?: string
  date?: string
  /** consistency 表示口径不一致（计算值与公式不符），区别于阈值异常 */
  kind?: string
}

/** 同一 SQL 回查上一个等长周期得到的环比变化，change 为 0.42 表示 +42% */
export interface PeriodChange {
  metric: string
  metric_name?: string
  metric_label?: string
  object: string
  current: number
  previous: number
  change: number
  unit?: string
  /** 对比的上一个周期，如 2026-11-24 ~ 2026-11-30 */
  period?: string
}

export interface TraceTokens {
  prompt?: number
  completion?: number
}

export interface TraceStep {
  node: string
  status: TraceStatus
  duration_ms: number
  summary?: string
  tokens?: TraceTokens
}

export type AttachmentKind = 'image' | 'document'

export interface AttachmentMeta {
  id: string
  name: string
  size: number
  mime: string
  kind: AttachmentKind
  /** 图片会话内预览地址（blob URL），仅内存中存在，不落盘 */
  preview_url?: string
  /** 待上传的原始文件，仅内存中存在；刷新后不可恢复 */
  file?: File
}

/** /files/parse 的返回：file_id 用于 /chat 的 attachment_ids */
export interface ParsedAttachment {
  file_id: string
  filename: string
  kind: string
  row_count: number
}

export interface ChatRequest {
  question: string
  session_id?: string
  attachment_ids?: string[]
}

/** /chat/stream 的节点事件 */
export interface StreamNodeEvent {
  type?: 'node'
  node: string
  status: string
  duration_ms: number
  summary: string
  sql?: string
  row_count?: number
  anomaly_count?: number
}

export interface ChatResponse {
  request_id: string
  question: string
  intent: Intent
  intent_reason: string
  /** 文件问答模式下后端回传的附件文件名列表 */
  attachments?: string[]
  /** 命中的技能名，未命中为空字符串 */
  skill?: string
  sql: string
  sql_valid: boolean
  validate_msg: string
  retry_count: number
  columns: string[]
  column_meta: ColumnMeta[]
  rows: Record<string, unknown>[]
  row_count: number
  truncated: boolean
  anomalies: Anomaly[]
  period_changes?: PeriodChange[]
  /** 时间表达是否被明确识别；false 表示按默认最近 7 天兜底 */
  time_matched?: boolean
  /** 实际解析出的统计区间（ISO 日期），空表示未进入取数链路 */
  date_start?: string
  date_end?: string
  report: string
  trace: TraceStep[]
  latency_ms: number
  model: string
  created_at: string
}

/* ---------- 技能 ---------- */

export interface SkillItem {
  name: string
  title: string
  description: string
  keywords: string[]
  priority: number
  enabled: boolean
  guidance: string
  source: string
  /** 是否由对话自动学习生成 */
  auto?: boolean
}

export interface SkillListResponse {
  items: SkillItem[]
}

/** 回收站中的技能 */
export interface TrashedSkill extends SkillItem {
  deleted_at: string
}

export interface SkillTrashResponse {
  items: TrashedSkill[]
}

export interface HealthResponse {
  status: 'ok' | 'degraded'
  db: boolean
  llm: boolean
  embedding: boolean
  model: string
}

export interface ExampleItem {
  label: string
  question: string
  category?: string
}

export interface ExampleResponse {
  items: ExampleItem[]
}

export interface SettingsResponse {
  llm_base_url: string
  llm_model: string
  llm_timeout_sec: number
  llm_api_key_masked: string
  llm_configured: boolean
  llm_models: ModelProfile[]
  llm_active_model: string
  /** 视觉模型名（图片解析用），空表示未配置 */
  vision_model: string
  vision_configured: boolean
  sql_timeout_sec: number
  sql_max_rows: number
  mysql_host: string
  mysql_port: number
  mysql_db: string
  source?: 'backend' | 'browser'
}

export interface ModelProfile {
  name: string
  base_url: string
  model: string
  timeout_sec: number
  api_key?: string
  api_key_masked?: string
  configured?: boolean
}

export interface SettingsUpdate {
  llm_base_url?: string
  llm_api_key?: string
  llm_model?: string
  llm_timeout_sec?: number
  llm_models?: ModelProfile[]
  llm_active_model?: string
  vision_model?: string
  sql_timeout_sec?: number
  sql_max_rows?: number
  mysql_host?: string
  mysql_port?: number
  mysql_db?: string
}

export interface ScheduledTask {
  id: string
  name: string
  question: string
  frequency: 'daily' | 'weekdays'
  time: string
  enabled: boolean
  next_run_at: string
  last_run_at: string
  last_status: string
  last_error: string
  last_report: string
  last_latency_ms: number
}

export interface ScheduledTaskPayload {
  name: string
  question: string
  frequency: 'daily' | 'weekdays'
  time: string
  enabled: boolean
}

export interface TaskListResponse {
  items: ScheduledTask[]
}

/** 回收站中的定时任务 */
export interface TrashedTask extends ScheduledTask {
  deleted_at: string
}

export interface TaskTrashResponse {
  items: TrashedTask[]
}

export interface SettingsTestResult {
  ok: boolean
  latency_ms: number
  model: string
  error: string
}

/** /settings/test-db 的返回 */
export interface DbTestResult {
  ok: boolean
  latency_ms: number
  message: string
}

/* ---------- 数据看板 ---------- */

export type GoodWhen = 'up' | 'down'

export interface KpiItem {
  key: string
  label: string
  value: number
  display: string
  unit: string
  good_when: GoodWhen
  delta: number | null
}

export interface TrendPoint {
  date: string
  cost: number
  leads: number
  cpl: number | null
  roi: number | null
}

export interface ChannelStat {
  channel: string
  label: string
  cost: number
  leads: number
  cpl: number | null
  ctr: number | null
  roi: number | null
}

export interface PlanStat {
  plan_name: string
  channel: string
  channel_label?: string
  cost: number
  leads: number
  cpl: number | null
  ctr: number | null
  cvr: number | null
  roi: number | null
}

export interface DashboardAnomaly {
  metric: string
  metric_label: string
  object: string
  value: number
  threshold: number
  level: AnomalyLevel
  ratio: number | null
  unit?: string
}

export interface DashboardSummary {
  ok: boolean
  days: number
  start_date: string
  end_date: string
  generated_at: string
  kpis: KpiItem[]
  trend: TrendPoint[]
  channels: ChannelStat[]
  plans: PlanStat[]
  anomalies: DashboardAnomaly[]
}

/* ---------- 评估报告 ---------- */

export interface EvalMetric {
  label: string
  display: string
  value: number | null
}

export interface EvalConfigRow {
  name: string
  correct_rate: number | null
  block_rate: number | null
  avg_latency_ms: number | null
}

export interface EvalCaseType {
  case_type: string
  label: string
  total: number
}

export interface EvalCaseRow {
  case_id: number
  question: string
  case_type: string
  case_type_label: string
  passed: boolean
  latency_ms: number
  error_msg: string
}

export interface EvalLatestRun {
  run_id: string
  created_at: string
  total: number
  passed: number
  passed_rate: number | null
  avg_latency_ms: number
  p95_latency_ms: number | null
}

export interface EvalSummary {
  ok: boolean
  updated_at: string
  report_md: string
  core_metrics: EvalMetric[]
  configs: EvalConfigRow[]
  case_types: EvalCaseType[]
  latest_run: EvalLatestRun | null
  cases: EvalCaseRow[]
}

/* ---------- 会话上下文（服务端持久化） ---------- */

export interface SessionSummary {
  session_id: string
  title: string
  turn_count: number
  updated_at: string
}

export interface SessionTurn {
  seq: number
  question: string
  rewritten: string
  answer: string
  sql: string
  intent: string
  created_at: string
}

export interface SessionListResponse {
  items: SessionSummary[]
}

export interface SessionTurnsResponse {
  session_id: string
  turns: SessionTurn[]
}
