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
  threshold_op?: string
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

export type AttachmentKind = 'image' | 'video' | 'document'

export interface VideoMeta {
  duration_sec: number
  duration_text: string
  width?: number
  height?: number
  has_audio?: boolean
  frame_count?: number
  frame_times?: string[]
  recheck_frame_count?: number
  recheck_frame_times?: string[]
  model?: string
  model_id?: string
}

/** 本轮视觉重识别结果：用于更新用户气泡上的附件「已重新识别 · 第 N 轮」状态 */
export interface VisionRecheckUpdate {
  file_id: string
  filename: string
  kind?: string
  vision_rounds: number
  vision_updated_at?: string
  frame_times?: string[]
}

export interface VisionRecheckInfo {
  triggered?: number
  updated?: number
  failed?: number
  reused?: number
  updates?: VisionRecheckUpdate[]
}

export interface AttachmentVisionNote {
  question: string
  text: string
  updated_at: string
  round: number
  frame_times?: string[]
}

export interface AttachmentDetail {
  file_id: string
  filename: string
  kind: string
  text: string
  truncated: boolean
  visual_cache: string
  vision_rounds: number
  vision_updated_at: string
  visual_notes: AttachmentVisionNote[]
  video?: VideoMeta | null
}

export interface AttachmentMeta {
  id: string
  name: string
  size: number
  mime: string
  kind: AttachmentKind
  /** 后端解析后的 file_id；后续追问复用它，避免重复上传 */
  file_id?: string
  /** 已一键转为可查询数据表时的表名（如 imp_att_f_xxx） */
  table_name?: string
  /** 转为数据表后的总行数（用于引用展示） */
  table_rows?: number
  /** 图片会话内预览地址（blob URL），仅内存中存在，不落盘 */
  preview_url?: string
  /** 视频元信息（时长、关键帧数等），来自本地预检与后端解析 */
  video?: VideoMeta
  /** 多轮追问触发视觉重识别后的轮次（>1 时气泡显示「已重新识别」标记） */
  vision_rounds?: number
  vision_updated_at?: string
  /** 待上传的原始文件，仅内存中存在；刷新后不可恢复 */
  file?: File
}

/** /files/parse 的返回：file_id 用于 /chat 的 attachment_ids */
export interface ParsedAttachment {
  file_id: string
  filename: string
  kind: string
  row_count: number
  /** 视频解析返回的时长/关键帧等元信息 */
  video?: VideoMeta | null
  /** 图片视觉解析产生的扣费明细；非图片 / 单机 / 超管为 null */
  credit?: CreditUsage | null
}

/** /files/{file_id}/promote 的返回：表格附件转入 imp_ 数据表 */
export interface PromotedAttachment {
  file_id: string
  filename: string
  table_name: string
  display_name: string
  row_count: number
  columns?: { name: string; type: string; original: string }[]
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
  /** 是否启用（M11：自动知识停用后保留在库中但不参与问答引用） */
  enabled?: boolean
}

/** 自动学习生成、等待人工审核的知识条目 */
export interface PendingKnowledgeItem extends KnowledgeItem {
  body: string
  created_at: string
  sources: string[]
}

/** AI 整合方案中的一条知识：由一条或多条自动知识合并/优化而来 */
export interface KnowledgeConsolidateItem {
  name: string
  title: string
  keywords: string[]
  body: string
  summary: string
  source_names: string[]
  from_titles: string[]
  changed: boolean
}

/** AI 整合预览方案（不落盘，用户确认后再应用） */
export interface KnowledgeConsolidatePlan {
  items: KnowledgeConsolidateItem[]
  before_count: number
  after_count: number
  merged_groups: number
  removed_count: number
  updated_count: number
  unchanged_count: number
  changed: boolean
  model?: string
}

/** AI 整合应用结果 */
export interface KnowledgeConsolidateResult {
  ok: boolean
  before_count: number
  after_count: number
  removed: string[]
  updated: string[]
  unchanged: string[]
  backup: string
}

/** AI 外部学习额度状态：每 7 天最多 1 次，每个自然月最多 3 次 */
export interface KnowledgeWebLearnStatus {
  weekly_limit: number
  monthly_limit: number
  weekly_used: number
  monthly_used: number
  weekly_remaining: number
  monthly_remaining: number
  can_learn: boolean
  reason: string
  next_available_at: string
  next_available_text: string
  ready?: boolean
  setup_hint?: string
  /** true=联网检索获取外部资料；false=AI 凭自身知识推荐 GitHub/文章链接 */
  online?: boolean
  web_search_ready?: boolean
  running?: boolean
  /** 已发出暂停请求，等待当前步骤结束 */
  cancelling?: boolean
  /** 单次学习最长时长（秒，默认 3600=1 小时） */
  limit_seconds?: number
  elapsed_seconds?: number
  remaining_seconds?: number
  last_click_at?: string
  last_result?: {
    at?: string
    learned?: number
    pages_read?: number
    message?: string
    titles?: string[]
    status?: 'cancelled' | 'timeout' | string
  }
}

/** AI 外部学习执行结果 */
export interface KnowledgeWebLearnResult {
  ok: boolean
  learned: number
  items: { name: string; title: string; summary: string }[]
  mode?: 'online' | 'ai' | string
  queries?: string[]
  links: string[]
  sources_found: number
  pages_read: number
  message: string
  /** 被手动暂停或超过 1 小时强制退出 */
  cancelled?: boolean
  cancelled_reason?: 'cancelled' | 'timeout' | string
  quota: KnowledgeWebLearnStatus
}

/** 手动暂停 AI 学习的接口返回 */
export interface KnowledgeWebLearnCancelResult {
  ok: boolean
  message: string
  status: KnowledgeWebLearnStatus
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
  /** 回答模式：fast=快速（默认），deep=深度思考（仅最终作答阶段开启模型推理） */
  thinking_mode?: ThinkingMode
  /** 看板下钻携带的分析上下文：问题本身没有时间表达时按该区间统计 */
  analysis_context?: AnalysisContext
}

/**
 * 共享分析上下文：看板等页面下钻问数时携带的统计范围与当前筛选。
 * 后端随响应落库，刷新/换设备回看时回答卡片仍能识别本轮统计范围。
 */
export interface AnalysisContext {
  /** 统计开始日期（YYYY-MM-DD） */
  date_start?: string
  /** 统计结束日期（YYYY-MM-DD） */
  date_end?: string
  /** 数据源（如 ad_stat / 导入表） */
  data_source?: string
  /** 看板当前渠道筛选（douyin / kuaishou / xiaohongshu） */
  channel?: string
  /** 看板当前关注的计划名 */
  plan?: string
}

/** 回答模式：快速（不开启深度思考）/ 深度思考（更慢但归因更充分）/ 自动（按难度自行判断） */
export type ThinkingMode = 'fast' | 'deep' | 'auto'

/** 本轮思考过程：仅深度思考有 text，快速模式只有耗时 */
export interface ThinkingTrace {
  mode?: ThinkingMode
  text?: string
  chars?: number
  tokens?: number
  seconds?: number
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

/** 模型思考增量：深度思考模式下的推理过程 */
export interface StreamThinkingEvent {
  type: 'thinking'
  text: string
}

/** 正文增量：按 token 推送的回答文本 */
export interface StreamContentEvent {
  type: 'content'
  text: string
}

/** 工具调用过程：running → success / failed */
export interface StreamToolEvent {
  type: 'tool'
  id: string
  name: string
  args: string
  status: 'running' | 'success' | 'failed'
  summary: string
}

/** 重试/降级时要求前端清空已渲染的流式正文 */
export interface StreamResetEvent {
  type: 'reset'
}

export type StreamDeltaEvent =
  | StreamThinkingEvent
  | StreamContentEvent
  | StreamToolEvent
  | StreamResetEvent

export interface ChatResponse {
  request_id: string
  /** 本轮归属的会话 ID（服务端回传，前端持久化与续开依赖它） */
  session_id?: string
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
  /** 本轮用户显式引用的指标/数据表/技能/知识/任务（随回答落库，回看时还原气泡标签） */
  references?: ChatReference[]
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
  /** 看板下钻时携带的分析上下文（随响应落库，刷新后仍能识别统计范围） */
  analysis_context?: AnalysisContext
  /** SQL 实际引用的数据表（已通过校验的小写表名） */
  tables_used?: string[]
  /** 本次引用事实表的数据截止日（ISO 日期） */
  data_latest?: string
  /** 滚动窗口对齐等口径说明 */
  range_note?: string
  report: string
  /** 回答末尾的上下文追问，空表示本题不强行追问 */
  follow_up?: string
  /** 与追问配套的下一步问题标签，由后端按对话内容生成 */
  suggestions?: ExampleItem[]
  trace: TraceStep[]
  latency_ms: number
  model: string
  /** 实际作答的模型配置名（兜底接管时与 model 不同源） */
  answer_profile?: string
  /** 本轮回复由兜底模型生成 */
  fallback_used?: boolean
  /** 单轮处理超时被中止：report 里是已完成 / 未完成 / 预计耗时说明，回复「继续」可在下一轮接着处理 */
  timed_out?: boolean
  /** 单轮超时上限（秒） */
  timeout_sec?: number
  /** 本轮用户指出 AI 错误并自动沉淀纠错规则时的摘要（用于回答卡片“已记住”提示） */
  correction_learned?: {
    trigger?: string
    correct_behavior: string
    target_node?: string
    target_node_label?: string
  } | null
  /** 本轮实际注入提示词的纠错规则摘要（用于回答卡片“已应用”提示） */
  corrections_applied?: {
    id?: string
    trigger?: string
    correct_behavior: string
    target_node?: string
    target_node_label?: string
    source?: string
  }[]
  /** 链接内容分析：ok=true 表示至少成功抓取到一个链接正文 */
  link_lookup?: {
    ok?: boolean
    count?: number
    success_count?: number
    urls?: string[]
    links?: {
      url?: string
      final_url?: string
      ok?: boolean
      title?: string
      chars?: number
      error?: string
    }[]
  }
  /** 本轮回答引用的知识库条目（含 AI 外部学习自动启用的知识） */
  knowledge_refs?: {
    name: string
    title: string
    auto?: boolean
    sources?: string[]
    created_at?: string
    version?: string
  }[]
  /** 本轮引用技能的来源与版本（M11）：回答卡片标明「技能/知识」及出处 */
  skill_meta?: {
    name?: string
    title?: string
    auto?: boolean
    source?: string
    version?: string
  }
  /** 命中并执行的自定义流程信息（按用户教的步骤逐步执行时非空） */
  playbook?: { id?: string; name?: string; steps?: string[]; failed?: number }
  /** 联网检索结果：ok=true 表示本轮确实检索到外部资料 */
  web_lookup?: { ok?: boolean; provider?: string; count?: number; urls?: string[]; error?: string }
  /** AI 联网判定：need_web / query / reason / source，说明为什么联网或不联网 */
  web_decision?: {
    need_web?: boolean
    query?: string
    reason?: string
    source?: string
    search_enabled?: boolean
  }
  /** 本轮多轮视觉重识别结果（命中原图/缓存关键帧重新识别时返回） */
  vision_recheck?: VisionRecheckInfo
  /** 本轮回答模式与思考过程；deep/auto 时 answer 卡片展示可折叠的推理摘要 */
  thinking_mode?: ThinkingMode
  /** auto 落地后的实际模式（fast/deep）：用于如实告诉用户自动判断结果 */
  thinking_resolved?: 'fast' | 'deep'
  /** 自动模式判断依据（如「归因类问句、2 条异常」） */
  thinking_reason?: string
  reasoning?: ThinkingTrace
  context_meta?: ContextMeta
  /** 本轮积分扣费明细；单机模式 / 超级管理员不扣费时为 null */
  credit?: CreditUsage | null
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
  /** 技能内容版本（M11）：回答引用时展示来源与版本 */
  version?: string
  /** 待审核自动技能标记（列表 /skills/pending 返回） */
  pending?: boolean
  dir_name?: string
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

export interface SkillEditPayload {
  title?: string
  description?: string
  keywords?: string[]
  priority?: number
  guidance?: string
  enabled?: boolean
}

export interface SkillCreatePayload extends SkillEditPayload {
  name: string
}

export interface SkillVersionItem {
  version: string
  size: number
  created_at: string
  preview: string
}

export interface ShareAccessLog {
  at: string
  ip: string
  ua: string
}

export interface ShareLinkItem {
  token: string
  title: string
  owner_name?: string
  session_id: string
  created_at: string
  expires_at: string
  revoked: boolean
  revoked_at?: string
  views: number
  expired: boolean
  turn_count: number
  path: string
  /** 是否设置了访问密码 */
  protected?: boolean
  last_viewed_at?: string
  access_log?: ShareAccessLog[]
}

export interface PublicShareTurn {
  seq: number | null
  question: string
  answer: string
  created_at: string
}

export interface PublicShareResponse {
  title: string
  created_at: string
  expires_at: string
  views: number
  turns: PublicShareTurn[]
}

export interface HealthResponse {
  status: 'ok' | 'degraded'
  db: boolean
  llm: boolean
  embedding: boolean
  model: string
  /** 视觉模型是否已配置；false 时图片解析不可用 */
  vision?: boolean
  /** 视频读取模型是否已配置；false 时视频解析不可用 */
  video?: boolean
}

export interface ExampleItem {
  label: string
  question: string
  category?: string
  /** 建议稳定标识（M02）：由「标签+问题」内容哈希生成，采纳/忽略/跟踪按它归并 */
  id?: string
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
  /** 模型角色：引用 llm_models 中的配置名；留空表示沿用主模型 / 不启用 */
  llm_vision_profile: string
  /** 视频读取模型角色；留空表示沿用视觉模型 / 主模型 */
  llm_video_profile?: string
  llm_web_profile: string
  llm_fallback_profile: string
  /** 当前模型的上下文窗口（tokens） */
  llm_context_window: number
  /** 联网检索开关：开启后 AI 回复可调用外部实时信息 */
  web_search_enabled?: boolean
  /** 当前搜索源：bocha（博查）/ doubao（火山方舟） */
  web_search_provider?: string
  web_search_api_key_masked?: string
  /** 各搜索源已保存的密钥掩码 */
  web_search_keys_masked?: Record<string, string>
  web_search_configured?: boolean
  web_search_max_results?: number
  web_search_recency?: string
  web_search_doubao_model?: string
  /** 视觉模型名（图片解析用），空表示未配置 */
  vision_model: string
  vision_configured: boolean
  /** 视频读取当前生效模型名，空表示未配置 */
  video_model?: string
  video_configured?: boolean
  sql_timeout_sec: number
  sql_max_rows: number
  mysql_host: string
  mysql_port: number
  mysql_db: string
  /** 通知外发地址：只回显掩码，未配置时为空 */
  notify_webhook_masked?: string
  notify_webhook_configured?: boolean
  /** 通知外发总开关：关闭后站内通知照常记录，仅停止自动外发 */
  notify_webhook_enabled?: boolean
  /** 识别出的平台：wecom / feishu / dingtalk / generic */
  notify_webhook_platform?: string
  /** 真实巨量引擎 API 配置（数据源页面） */
  oceanengine_base_url?: string
  oceanengine_access_token_masked?: string
  oceanengine_access_token_configured?: boolean
  oceanengine_advertiser_id?: string
  oceanengine_timeout_sec?: number
  /** 哔哩哔哩商业化 MAPI（OAuth 2.0 + 自定义报表） */
  bilibili_base_url?: string
  bilibili_client_id?: string
  bilibili_client_secret_masked?: string
  bilibili_client_secret_configured?: boolean
  bilibili_redirect_uri?: string
  bilibili_access_token_masked?: string
  bilibili_access_token_configured?: boolean
  bilibili_refresh_token_masked?: string
  bilibili_refresh_token_configured?: boolean
  bilibili_token_expires_at?: string
  bilibili_refresh_expires_at?: string
  bilibili_account_ids?: string
  bilibili_subject_type?: string
  bilibili_subject_id?: string
  bilibili_scope?: string
  bilibili_timeout_sec?: number
  /** IM 双向机器人（通知推送） */
  im_bot_enabled?: boolean
  im_bot_verify_token_masked?: string
  im_bot_verify_token_configured?: boolean
  im_bot_reply_webhook_masked?: string
  im_bot_reply_webhook_configured?: boolean
  im_bot_allowed_users?: string
  im_bot_account_username?: string
  source?: 'backend' | 'browser'
}

/** 模型支持的能力：text 文本对话 / vision 图片视觉 / video 视频理解 */
export type ModelCapability = 'text' | 'vision' | 'video'

export interface ModelProfile {
  name: string
  /** 改名前的配置名，用于后端找回已保存的 API Key */
  original_name?: string
  base_url: string
  model: string
  timeout_sec: number
  /** 模型上下文窗口（tokens），自动压缩按它计算预算 */
  context_window: number
  /** 计费权重：1 = 按原始 tokens 计费，2 = 同样 tokens 扣 2 倍额度 */
  credit_weight?: number
  /** 该模型实际支持的能力；缺省按文本对话处理 */
  capabilities?: ModelCapability[]
  api_key?: string
  api_key_masked?: string
  configured?: boolean
}

export interface ModelListRequest {
  base_url: string
  api_key?: string
  /** 编辑已有配置时传原配置名，密钥留空则复用后端已保存的 Key */
  profile_name?: string
}

export interface ModelListResult {
  ok: boolean
  models: string[]
  error: string
  /** 服务商 /models 返回的能力元数据（模型 ID → 能力列表）；无元数据时为空对象 */
  capabilities?: Record<string, ModelCapability[]>
}

export interface SettingsUpdate {
  llm_base_url?: string
  llm_api_key?: string
  llm_model?: string
  llm_timeout_sec?: number
  llm_models?: ModelProfile[]
  llm_active_model?: string
  llm_vision_profile?: string
  llm_video_profile?: string
  llm_web_profile?: string
  llm_fallback_profile?: string
  web_search_enabled?: boolean
  web_search_provider?: string
  web_search_api_key?: string
  web_search_keys?: Record<string, string>
  web_search_max_results?: number
  web_search_recency?: string
  web_search_doubao_model?: string
  vision_model?: string
  sql_timeout_sec?: number
  sql_max_rows?: number
  mysql_host?: string
  mysql_port?: number
  mysql_db?: string
  /** 通知外发地址：留空表示不修改，传 "-" 表示清除 */
  notify_webhook_url?: string
  /** 通知外发总开关：关闭后保留地址，仅停止自动外发 */
  notify_webhook_enabled?: boolean
  /** 巨量引擎 API：令牌留空表示不修改，传 "-" 表示清除 */
  oceanengine_base_url?: string
  oceanengine_access_token?: string
  oceanengine_advertiser_id?: string
  oceanengine_timeout_sec?: number
  /** 哔哩哔哩 MAPI：密钥/令牌留空表示不修改，传 "-" 表示清除 */
  bilibili_base_url?: string
  bilibili_client_id?: string
  bilibili_client_secret?: string
  bilibili_redirect_uri?: string
  bilibili_access_token?: string
  bilibili_refresh_token?: string
  bilibili_account_ids?: string
  bilibili_subject_type?: string
  bilibili_subject_id?: string
  bilibili_scope?: string
  bilibili_timeout_sec?: number
  im_bot_enabled?: boolean
  im_bot_verify_token?: string
  im_bot_reply_webhook?: string
  im_bot_allowed_users?: string
  im_bot_account_username?: string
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

export type TaskExecutionMode = 'smart' | 'script' | 'sync' | 'demo'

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
  last_execution?: 'agent' | 'script' | 'script_fallback' | 'sync' | 'demo' | ''
  execution_mode?: TaskExecutionMode
  /** 数据同步配置（execution_mode=sync 时使用） */
  sync?: TaskSyncConfig | null
  /** 最近一次同步到的水位日期（YYYY-MM-DD） */
  sync_last_date?: string
  script?: TaskScript | null
  script_status?: 'ready' | 'failed' | ''
  script_error?: string
  /** 任务归属账号（管理员视图中区分任务属于哪个账号，M05） */
  owner_id?: string
  owner_name?: string
  /** 同名同频任务已存在：后端返回的是已有任务而不是新建记录 */
  duplicate?: boolean
}

/** 数据同步任务的配置：数据源适配器 + 目标表 + 回看窗口 */
export interface TaskSyncConfig {
  source: string
  table_name: string
  display_name?: string
  lookback_days?: number
}

export interface ScheduledTaskPayload {
  name: string
  question: string
  frequency: 'daily' | 'weekdays' | 'weekly'
  weekday?: number
  time: string
  enabled: boolean
  sync?: TaskSyncConfig | null
}

export interface TaskListResponse {
  items: ScheduledTask[]
}

/** /tasks/{id}/ai-fix 的返回：AI 诊断 + 后端实际执行的修复记录 */
export interface TaskFixResult {
  fixed: boolean
  action: 'start_mock_service' | 'repair_script' | 'retry_task' | 'manual' | 'none' | string
  diagnosis: string
  fix_summary: string
  suggestion: string
  actions: string[]
  retried: boolean
  ai_used?: boolean
  task: ScheduledTask
}

/** 回收站中的定时任务 */
export interface TrashedTask extends ScheduledTask {
  deleted_at: string
}

export interface TaskTrashResponse {
  items: TrashedTask[]
}

/** /settings/test 的入参：不传时测试当前激活模型 */
export interface SettingsTestRequest {
  profile_name?: string
  base_url?: string
  api_key?: string
  model?: string
  timeout_sec?: number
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

/** 内置 MCP 网关工具（/mcp/gateway/tools 与 /catalog，工具名统一以 _tool 结尾） */
export interface McpBuiltinTool {
  name: string
  description: string
  category: string
  category_label: string
  enabled: boolean
}

/* ---------- 数据看板 ---------- */

/* ---------- 预算建议 ---------- */
export interface BudgetSuggestion {
  plan_id: number
  plan_name: string
  channel: string
  channel_label: string
  budget: number
  action: 'reduce' | 'watch' | 'hold' | 'scale' | string
  action_label: string
  reasons: string[]
  impact: string[]
  metrics: { cost: number; leads: number; roi: number | null; cpl: number | null }
  previous_cost: number
  date_start: string
  date_end: string
}

export interface BudgetSuggestions {
  ok: boolean
  days: number
  date_start: string
  date_end: string
  roi_floor: number
  cpl_threshold: number
  summary: Record<string, number>
  items: BudgetSuggestion[]
  note: string
}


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
  /** 计划下创意数（M13） */
  creative_count?: number
}

export interface DashboardAnomaly {
  metric: string
  metric_label: string
  object: string
  value: number
  threshold: number
  threshold_op?: string
  /** consistency 表示口径不一致（计算值与公式不符），区别于阈值异常 */
  kind?: string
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
  /** 启用中的投放目标在当前区间的达成情况（后端未返回时为空数组） */
  targets?: TargetEvaluation[]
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
  /** 服务端持久化的置顶状态 */
  pinned?: boolean
  /** 会话归属账号（管理员查看全部会话时使用） */
  owner_id?: string
  owner_name?: string
  /** 归属账号角色，列表里据此渲染管理员/普通用户头像 */
  owner_role?: string
}

/** 会话列表范围：mine 只看自己，all 仅管理员可见全部账号 */
export type SessionScope = 'mine' | 'all'

/** 回收站会话（服务端软删除，保留 30 天） */
export interface SessionTrashItem {
  session_id: string
  title: string
  turn_count: number
  updated_at: string
  deleted_at: string
}

export interface SessionTrashResponse {
  items: SessionTrashItem[]
}

export interface SessionTurn {
  seq: number
  question: string
  rewritten: string
  answer: string
  sql: string
  intent: string
  created_at: string
  /** 该轮回答的追踪码；老数据可能为空 */
  request_id?: string
  /** 完整回答响应（数据库 response_json 还原）；老数据没有时前端用文本兜底 */
  response?: Partial<ChatResponse>
  /** 该轮回答的反馈状态（数据库 suggestion_feedback 还原） */
  feedback?: 'up' | 'down'
  feedback_reason?: string
}

export interface SessionListResponse {
  items: SessionSummary[]
  has_more?: boolean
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

/** 导入列映射项：原始列名 → 目标字段名，hit 为识别方式（dict/existing/identifier/fallback/custom） */
export interface ImportMappingItem {
  original: string
  name: string
  hit: string
}

/** 导入预览里的数据质量自检明细 */
export interface ImportPreviewQuality {
  data_rows: number
  date_start: string
  date_end: string
  missing_date_rows: number
  invalid_date_rows: number
  future_date_rows: number
  missing_days: number
  duplicate_rows: number
  invalid_numeric: { field: string; label: string; count: number }[]
  negative_values: { field: string; label: string; count: number }[]
}

/** 导入预览里的合并覆盖预估：目标表在这些日期已有多少行旧数据 */
export interface ImportPreviewOverlap {
  table_name: string
  rows: number
  dates: string[]
}

/** 导入前预览结果：多 Sheet、表头行建议、列映射建议、合计行检测与样例 */
/** 平台导出格式自动识别结果（导入预览时返回） */
export interface PlatformDetect {
  template_id: string
  label: string
  hint: string
  confidence: number
  alias_hits: number
  alias_total: number
  alias_rate: number
}

export interface ImportFilePreview {
  filename: string
  kind: string
  /** 平台导出格式识别（巨量千川/巨量引擎/腾讯/快手/通用） */
  platform_detect?: PlatformDetect
  sheets: { name: string }[]
  sheet: string
  header_row: number
  header_row_guessed: boolean
  raw_rows: (string | number | boolean | null)[][]
  columns: string[]
  mapping: ImportMappingItem[]
  sample_rows: (string | number | boolean | null)[][]
  row_count: number
  data_rows: number
  total_rows: number
  date_column: string | null
  /** 数据质量自检结果（旧后端可能不返回） */
  quality?: ImportPreviewQuality
  /** 合并导入覆盖旧数据预估（未指定平台/目标表或表不存在时为 null） */
  overlap?: ImportPreviewOverlap | null
  warnings: string[]
}

export interface ImportResult {
  table_name: string
  display_name: string
  platform: string
  /** 合并后表内总行数 */
  row_count: number
  /** 本次文件行数 */
  imported_rows: number
  /** 同日期被替换掉的旧行数 */
  replaced_rows: number
  date_column: string | null
  /** 本次覆盖的日期 YYYY-MM-DD */
  dates: string[]
  /** 是否新建了表 */
  created: boolean
  columns: ImportedColumn[]
  /** 导入后自动并入分析主表 ad_stat 的结果，可直接被问数命中 */
  fact?: {
    table: string
    platform?: string
    rows: number
    dates?: string[]
    plans?: number
    skipped?: boolean
    reason?: string
    error?: string
  }
}

export interface ImportedTableItem {
  table_name: string
  display_name: string
  source_file: string
  row_count: number
  platform: string
  last_import_at: string
  created_at: string
  /** 由对话附件转出的临时表（imp_att_*）：随原附件过期自动清理 */
  is_attachment?: boolean
}

export interface DataQualityIssue {
  code: string
  table: string
  severity: string
  title: string
  detail: string
}

export interface DataQualityResponse {
  issues: DataQualityIssue[]
  checked_at?: string
  today?: string
  notified?: number
  new_alerts?: number
  skipped?: boolean
  error?: string
}

export interface ImportTablesResponse {
  items: ImportedTableItem[]
}

/** 导入表预览：前 N 行原始数据（列名即表字段，labels 为字段名 -> 原始中文列头） */
export interface ImportPreview {
  table_name: string
  display_name: string
  row_count: number
  columns: string[]
  labels: Record<string, string>
  rows: Record<string, unknown>[]
}

/** 模拟数据生成结果 */
export interface DemoDataResult {
  plans: number
  creatives: number
  stats: number
  date_start: string
  date_end: string
  anomalies: string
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

/* ---------- 管理员运营看板 ---------- */

export interface OpsSummary {
  active_users: number
  active_sessions: number
  turns: number
  tokens: number
  credits_spent: number
  spent_tokens: number
  credit_calls: number
  good: number
  bad: number
  bad_rate: number | null
  followup_clicks: number
  followup_per_turn: number | null
  avg_latency_ms: number
  model_count: number
}

export interface OpsFollowupStats {
  clicks: number
  top_labels: { label: string; count: number; share: number }[]
  top_questions: { question: string; count: number }[]
}

export interface OpsUserRow {
  user_id: string
  username: string
  role: string
  turns: number
  tokens: number
  prompt_tokens: number
  completion_tokens: number
  credits_spent: number
  spent_tokens: number
  credit_calls: number
  active_sessions: number
  avg_latency_ms: number
  good: number
  bad: number
  bad_rate: number | null
  followup_clicks: number
  last_active: string
}

export interface OpsModelRow {
  model: string
  turns: number
  tokens: number
  prompt_tokens: number
  completion_tokens: number
  avg_latency_ms: number
  spent_tokens: number
  credits_spent: number
  credit_calls: number
  token_share: number
}

export interface OpsDailyRow {
  date: string
  turns: number
  tokens: number
  credits_spent: number
  active_users: number
  followup_clicks: number
}

export interface AdminOpsOverview {
  generated_at: string
  days: number
  credits_available: boolean
  feedback_available: boolean
  followups_available: boolean
  summary: OpsSummary
  followups: OpsFollowupStats
  users: OpsUserRow[]
  models: OpsModelRow[]
  daily: OpsDailyRow[]
}

/* ---------- 数据库备份与恢复演练 ---------- */

export interface BackupFileInfo {
  name: string
  size_bytes: number
  size_label: string
  created_at: string
  age_days: number
  age_hours: number
}

export interface BackupVerifyResult {
  ok: boolean
  filename: string
  size_bytes: number
  size_label: string
  checked_at: string
  full_scan: boolean
  message: string
}

export interface RestoreDrillRecord {
  id: string
  backup_file: string
  backup_size_bytes?: number
  result: 'success' | 'failed' | string
  duration_sec: number
  target_db: string
  stats_rows: number | null
  latest_date: string
  note: string
  operator_id: string
  operator_name: string
  created_at: string
}

export interface RestoreDrillPayload {
  backup_file: string
  result: 'success' | 'failed'
  duration_sec: number
  target_db: string
  note: string
  stats_rows: number | null
  latest_date: string
}

export interface BackupStatus {
  backup_dir: string
  backup_dir_exists: boolean
  level: 'ok' | 'warning' | 'danger' | string
  warnings: string[]
  count: number
  total_size_bytes: number
  total_size_label: string
  latest: BackupFileInfo | null
  backups: BackupFileInfo[]
  last_verify: BackupVerifyResult | null
  verifications: Record<string, BackupVerifyResult>
  drills: {
    items: RestoreDrillRecord[]
    total: number
    last_drill: RestoreDrillRecord | null
    last_success_at: string
    days_since_last_success: number | null
    overdue: boolean
    interval_days: number
  }
  stale_days: number
  generated_at: string
}

/* ---------- 用户长期记忆 ---------- */

export interface MemoryItem {
  id: string
  user_id: string
  content: string
  kind: 'preference' | 'profile' | 'instruction' | 'fact' | string
  importance: number
  source_session_id: string
  source_request_id: string
  created_at: string
  updated_at: string
  last_used_at: string | null
  expires_at: string | null
  deleted_at: string | null
}

export interface MemoryListResponse {
  items: MemoryItem[]
  count: number
  user_id: string
}

/* ---------- 纠错规则 ---------- */

export interface CorrectionRuleItem {
  id: string
  user_id: string
  scope: 'user' | 'global' | string
  trigger: string
  wrong_behavior: string
  correct_behavior: string
  examples: string
  target_node: string
  target_node_label: string
  enabled: boolean
  priority: number
  hit_count: number
  source: 'auto' | 'manual' | string
  source_session_id: string
  source_request_id: string
  created_at: string
  updated_at: string
  last_used_at: string | null
  editable: boolean
}

export interface CorrectionNodeOption {
  value: string
  label: string
}

export interface CorrectionRuleListResponse {
  items: CorrectionRuleItem[]
  count: number
  user_id: string
  can_manage_global: boolean
  nodes: CorrectionNodeOption[]
}

export interface CorrectionRulePayload {
  trigger?: string
  wrong_behavior?: string
  correct_behavior?: string
  examples?: string
  target_node?: string
  priority?: number
  enabled?: boolean
  scope?: 'user' | 'global'
}

/** 审计日志条目（/audit） */
export interface AuditLogItem {
  id: number
  user_id: string
  username: string
  method: string
  path: string
  action: string
  status_code: number
  request_id: string
  detail: unknown
  created_at: string
}

/** 回答反馈单条记录：对应 MySQL suggestion_feedback 表 */
export interface FeedbackRecord {
  id: number
  request_id: string
  /** 提交反馈的账号 ID（单机模式为 local，旧记录可能为空） */
  owner_id: string
  /** 提交反馈的账号用户名（后端按 owner_id 解析） */
  owner_name: string
  /** 提交反馈的账号角色：super_admin / admin / user */
  owner_role: string
  question: string
  answer: string
  suggestions: string[]
  rating: 'good' | 'bad' | string
  reason: string
  /** 建议质量人工标注：actionable=可执行 / vague=太空泛 / irrelevant=不适用 */
  advice_quality: string
  /** 是否照做：yes / no */
  adopted: string
  /** 照做后效果：better / flat / worse */
  outcome: string
  created_at: string
}

export interface FeedbackStats {
  enabled: boolean
  good: number
  bad: number
  advice_total: number
  actionable: number
  vague: number
  irrelevant: number
  /** 建议可执行率（0~1），未标注时为 null */
  actionable_rate: number | null
  adopted: number
  better: number
}

export interface FeedbackRecordsResponse extends FeedbackStats {
  total: number
  items: FeedbackRecord[]
  has_more: boolean
}

/** 回答质量看板：点踩原因分布 + 最近点踩样例 */
export interface QualityReasonStat {
  key: string
  label: string
  count: number
  ratio: number | null
}

export interface QualityRecentBad {
  id: number
  request_id: string
  question: string
  answer: string
  reason: string
  reason_category: string
  reason_label: string
  owner_name: string
  created_at: string
}

export interface QualityFeedbackMetrics {
  enabled: boolean
  good: number
  bad: number
  total: number
  good_rate: number | null
  bad_rate: number | null
  reasons: QualityReasonStat[]
  recent_bad: QualityRecentBad[]
}

export interface QualityNodeTime {
  node: string
  count: number
  avg_ms: number
  p95_ms: number
}

export interface QualityVisionRecheckMetrics {
  count: number
  updated: number
  triggered: number
  reused: number
  failure_count: number
  failure_rate: number
  avg_ms: number
  avg_tokens: number
}

export interface QualityTraceMetrics {
  enabled: boolean
  turns: number
  avg_ms: number
  p50_ms: number
  p95_ms: number
  fallback_count: number
  fallback_rate: number
  retry_count: number
  retry_rate: number
  cache_hits: number
  cache_hit_rate: number
  eval_fast_count: number
  shapes: Record<string, number>
  intents: Record<string, number>
  nodes: QualityNodeTime[]
  vision_recheck?: QualityVisionRecheckMetrics
}

export interface FollowupQualityStats {
  days: number
  clicks: number
  per_turn_rate?: number | null
  top_labels: { label: string; count: number; share: number }[]
  top_questions: { question: string; count: number }[]
  daily: { date: string; clicks: number }[]
}

export interface AnswerQualityReport {
  generated_at: string
  days: number
  feedback: QualityFeedbackMetrics
  trace: QualityTraceMetrics
  cache: { entries: number; max: number }
  followups: FollowupQualityStats
  labels: { shapes: Record<string, string>; nodes: Record<string, string> }
}

export interface EvalCaseSuggestion {
  case_type: 'normal' | 'anomaly' | 'unsafe' | 'out_of_scope'
  expected_check: string
  reason: string
}

export interface EvalCaseInput {
  question: string
  case_type: string
  expected_check: string
  expected_sql?: string
}

export interface EvalCaseSaved {
  case_id: number
  question: string
  expected_sql: string
  expected_check: string
  case_type: string
  created: boolean
  updated: boolean
}

export interface TraceDetailEntry {
  node: string
  elapsed_ms: number
  status: string
  summary: string
  note: string
  source: string
  shape: string
  model_name: string
  tokens: Record<string, number>
}

export interface TraceDetail {
  found: boolean
  request_id: string
  question?: string
  intent?: string
  answer_shape?: string
  model?: string
  latency_ms?: number
  slow_hint?: string
  slow_node?: string
  slow_node_ms?: number
  row_count?: number
  anomaly_count?: number
  retry_count?: number
  sql?: string
  usage?: Record<string, number>
  fallback?: boolean
  cache_hit?: boolean
  eval_fast?: boolean
  report_preview?: string
  trace: TraceDetailEntry[]
}

/* ---------- 账号体系 ---------- */

export type AuthRole = 'super_admin' | 'admin' | 'user'
export type AuthStatus = 'active' | 'disabled'

export interface AuthUser {
  id: string
  username: string
  role: AuthRole
  status: AuthStatus
  created_at: string
  last_login_at: string
  /** 当前可用积分（1 积分 = 10,000 tokens，100 万 token = 100 积分） */
  credits?: number
  /** 当前可用 token 数（积分 × 10,000 的原始整数） */
  credit_tokens?: number
  /** 超级管理员 / 单机模式不受积分限制，显示为「不限」 */
  credits_exempt?: boolean
  /** 累计已消耗积分 */
  total_used_credits?: number
  /** 仍在使用默认/弱口令或临时密码：仅作提醒（顶栏「建议改密」），不强制修改 */
  must_change_password?: boolean
  /** 所属组织（多租户基础） */
  org_id?: string
  /** 是否已开启 TOTP 二次验证 */
  mfa_enabled?: boolean
}

export interface OrgItem {
  id: string
  name: string
  created_at: string
  user_count: number
}

export interface MfaSetupResponse {
  secret: string
  otpauth_uri: string
  manual_entry_key: string
}

export interface AuthConfig {
  auth_enabled: boolean
  captcha_ttl_sec: number
  token_ttl_hours: number
  /** 是否开放登录页自助注册 */
  register_enabled?: boolean
  /** 注册赠送积分（默认 10） */
  register_bonus_credits?: number
  /** 注册是否需要邀请码（后端配置了 AUTH_REGISTER_INVITE_CODE 时为 true） */
  register_invite_required?: boolean
  /** 1 积分对应的 token 数（默认 10,000） */
  tokens_per_credit?: number
  /** 密码策略：最小长度（默认 6）与是否需要字母+数字组合 */
  password_min_length?: number
  password_require_complexity?: boolean
  /** 本轮部署标识：变化即代表重新部署过，前端会重新展示一次新手引导 */
  deploy_id?: string
}

/** 单轮 AI 对话的积分扣费明细（随 chat / stream 最终结果回传） */
export interface CreditUsage {
  charged_tokens: number
  charged_credits: number
  balance_tokens: number | null
  credits: number | null
  exempt: boolean
}

/** 当前账号积分余额（/auth/credits/me） */
export interface CreditBalance {
  user_id: string
  tokens_per_credit: number
  balance_tokens: number
  credits: number
  total_granted_credits: number
  total_used_credits: number
  exempt: boolean
  unlimited?: boolean
  low_balance?: boolean
  low_balance_threshold_credits?: number
}

export type CreditLogKind = 'register' | 'grant' | 'deduct'

export interface CreditLogItem {
  id: string
  user_id: string
  user_name?: string
  kind: CreditLogKind
  delta_tokens: number
  delta_credits: number
  balance_after: number
  balance_after_credits: number
  operator_id: string
  operator_name: string
  note: string
  request_id: string
  created_at: string
  model?: string
  prompt_tokens?: number
  completion_tokens?: number
  weight?: number
}

export interface CreditMonthlyModelItem {
  model: string
  count: number
  spent_tokens: number
  spent_credits: number
  prompt_tokens: number
  completion_tokens: number
  /** 该模型当月流水的平均计费权重（0 表示旧流水未记录权重） */
  avg_weight?: number
}

export interface CreditMonthlyUserItem {
  user_id: string
  username: string
  count: number
  spent_tokens: number
  spent_credits: number
  prompt_tokens: number
  completion_tokens: number
}

export interface CreditMonthlySummary {
  month: string
  user_id: string
  spent_tokens: number
  spent_credits: number
  prompt_tokens: number
  completion_tokens: number
  /** 当月扣费调用次数合计 */
  calls?: number
  by_model: CreditMonthlyModelItem[]
  /** 全站视角下的用户消耗排行（最多 20 名） */
  by_user?: CreditMonthlyUserItem[]
}

export interface CreditMeResponse {
  balance: CreditBalance
  logs: CreditLogItem[]
  monthly?: CreditMonthlySummary
}

export interface CaptchaResponse {
  captcha_id: string
  svg: string
  expires_in: string | number
}

export interface LoginPayload {
  username: string
  password: string
  captcha_id: string
  captcha_code: string
  mfa_code?: string
}

export interface LoginResponse {
  token: string
  user: AuthUser
  /** 该账号是否首次成功登录（用于首次登录展示新手指引） */
  first_login?: boolean
}

export interface AuthMeResponse {
  user: AuthUser
}

export interface AuthUserCreatePayload {
  username: string
  password: string
  role: AuthRole
  org_id?: string
  /** 创建时直接分配的初始积分（可选） */
  initial_credits?: number
}

export interface RegisterPayload {
  username: string
  password: string
  captcha_id: string
  captcha_code: string
  invite_code?: string
}

export interface AuthUserUpdatePayload {
  role?: AuthRole
  status?: AuthStatus
  password?: string
  org_id?: string
}

/* ---------- 投放目标 / 预算与达成率 ---------- */

export interface TargetItem {
  id: string
  name: string
  description: string
  metric: string
  op: string
  target_value: number
  scope_type: string
  scope_value: string
  period_type: string
  start_date: string | null
  end_date: string | null
  note: string
  enabled: boolean
  created_at: string
  updated_at: string
}

export interface TargetEvaluation {
  id: string
  name: string
  metric: string
  metric_label: string
  unit: string
  op: string
  target_value: number
  target_text: string
  scope_type: string
  scope_value: string
  scope_label: string
  period_type: string
  period_label: string
  period_start: string
  period_end: string
  note: string
  actual: number | null
  actual_text: string
  achieved: boolean
  status: 'achieved' | 'behind' | 'no_data' | 'error' | string
  pct: number | null
  gap_value: number | null
  gap_text: string
  data_end: string | null
  /** 按当前节奏线性外推的周期末预测；无数据时为 null */
  projection?: TargetTrendProjection | null
}

export interface TargetOption {
  value: string
  label: string
  unit?: string
  default_op?: string
}

export interface TargetsOverview {
  targets: TargetItem[]
  metrics: { value: string; label: string; unit: string; default_op: string }[]
  ops: TargetOption[]
  scopes: TargetOption[]
  periods: TargetOption[]
  channels: TargetOption[]
}

export interface TargetPayload {
  name?: string
  metric: string
  op: string
  target_value: number
  scope_type: string
  scope_value?: string
  period_type: string
  start_date?: string | null
  end_date?: string | null
  note?: string
  enabled?: boolean
}

/* ---------- 业务指标主动巡检 ---------- */

export interface MetricAlertRule {
  id: string
  name: string
  description: string
  metric: string
  op: string
  threshold: number
  scope_type: string
  scope_value: string
  consecutive_days: number
  enabled: boolean
  created_at: string
  updated_at: string
}

export interface MetricAlertBreach {
  rule_id: string
  rule_name: string
  metric: string
  metric_label: string
  op: string
  threshold: number
  threshold_text: string
  scope_type: string
  scope_value: string
  object_name: string
  data_date: string
  streak: number
  value: number | null
  value_text: string
  message: string
  alerted?: boolean
}

export interface MetricAlertLastResult {
  checked_at: string
  today?: string
  data_date: string
  breaches: MetricAlertBreach[]
  notified: number
  new_count?: number
  rule_count?: number
  error?: string
  skipped?: boolean
}

export interface MetricAlertHistoryItem {
  checked_at: string
  data_date: string
  breach_count: number
  notified: number
  messages: string[]
  error?: string
}

export interface MetricAlertsOverview {
  rules: MetricAlertRule[]
  last_result: MetricAlertLastResult | null
  history: MetricAlertHistoryItem[]
  metrics: { value: string; label: string; unit: string }[]
  ops: { value: string; label: string }[]
  scopes: { value: string; label: string }[]
  channels: { value: string; label: string }[]
}

export interface MetricAlertPayload {
  name?: string
  metric: string
  op: string
  threshold: number
  scope_type: string
  scope_value?: string
  consecutive_days: number
  enabled?: boolean
}

/* ---------- 定时投放简报（日报 / 周报） ---------- */

export interface DigestSubscription {
  enabled: boolean
  frequency: string
  time: string
  weekday: number
}

export interface DigestOption {
  value: string | number
  label: string
}

export interface DigestResult {
  ok: boolean
  title: string
  detail: string
  frequency?: string
  frequency_label?: string
  start_date?: string
  end_date?: string
  sent_at?: string
  notified_count?: number
  generated_at?: string
}

export interface DigestHistoryItem {
  sent_at: string
  date: string
  title: string
  frequency: string
  notified_count: number
}

export interface DigestOverview {
  subscription: DigestSubscription
  frequencies: DigestOption[]
  weekdays: DigestOption[]
  last_result: DigestResult | null
  last_sent_date: string
  history: DigestHistoryItem[]
}

export interface DigestSubscriptionPayload {
  enabled: boolean
  frequency: string
  time: string
  weekday: number
}

/* ---------- 目标达成趋势 ---------- */

export interface TargetTrendPoint {
  date: string
  actual: number
  actual_text: string
  pct: number | null
  achieved: boolean
}

export interface TargetTrendProjection {
  days_total: number
  days_elapsed: number
  days_left: number
  value: number
  value_text: string
  pct: number | null
  will_achieve: boolean
  finished: boolean
  text: string
}

export interface TargetTrend {
  id: string
  name: string
  metric: string
  metric_label: string
  unit: string
  op: string
  target_value: number
  target_text: string
  period_type: string
  period_label: string
  period_start: string
  period_end: string
  scope_type: string
  scope_value: string
  scope_label: string
  points: TargetTrendPoint[]
  projection: TargetTrendProjection | null
}

/* ---------- 导入批次记录与撤销 ---------- */

export interface ImportBatchItem {
  id: string
  created_at: string
  operator: string
  filename: string
  sheet_name: string
  table_name: string
  display_name: string
  platform: string
  mode: string
  mode_label: string
  imported_rows: number
  replaced_rows: number
  total_rows: number
  dates: string[]
  has_backup: boolean
  can_undo: boolean
  undo_reason: string
  undone: boolean
  undone_at: string
}

export interface ImportBatchUndoResult {
  ok: boolean
  batch_id: string
  table_name: string
  mode: string
  mode_label: string
  removed_rows: number
  restored_rows: number
  dates: string[]
  undone_at: string
}
