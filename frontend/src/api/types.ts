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
  /** 后端解析后的 file_id；后续追问复用它，避免重复上传 */
  file_id?: string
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

/** 输入框里显式引用的上下文（技能 / 指标 / 数据表 / 知识库 / 定时任务） */
export type ChatReferenceType = 'skill' | 'metric' | 'table' | 'knowledge' | 'task'

export interface ChatReference {
  type: ChatReferenceType
  label: string
  value: string
}

/** 从回答工具栏引用的一条问答，作为下一轮追问的上下文 */
export interface QuoteRef {
  id: string
  label: string
  text: string
}

/** 行业知识库条目（config/knowledge/*.md） */
export interface KnowledgeItem {
  name: string
  title: string
  keywords: string[]
  summary: string
  auto?: boolean
}

/** 自动学习生成、等待人工审核的知识条目 */
export interface PendingKnowledgeItem extends KnowledgeItem {
  body: string
  created_at: string
  sources: string[]
}

export interface ChatRequest {
  question: string
  /** 后台流式会话 ID：断线重连与停止生成复用；为空时前端自动生成 */
  request_id?: string
  session_id?: string
  attachment_ids?: string[]
  /** 显式引用的技能名，命中时优先于关键词自动路由 */
  skill?: string
  references?: ChatReference[]
  /** 任务对话续开时，从上一段对话带入的最近上下文摘要 */
  context_seed?: string
  /** app = 软件内跳转产生的问题（看板下钻/评估试问）：通用回答不附投放域引导语 */
  source?: string
}

/** 当前模型上下文预算与自动压缩状态 */
export interface ContextMeta {
  window: number
  used_tokens: number
  history_tokens: number
  summary_tokens: number
  ratio: number
  turns: number
  compressed: boolean
  auto: boolean
  model: string
  compacting?: boolean
  seeded?: boolean
  seed_chars?: number
}

export interface ContextMessage {
  role: 'user' | 'assistant'
  text: string
}

export interface ContextCompactRequest {
  messages: ContextMessage[]
  task_name?: string
  task_code?: string
  max_chars?: number
}

export interface ContextCompactResponse {
  summary: string
  count: number
  model: string
  compressed: boolean
}

/** /chat/stream 的节点事件 */
export interface StreamNodeEvent {
  type?: 'node' | 'node_start'
  /** SSE 事件序号，断线重连后用于去重 */
  seq?: number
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
  /** 拒答标题（后端统一措辞），为空时前端用默认文案 */
  intent_title?: string
  /** 无意义输入（纯数字/符号等），用于展示“没看懂”而不是“超出范围” */
  invalid_question?: boolean
  /** 只给了时间/数字、缺指标，后端会反问澄清 */
  clarify_question?: boolean
  /** 域外问题已正常回答，末尾附投放分析引导 */
  general_answer?: boolean
  /** 命中的 MCP 外部工具服务名（如飞书），空表示未走外部工具链路 */
  mcp_server?: string
  /** 实际调用的 MCP 工具名 */
  mcp_tool?: string
  /** 对话动作：create_skill / create_task / 任务运行、启停、查看、改期 */
  action_type?:
    | 'create_skill'
    | 'create_task'
    | 'run_task'
    | 'enable_task'
    | 'disable_task'
    | 'view_task'
    | 'update_task'
    | ''
  action_name?: string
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
  /** 数据新鲜度提醒（滞后或区间超出截止日），非空时展示 */
  data_warning?: string
  anomalies: Anomaly[]
  period_changes?: PeriodChange[]
  /** 时间表达是否被明确识别；false 表示按默认最近 7 天兜底 */
  time_matched?: boolean
  /** 实际解析出的统计区间（ISO 日期），空表示未进入取数链路 */
  date_start?: string
  date_end?: string
  report: string
  /** 回答末尾的上下文追问，空表示本题不强行追问 */
  follow_up?: string
  /** 与追问配套的下一步问题标签，由后端按对话内容生成 */
  suggestions?: ExampleItem[]
  trace: TraceStep[]
  latency_ms: number
  model: string
  context_meta?: ContextMeta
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
  /** 视觉模型是否已配置；false 时图片解析不可用 */
  vision?: boolean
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
  /** 当前模型的上下文窗口（tokens） */
  llm_context_window: number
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
  /** 模型上下文窗口（tokens），自动压缩按它计算预算 */
  context_window: number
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

export interface TaskScript {
  version: number
  language: 'python'
  code: string
  file?: string
  date_rule: 'question' | 'fixed'
  date_start: string
  date_end: string
  columns: string[]
  source_question: string
  created_at: string
  validated_at: string
  sample_rows: number
  sample_report?: string
}

export type TaskExecutionMode = 'smart' | 'script'

export interface ScheduledTask {
  id: string
  /** 对话里使用的稳定短标识，例如 #1 */
  code: string
  /** 本地 mock 使用的顺序号；后端以 code 为准 */
  seq?: number
  name: string
  question: string
  frequency: 'daily' | 'weekdays' | 'weekly'
  weekday?: number
  time: string
  enabled: boolean
  next_run_at: string
  last_run_at: string
  /** 最近一次任务运行的追踪码，与后端 trace 日志 / 运行记录对应 */
  last_request_id?: string
  last_status: string
  last_error: string
  last_report: string
  last_latency_ms: number
  last_execution?: 'agent' | 'script' | 'script_fallback' | ''
  execution_mode?: TaskExecutionMode
  script?: TaskScript | null
  script_status?: 'ready' | 'failed' | ''
  script_error?: string
}

export interface ScheduledTaskPayload {
  name: string
  question: string
  frequency: 'daily' | 'weekdays' | 'weekly'
  weekday?: number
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

/* ---------- MCP 外部工具 ---------- */

/** MCP server 配置（GET/PUT /mcp/servers；env/headers 值为掩码，空串表示沿用已保存值） */
export interface McpServerProfile {
  name: string
  transport: 'stdio' | 'http'
  command: string
  args: string[]
  env: Record<string, string>
  url: string
  headers: Record<string, string>
  enabled: boolean
  timeout_sec: number
  allowed_tools: string[]
}

export interface McpServersResponse {
  items: McpServerProfile[]
}

/** 工具参数摘要（来自 server 的 input schema） */
export interface McpToolParam {
  name: string
  type: string
  description: string
  required: boolean
}

export interface McpToolBrief {
  name: string
  description: string
  params: McpToolParam[]
}

/** /mcp/servers/{name}/test 的返回 */
export interface McpTestResult {
  ok: boolean
  latency_ms: number
  tools: McpToolBrief[]
  error: string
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

/* ---------- 真实数据导入 ---------- */

export interface ImportedColumn {
  name: string
  type: string
  original: string
}

export interface ImportResult {
  table_name: string
  display_name: string
  row_count: number
  date_column: string | null
  columns: ImportedColumn[]
}

export interface ImportedTableItem {
  table_name: string
  display_name: string
  source_file: string
  row_count: number
  created_at: string
}

export interface ImportTablesResponse {
  items: ImportedTableItem[]
}

/* ---------- LLM 用量统计 ---------- */

export interface UsageDayItem {
  date: string
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  requests: number
}

export interface UsageSummary {
  days: number
  items: UsageDayItem[]
  today_tokens: number
  total_tokens: number
  requests: number
  note: string
}

/* ---------- 跨会话搜索 ---------- */

export interface SessionSearchItem {
  session_id: string
  title: string
  seq: number
  question: string
  answer: string
  created_at: string
}

export interface SessionSearchResponse {
  items: SessionSearchItem[]
}
