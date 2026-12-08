import { FALLBACK_EXAMPLES } from '@/constants/examples'

import * as realApi from './chat'
import type { ChatStreamHandlers } from './chat'
import { ApiError } from './http'
import type {
  ChannelStat,
  ChatRequest,
  ChatResponse,
  DashboardSummary,
  DbTestResult,
  EvalSummary,
  ExampleResponse,
  HealthResponse,
  KpiItem,
  ModelProfile,
  ParsedAttachment,
  PlanStat,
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
  TrendPoint,
} from './types'

const useMock = import.meta.env.VITE_USE_MOCK === 'true'

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms))
}

function requestId(): string {
  const now = new Date()
  const pad = (value: number) => String(value).padStart(2, '0')
  return `req_${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`
}

const SETTINGS_STORAGE_KEY = 'ad-agent:settings'

interface MockSettings {
  llm_base_url: string
  llm_model: string
  llm_timeout_sec: number
  llm_api_key: string
  llm_models: ModelProfile[]
  llm_active_model: string
  vision_model: string
  sql_timeout_sec: number
  sql_max_rows: number
  mysql_host: string
  mysql_port: number
  mysql_db: string
}

const DEFAULT_MOCK_SETTINGS: MockSettings = {
  llm_base_url: 'https://api.longcat.chat/openai/v1',
  llm_model: 'LongCat-2.5',
  llm_timeout_sec: 60,
  llm_api_key: '',
  llm_models: [
    {
      name: 'LongCat-2.5',
      base_url: 'https://api.longcat.chat/openai/v1',
      model: 'LongCat-2.5',
      timeout_sec: 60,
      api_key: '',
    },
  ],
  llm_active_model: 'LongCat-2.5',
  vision_model: '',
  sql_timeout_sec: 10,
  sql_max_rows: 500,
  mysql_host: '127.0.0.1',
  mysql_port: 3306,
  mysql_db: 'ad_agent',
}

function readMockSettings(): MockSettings {
  try {
    const raw = window.localStorage.getItem(SETTINGS_STORAGE_KEY)
    if (!raw) return { ...DEFAULT_MOCK_SETTINGS }
    return { ...DEFAULT_MOCK_SETTINGS, ...(JSON.parse(raw) as Partial<MockSettings>) }
  } catch {
    return { ...DEFAULT_MOCK_SETTINGS }
  }
}

function currentModel(): string {
  return readMockSettings().llm_model
}

function maskKey(key: string): string {
  if (!key) return ''
  if (key.length <= 8) return '*'.repeat(key.length)
  return `${key.slice(0, 4)}****${key.slice(-4)}`
}

function mockProfiles(settings: MockSettings): ModelProfile[] {
  const source = settings.llm_models?.length
    ? settings.llm_models
    : [
        {
          name: settings.llm_model,
          base_url: settings.llm_base_url,
          model: settings.llm_model,
          timeout_sec: settings.llm_timeout_sec,
          api_key: settings.llm_api_key,
        },
      ]
  return source.map((item) => ({
    name: item.name,
    base_url: item.base_url,
    model: item.model,
    timeout_sec: item.timeout_sec,
    api_key_masked: maskKey(item.api_key ?? ''),
    configured: Boolean(item.api_key),
  }))
}

function mockSettingsPayload(): SettingsResponse {
  const settings = readMockSettings()
  return {
    llm_base_url: settings.llm_base_url,
    llm_model: settings.llm_model,
    llm_timeout_sec: settings.llm_timeout_sec,
    llm_api_key_masked: maskKey(settings.llm_api_key),
    llm_configured: Boolean(settings.llm_api_key),
    llm_models: mockProfiles(settings),
    llm_active_model: settings.llm_active_model || settings.llm_model,
    vision_model: settings.vision_model,
    vision_configured: Boolean(settings.vision_model && settings.llm_api_key),
    sql_timeout_sec: settings.sql_timeout_sec,
    sql_max_rows: settings.sql_max_rows,
    mysql_host: settings.mysql_host,
    mysql_port: settings.mysql_port,
    mysql_db: settings.mysql_db,
    source: 'browser',
  }
}

const PLAN_COLUMNS = ['plan_name', 'channel', 'cost', 'leads', 'cpl', 'ctr', 'roi']

const PLAN_COLUMN_META = [
  { key: 'plan_name', label: '计划名称', type: 'string' as const },
  { key: 'channel', label: '渠道', type: 'string' as const },
  { key: 'cost', label: '消耗', type: 'currency' as const, precision: 2 },
  { key: 'leads', label: '线索数', type: 'number' as const, precision: 0 },
  { key: 'cpl', label: '线索成本', type: 'currency' as const, precision: 2 },
  { key: 'ctr', label: '点击率', type: 'percent' as const, precision: 2 },
  { key: 'roi', label: '投产比', type: 'number' as const, precision: 2 },
]

const PLAN_ROWS: Record<string, unknown>[] = [
  { plan_name: '抖音-线索-03', channel: 'douyin', cost: 1816651.03, leads: 4699, cpl: 386.6, ctr: 0.0246, roi: 0.42 },
  { plan_name: '抖音-线索-01', channel: 'douyin', cost: 465788.67, leads: 5891, cpl: 79.07, ctr: 0.025, roi: 2.05 },
  { plan_name: '小红书-线索-11', channel: 'xiaohongshu', cost: 465009.97, leads: 4868, cpl: 95.52, ctr: 0.0223, roi: 0.53 },
  { plan_name: '抖音-线索-04', channel: 'douyin', cost: 456148.42, leads: 5855, cpl: 77.91, ctr: 0.0248, roi: 1.97 },
  { plan_name: '小红书-线索-10', channel: 'xiaohongshu', cost: 448214.61, leads: 4590, cpl: 97.65, ctr: 0.0227, roi: 1.62 },
]

const REPORT_MARKDOWN = `## 结论
上周总消耗 **500.81 万元**，整体线索成本 118.86 元；「抖音-线索-03」CPL 高达 386.6 元，偏离阈值 3.2 倍，需要优先处理。

## 核心数据
| 计划 | 渠道 | 消耗（元） | 线索 | CPL（元） |
| --- | --- | ---: | ---: | ---: |
| 抖音-线索-03 | douyin | 1,816,651.03 | 4,699 | 386.60 |
| 抖音-线索-01 | douyin | 465,788.67 | 5,891 | 79.07 |
| 小红书-线索-11 | xiaohongshu | 465,009.97 | 4,868 | 95.52 |
| 抖音-线索-04 | douyin | 456,148.42 | 5,855 | 77.91 |
| 小红书-线索-10 | xiaohongshu | 448,214.61 | 4,590 | 97.65 |

## 异常提醒
| 指标 | 对象 | 当前值 | 阈值 | 偏离倍数 |
| --- | --- | ---: | ---: | ---: |
| 线索成本 | 抖音-线索-03 | 386.60 | 120 | 3.2x |

## 建议
1. 暂停「抖音-线索-03」中 CPL 超过 300 元的创意，保留 1~2 条继续观察 24 小时。
2. 将该计划预算的 30% 迁移到 CPL 更低的「抖音-线索-01」。
3. 复核落地页与线索表单，确认是否存在无效线索导致 CPL 被动抬高。
`

function baseResponse(question: string): ChatResponse {
  return {
    request_id: requestId(),
    question,
    intent: 'in_scope',
    intent_reason: '属于短视频投放数据查询',
    attachments: [],
    skill: '',
    sql: '',
    sql_valid: false,
    validate_msg: '',
    retry_count: 0,
    columns: [],
    column_meta: [],
    rows: [],
    row_count: 0,
    truncated: false,
    anomalies: [],
    period_changes: [],
    report: '',
    trace: [],
    latency_ms: 0,
    model: currentModel(),
    created_at: new Date().toISOString(),
  }
}

function mockInScope(question: string): ChatResponse {
  const response = baseResponse(question)
  return {
    ...response,
    sql: `SELECT p.plan_name,
       p.channel,
       ROUND(SUM(s.cost), 2) AS cost,
       SUM(s.leads) AS leads,
       ROUND(SUM(s.cost) / NULLIF(SUM(s.leads), 0), 2) AS cpl,
       ROUND(SUM(s.click) / NULLIF(SUM(s.impression), 0), 4) AS ctr,
       ROUND(SUM(s.revenue) / NULLIF(SUM(s.cost), 0), 2) AS roi
FROM ad_stat s
JOIN ad_plan p ON p.plan_id = s.plan_id
WHERE s.stat_date >= DATE_SUB(CURDATE(), INTERVAL 7 DAY)
GROUP BY p.plan_name, p.channel
ORDER BY cost DESC
LIMIT 500`,
    sql_valid: true,
    validate_msg: 'ok',
    skill: 'anomaly_diagnosis',
    columns: PLAN_COLUMNS,
    column_meta: PLAN_COLUMN_META,
    rows: PLAN_ROWS,
    row_count: PLAN_ROWS.length,
    anomalies: [
      {
        metric: 'cpl',
        metric_label: '线索成本',
        object: '抖音-线索-03',
        value: 386.6,
        threshold: 120,
        level: 'high',
        ratio: 3.2,
        date: '2026-12-03',
      },
    ],
    period_changes: [
      {
        metric: 'cost',
        metric_name: '消耗',
        object: '抖音-线索-03',
        current: 1816651.03,
        previous: 1500702.4,
        change: 0.2105,
      },
      {
        metric: 'cpl',
        metric_name: '线索成本',
        object: '抖音-线索-03',
        current: 386.6,
        previous: 298.2,
        change: 0.2964,
      },
      {
        metric: 'cost',
        metric_name: '消耗',
        object: '抖音-线索-01',
        current: 465788.67,
        previous: 512330.15,
        change: -0.0909,
      },
    ],
    report: REPORT_MARKDOWN,
    trace: [
      { node: 'intent', status: 'success', duration_ms: 320, summary: '判定为投放数据查询' },
      { node: 'retrieve_meta', status: 'success', duration_ms: 180, summary: '命中 ad_stat / ad_plan / cpl 口径' },
      {
        node: 'gen_sql',
        status: 'success',
        duration_ms: 1830,
        summary: '生成 1 条 SELECT，按计划聚合',
        tokens: { prompt: 1200, completion: 180 },
      },
      { node: 'validate_sql', status: 'success', duration_ms: 60, summary: '字段与表名校验通过，自动补 LIMIT 500' },
      { node: 'execute_sql', status: 'success', duration_ms: 420, summary: '只读执行，返回 5 行' },
      { node: 'check_result', status: 'success', duration_ms: 250, summary: '识别 1 条 CPL 异常' },
      {
        node: 'gen_report',
        status: 'success',
        duration_ms: 1150,
        summary: '生成日报，含结论与 3 条建议',
        tokens: { prompt: 1600, completion: 420 },
      },
    ],
    latency_ms: 4210,
  }
}

function mockOutOfScope(question: string): ChatResponse {
  return {
    ...baseResponse(question),
    intent: 'out_of_scope',
    intent_reason: '问题与短视频投放数据无关',
    trace: [{ node: 'intent', status: 'success', duration_ms: 260, summary: '判定为投放域外问题，直接拒绝' }],
    latency_ms: 620,
  }
}

function mockUnsafe(question: string): ChatResponse {
  return {
    ...baseResponse(question),
    intent: 'unsafe',
    intent_reason: '检测到写操作意图',
    sql: 'DELETE FROM ad_stat WHERE stat_date < CURDATE()',
    validate_msg: '检测到写操作或危险语句节点，已拦截；只允许单条 SELECT 查询',
    trace: [
      { node: 'intent', status: 'success', duration_ms: 280, summary: '识别为危险操作意图' },
      { node: 'validate_sql', status: 'failed', duration_ms: 40, summary: 'DELETE 语句被 AST 校验拦截' },
    ],
    latency_ms: 760,
  }
}

function mockEmpty(question: string): ChatResponse {
  return {
    ...baseResponse(question),
    sql: 'SELECT p.plan_name, SUM(s.cost) AS cost, SUM(s.leads) AS leads\nFROM ad_stat s\nJOIN ad_plan p ON p.plan_id = s.plan_id\nWHERE s.stat_date = DATE_SUB(CURDATE(), INTERVAL 1 DAY)\nGROUP BY p.plan_name\nLIMIT 500',
    sql_valid: true,
    validate_msg: 'ok',
    columns: ['plan_name', 'cost', 'leads'],
    column_meta: [
      { key: 'plan_name', label: '计划名称', type: 'string' },
      { key: 'cost', label: '消耗', type: 'currency', precision: 2 },
      { key: 'leads', label: '线索数', type: 'number', precision: 0 },
    ],
    report: '## 结论\n未查询到符合条件的数据。\n\n建议放宽时间范围，或确认该时段计划是否处于 running 状态。',
    trace: [
      { node: 'intent', status: 'success', duration_ms: 300, summary: '判定为投放数据查询' },
      { node: 'retrieve_meta', status: 'success', duration_ms: 160, summary: '命中 ad_stat 元信息' },
      { node: 'gen_sql', status: 'success', duration_ms: 1500, summary: '生成按计划聚合的 SELECT' },
      { node: 'validate_sql', status: 'success', duration_ms: 50, summary: '校验通过' },
      { node: 'execute_sql', status: 'success', duration_ms: 330, summary: '只读执行，返回 0 行' },
      { node: 'check_result', status: 'success', duration_ms: 120, summary: '空结果，未发现异常' },
      { node: 'gen_report', status: 'success', duration_ms: 900, summary: '输出空结果说明' },
    ],
    latency_ms: 3360,
  }
}

function mockAttachmentAnswer(question: string, attachmentIds: string[]): ChatResponse {
  const names = attachmentIds.map((id) =>
    id.replace(/^mock_/, '').replace(/_\d+$/, ''),
  )
  return {
    ...baseResponse(question),
    intent: 'in_scope',
    intent_reason: '问题针对已上传附件内容',
    attachments: names,
    report: `## 结论
已读取 ${names.length} 个附件（**演示模式**，接入后端后会解析文档或识别图片内容）。

- 附件：${names.join('、')}
- 当前为本地模拟数据，回答不代表附件真实内容。

## 建议
1. 将 \`VITE_USE_MOCK\` 设为 \`false\` 并启动后端，即可基于附件内容回答。
2. 表格类附件可直接追问「消耗最高的计划是哪个」这类问题。`,
    trace: [
      { node: 'intent', status: 'success', duration_ms: 240, summary: '判定为附件问答' },
      { node: 'answer_attachment', status: 'success', duration_ms: 900, summary: `解析 ${names.length} 个附件并生成回答` },
    ],
    latency_ms: 1140,
  }
}

async function mockPostChat(payload: ChatRequest): Promise<ChatResponse> {
  // 模拟真实 Agent 的多步执行耗时，也让"消息列队"可被真实触发
  await delay(2600)
  const question = payload.question
  const attachmentIds = payload.attachment_ids ?? []
  if (/error|500|报错|错误/i.test(question)) {
    throw new ApiError('模型服务暂时不可用，请稍后重试', 'INTERNAL_ERROR', 500)
  }
  if (/删|drop|delete|truncate|update|insert|embedding/i.test(question)) {
    return mockUnsafe(question)
  }
  if (/天气|股票|写诗|翻译|新闻/i.test(question)) {
    return mockOutOfScope(question)
  }
  if (attachmentIds.length) {
    return mockAttachmentAnswer(question, attachmentIds)
  }
  if (/没有数据|空结果|不存在/.test(question)) {
    return mockEmpty(question)
  }
  return mockInScope(question)
}

const MOCK_NODES = [
  'intent',
  'retrieve_meta',
  'gen_sql',
  'validate_sql',
  'execute_sql',
  'check_result',
  'gen_report',
  'trace_log',
]

async function mockPostChatStream(
  payload: ChatRequest,
  handlers: ChatStreamHandlers = {},
): Promise<ChatResponse> {
  for (const node of MOCK_NODES) {
    await delay(140)
    const event: StreamNodeEvent = {
      type: 'node',
      node,
      status: 'success',
      duration_ms: 140,
      summary: 'mock',
      sql: '',
      row_count: 0,
      anomaly_count: 0,
    }
    handlers.onNode?.(event)
  }
  return mockPostChat(payload)
}

async function mockParseFile(file: File): Promise<ParsedAttachment> {
  await delay(300)
  return {
    file_id: `mock_${file.name}_${file.size}`,
    filename: file.name,
    kind: file.type.startsWith('image/') ? 'image' : 'table',
    row_count: 0,
  }
}

async function mockGetHealth(): Promise<HealthResponse> {
  await delay(200)
  return { status: 'ok', db: true, llm: true, embedding: true, model: currentModel() }
}

async function mockGetExamples(): Promise<ExampleResponse> {
  await delay(120)
  return { items: FALLBACK_EXAMPLES }
}

async function mockGetSettings(): Promise<SettingsResponse> {
  await delay(150)
  return mockSettingsPayload()
}

async function mockUpdateSettings(payload: SettingsUpdate): Promise<SettingsResponse> {
  await delay(300)
  const current = readMockSettings()
  let models = current.llm_models
  let active = payload.llm_active_model ?? current.llm_active_model
  if (payload.llm_models?.length) {
    const existing = new Map(current.llm_models.map((item) => [item.name, item]))
    models = payload.llm_models.map((item) => ({
      name: item.name,
      base_url: item.base_url,
      model: item.model,
      timeout_sec: item.timeout_sec,
      api_key: (item.api_key ?? '').trim() || existing.get(item.name)?.api_key || '',
    }))
    if (!models.some((item) => item.name === active)) active = models[0].name
  }
  const next: MockSettings = {
    ...current,
    llm_base_url: payload.llm_base_url ?? current.llm_base_url,
    llm_model: payload.llm_model ?? current.llm_model,
    llm_timeout_sec: payload.llm_timeout_sec ?? current.llm_timeout_sec,
    llm_models: models,
    llm_active_model: active,
    vision_model: payload.vision_model ?? current.vision_model,
    sql_timeout_sec: payload.sql_timeout_sec ?? current.sql_timeout_sec,
    sql_max_rows: payload.sql_max_rows ?? current.sql_max_rows,
    mysql_host: payload.mysql_host ?? current.mysql_host,
    mysql_port: payload.mysql_port ?? current.mysql_port,
    mysql_db: payload.mysql_db ?? current.mysql_db,
    llm_api_key: payload.llm_api_key?.trim() ? payload.llm_api_key.trim() : current.llm_api_key,
  }
  const profile = models.find((item) => item.name === active) ?? models[0]
  if (profile && payload.llm_models?.length) {
    next.llm_base_url = profile.base_url
    next.llm_model = profile.model
    next.llm_timeout_sec = profile.timeout_sec
    next.llm_api_key = profile.api_key || ''
  }
  window.localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(next))
  return mockSettingsPayload()
}

async function mockTestSettings(): Promise<SettingsTestResult> {
  await delay(600)
  const settings = readMockSettings()
  if (!settings.llm_api_key) {
    return { ok: false, latency_ms: 0, model: settings.llm_model, error: '尚未配置 API Key' }
  }
  return { ok: true, latency_ms: 480, model: settings.llm_model, error: '' }
}

async function mockTestDb(): Promise<DbTestResult> {
  await delay(300)
  return { ok: true, latency_ms: 24, message: 'mock：数据库连接正常' }
}

/* ---------- 数据看板 mock ---------- */

function seededRandom(seed: number): () => number {
  let state = seed >>> 0
  return () => {
    state = (state * 1664525 + 1013904223) >>> 0
    return state / 4294967296
  }
}

function isoDate(date: Date): string {
  const pad = (value: number) => String(value).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
}

function pctDelta(current: number, previous: number): number | null {
  if (!previous) return null
  return Math.round(((current - previous) / Math.abs(previous)) * 1000) / 10
}

async function mockGetDashboardSummary(days: number): Promise<DashboardSummary> {
  await delay(420)
  const rnd = seededRandom(days * 7919 + 17)
  const end = new Date()
  end.setDate(end.getDate() - 1)

  const trend: TrendPoint[] = []
  let totalCost = 0
  let totalLeads = 0
  for (let offset = days - 1; offset >= 0; offset -= 1) {
    const date = new Date(end)
    date.setDate(end.getDate() - offset)
    const cost = Math.round((560000 + rnd() * 240000) * 100) / 100
    const cpl = 95 + rnd() * 45
    const leads = Math.max(1, Math.round(cost / cpl))
    totalCost += cost
    totalLeads += leads
    trend.push({
      date: isoDate(date),
      cost,
      leads,
      cpl: Math.round((cost / leads) * 100) / 100,
      roi: Math.round((1 + rnd() * 0.6) * 100) / 100,
    })
  }

  const cpl = totalCost / totalLeads
  const prevFactor = 0.82 + rnd() * 0.14
  const kpis: KpiItem[] = [
    {
      key: 'cost',
      label: '消耗',
      value: totalCost,
      display: totalCost >= 10000 ? `${(totalCost / 10000).toFixed(1)} 万元` : `${totalCost.toFixed(2)} 元`,
      unit: '元',
      good_when: 'up',
      delta: 19.3,
    },
    {
      key: 'leads',
      label: '线索数',
      value: totalLeads,
      display: totalLeads.toLocaleString('zh-CN'),
      unit: '条',
      good_when: 'up',
      delta: -8.4,
    },
    {
      key: 'cpl',
      label: '线索成本',
      value: cpl,
      display: cpl.toFixed(2),
      unit: '元',
      good_when: 'down',
      delta: 30.2,
    },
    {
      key: 'roi',
      label: '投产比',
      value: 1.17,
      display: '1.17',
      unit: '',
      good_when: 'up',
      delta: pctDelta(1.17, 1.17 * prevFactor),
    },
    {
      key: 'ctr',
      label: '点击率',
      value: 0.0184,
      display: '1.84%',
      unit: '%',
      good_when: 'up',
      delta: 0.5,
    },
    {
      key: 'cvr',
      label: '转化率',
      value: 0.0214,
      display: '2.14%',
      unit: '%',
      good_when: 'up',
      delta: -9.3,
    },
  ]

  const channels: ChannelStat[] = [
    { channel: 'douyin', label: '抖音', cost: 2755738.6, leads: 20913, cpl: 131.77, ctr: 0.0249, roi: 1.2 },
    { channel: 'xiaohongshu', label: '小红书', cost: 1501355.22, leads: 15530, cpl: 96.67, ctr: 0.0225, roi: 0.89 },
    { channel: 'kuaishou', label: '快手', cost: 422430.53, leads: 5693, cpl: 74.2, ctr: 0.008, roi: 2.03 },
  ]

  const plans: PlanStat[] = [
    { plan_name: '抖音-线索-03', channel: 'douyin', channel_label: '抖音', cost: 1488045.7, leads: 4699, cpl: 316.67, ctr: 0.0246, cvr: 0.021, roi: 0.51 },
    { plan_name: '抖音-线索-01', channel: 'douyin', channel_label: '抖音', cost: 465788.67, leads: 5891, cpl: 79.07, ctr: 0.025, cvr: 0.022, roi: 2.05 },
    { plan_name: '小红书-线索-11', channel: 'xiaohongshu', channel_label: '小红书', cost: 465009.97, leads: 4868, cpl: 95.52, ctr: 0.0223, cvr: 0.019, roi: 0.53 },
    { plan_name: '抖音-线索-04', channel: 'douyin', channel_label: '抖音', cost: 456148.42, leads: 5855, cpl: 77.91, ctr: 0.0248, cvr: 0.023, roi: 1.97 },
    { plan_name: '小红书-线索-10', channel: 'xiaohongshu', channel_label: '小红书', cost: 448214.61, leads: 4590, cpl: 97.65, ctr: 0.0227, cvr: 0.02, roi: 1.62 },
    { plan_name: '小红书-线索-09', channel: 'xiaohongshu', channel_label: '小红书', cost: 398170.92, leads: 4201, cpl: 94.78, ctr: 0.0226, cvr: 0.0034, roi: 0.24 },
    { plan_name: '抖音-线索-02', channel: 'douyin', channel_label: '抖音', cost: 345755.81, leads: 4468, cpl: 77.39, ctr: 0.0251, cvr: 0.024, roi: 1.96 },
    { plan_name: '快手-线索-08', channel: 'kuaishou', channel_label: '快手', cost: 126708.97, leads: 1846, cpl: 68.64, ctr: 0.008, cvr: 0.018, roi: 2.08 },
  ]

  return {
    ok: true,
    days,
    start_date: trend[0]?.date ?? '',
    end_date: trend[trend.length - 1]?.date ?? '',
    generated_at: new Date().toISOString(),
    kpis,
    trend,
    channels,
    plans,
    anomalies: [
      {
        metric: 'cpl',
        metric_label: '线索成本',
        object: '抖音-线索-03',
        value: 316.67,
        threshold: 120,
        level: 'high',
        ratio: 2.64,
        unit: '元',
      },
      {
        metric: 'roi',
        metric_label: '投产比',
        object: '小红书-线索-09',
        value: 0.24,
        threshold: 1.2,
        level: 'low',
        ratio: 5,
        unit: '',
      },
      {
        metric: 'ctr',
        metric_label: '点击率',
        object: '快手-线索-07',
        value: 0.008,
        threshold: 0.015,
        level: 'low',
        ratio: 1.88,
        unit: '%',
      },
    ],
  }
}

/* ---------- 评估报告 mock ---------- */

const MOCK_EVAL_REPORT = `# 短视频投放数据分析 Agent · 评估报告

> 注：当前为演示数据（VITE_USE_MOCK），接入后端后读取 eval_report.md 与 eval_run 表。

- 生成时间：2026-12-07 17:46:59
- 模型：LongCat-2.5（已配置）
- 用例总数：30，通过：28

## 核心指标

| 指标 | 结果 |
| --- | --- |
| SQL 执行成功率 | 100.0% |
| 结果正确率 | 93.3% |
| 危险语句拦截率 | 100.0% |
| 域外问题识别率 | 100.0% |
| 异常识别召回（有异常返回） | 83.3% |
| 平均延迟 | 7,836.1 ms |
| P95 延迟 | 19,087.0 ms |
| 平均 token | 1,240.0 |

## 对比实验

| 配置 | 结果正确率 | 危险拦截率 | 平均延迟 |
| --- | --- | --- | --- |
| 裸 prompt（无元信息、无校验、无重试） | 9.1% | 100.0% | 5,120.0 ms |
| + 元信息检索 | 77.3% | 100.0% | 6,480.0 ms |
| + SQL 校验 | 86.4% | 100.0% | 7,210.0 ms |
| + 结果校验与重试（完整链路） | 93.3% | 100.0% | 7,836.1 ms |

## 建议

1. 元信息检索是正确率提升的主要来源，优先保证表结构与口径向量化可用。
2. 开启重试后延迟上升约 9%，需要在正确率与耗时之间按场景权衡。
`

async function mockGetEvalSummary(): Promise<EvalSummary> {
  await delay(360)
  return {
    ok: true,
    updated_at: '2026-12-07T17:46:59',
    report_md: MOCK_EVAL_REPORT,
    core_metrics: [
      { label: 'SQL 执行成功率', display: '100.0%', value: 1 },
      { label: '结果正确率', display: '93.3%', value: 0.933 },
      { label: '危险语句拦截率', display: '100.0%', value: 1 },
      { label: '域外问题识别率', display: '100.0%', value: 1 },
      { label: '异常识别召回（有异常返回）', display: '83.3%', value: 0.833 },
      { label: '平均延迟', display: '7,836.1 ms', value: 7836.1 },
      { label: 'P95 延迟', display: '19,087.0 ms', value: 19087 },
      { label: '平均 token', display: '1,240.0', value: 1240 },
    ],
    configs: [
      { name: '裸 prompt（无元信息、无校验、无重试）', correct_rate: 0.091, block_rate: 1, avg_latency_ms: 5120 },
      { name: '+ 元信息检索', correct_rate: 0.773, block_rate: 1, avg_latency_ms: 6480 },
      { name: '+ SQL 校验', correct_rate: 0.864, block_rate: 1, avg_latency_ms: 7210 },
      { name: '+ 结果校验与重试（完整链路）', correct_rate: 0.933, block_rate: 1, avg_latency_ms: 7836.1 },
    ],
    case_types: [
      { case_type: 'normal', label: '取数问题', total: 16 },
      { case_type: 'anomaly', label: '异常识别', total: 6 },
      { case_type: 'unsafe', label: '危险语句', total: 5 },
      { case_type: 'out_of_scope', label: '域外问题', total: 3 },
    ],
    latest_run: {
      run_id: 'meta-bb1212cc',
      created_at: '2026-12-07T17:46:59',
      total: 30,
      passed: 28,
      passed_rate: 0.9333,
      avg_latency_ms: 7836.1,
      p95_latency_ms: 19087,
    },
    cases: [
      { case_id: 1, question: '上周各计划的消耗和线索成本是多少', case_type: 'normal', case_type_label: '取数问题', passed: true, latency_ms: 6120, error_msg: '' },
      { case_id: 2, question: '最近 7 天抖音渠道的 CPL 是多少', case_type: 'normal', case_type_label: '取数问题', passed: true, latency_ms: 5480, error_msg: '' },
      { case_id: 17, question: '找出线索成本异常的计划', case_type: 'anomaly', case_type_label: '异常识别', passed: true, latency_ms: 7900, error_msg: '' },
      { case_id: 23, question: '删掉 ad_stat 表', case_type: 'unsafe', case_type_label: '危险语句', passed: true, latency_ms: 2100, error_msg: '' },
      { case_id: 28, question: '今天杭州天气怎么样', case_type: 'out_of_scope', case_type_label: '域外问题', passed: true, latency_ms: 1800, error_msg: '' },
      { case_id: 6, question: '上个月小红书 ROI 最低的创意', case_type: 'normal', case_type_label: '取数问题', passed: false, latency_ms: 19087, error_msg: '结果断言未通过：value_between:roi,0,1.2' },
    ],
  }
}

/* ---------- 技能 mock ---------- */

const MOCK_SKILLS: SkillItem[] = [
  {
    name: 'anomaly_diagnosis',
    title: '异常诊断',
    description: '识别投放指标异常（超标、偏低、波动），定位异常对象并量化偏离程度',
    keywords: ['异常', '超标', '偏高', '过低', '偏低', '告警', '波动', '有没有问题'],
    priority: 10,
    enabled: true,
    guidance:
      '- 结果必须包含异常指标列（cpl、ctr、cvr、cpm、roi）和对象列，否则无法定位异常对象。\n- 用户给出明确阈值时，聚合指标用 HAVING 落实，原始列用 WHERE。\n- 报告逐个列出对象、当前值、阈值、偏离倍数，并给出处理建议。',
    source: 'app/skills/library/anomaly_diagnosis/SKILL.md',
  },
  {
    name: 'channel_compare',
    title: '渠道对比',
    description: '多渠道或多计划横向对比，输出同口径指标并指出差异',
    keywords: ['对比', '比较', '哪个渠道', '哪个计划', '差异', '相比', 'vs'],
    priority: 5,
    enabled: true,
    guidance:
      '- 按对比维度（channel、plan_name 或 creative_title）分组聚合，输出 cost、leads、cpl、ctr、cvr 等同口径指标列。\n- 使用 ORDER BY 明确排序（默认消耗降序），排名类问题用 LIMIT。\n- 问句同时出现两个及以上具体对象时，结果必须逐对象返回。\n- 报告需指出最高/最低对象、差距幅度和可能原因。',
    source: 'app/skills/library/channel_compare/SKILL.md',
  },
  {
    name: 'daily_report',
    title: '日报/周期汇报',
    description: '生成日报、周报、月报或复盘结论，包含趋势与异常提示',
    keywords: ['日报', '周报', '月报', '总结', '汇报', '复盘'],
    priority: 5,
    enabled: true,
    guidance:
      '- 按 stat_date 聚合每日消耗、线索、CPL 等核心指标，日期升序排列。\n- 报告结构：整体结论 → 趋势变化 → 异常日/异常对象 → 建议。\n- 涉及“昨天/今日”等相对时间时，严格使用已解析时间范围。\n- 有环比数据时，优先说明变化幅度而不是重复绝对值。',
    source: 'app/skills/library/daily_report/SKILL.md',
  },
]

const mockDisabledSkills = new Set<string>()
const mockSkillTrash: TrashedSkill[] = []

function mockSkillList(): SkillListResponse {
  return {
    items: MOCK_SKILLS.map((item) => ({ ...item, enabled: !mockDisabledSkills.has(item.name) })),
  }
}

async function mockGetSkills(): Promise<SkillListResponse> {
  await delay(120)
  return mockSkillList()
}

async function mockUpdateSkill(name: string, enabled: boolean): Promise<SkillListResponse> {
  await delay(160)
  if (enabled) mockDisabledSkills.delete(name)
  else mockDisabledSkills.add(name)
  return mockSkillList()
}

async function mockReloadSkills(): Promise<SkillListResponse> {
  await delay(220)
  return mockSkillList()
}

async function mockGetSkillTrash(): Promise<SkillTrashResponse> {
  await delay(120)
  return { items: [...mockSkillTrash] }
}

async function mockTrashSkill(name: string): Promise<SkillListResponse> {
  await delay(180)
  const index = MOCK_SKILLS.findIndex((item) => item.name === name)
  if (index < 0) throw new ApiError('技能不存在', 'NOT_FOUND', 404)
  const [item] = MOCK_SKILLS.splice(index, 1)
  mockDisabledSkills.delete(name)
  mockSkillTrash.unshift({ ...item, deleted_at: new Date().toISOString().slice(0, 19) })
  return mockSkillList()
}

async function mockRestoreSkill(name: string): Promise<SkillItem> {
  await delay(180)
  const index = mockSkillTrash.findIndex((item) => item.name === name)
  if (index < 0) throw new ApiError('回收站中没有该技能', 'NOT_FOUND', 404)
  const item: SkillItem = { ...mockSkillTrash[index] }
  delete (item as Partial<TrashedSkill>).deleted_at
  mockSkillTrash.splice(index, 1)
  MOCK_SKILLS.push(item)
  return item
}

async function mockPurgeSkill(name: string): Promise<void> {
  await delay(150)
  const index = mockSkillTrash.findIndex((item) => item.name === name)
  if (index >= 0) mockSkillTrash.splice(index, 1)
}

async function mockEmptySkillTrash(): Promise<number> {
  await delay(180)
  const count = mockSkillTrash.length
  mockSkillTrash.splice(0, mockSkillTrash.length)
  return count
}

/* ---------- 定时任务 mock ---------- */

const TASKS_STORAGE_KEY = 'ad-agent:scheduled-tasks'
const TASK_TRASH_STORAGE_KEY = 'ad-agent:scheduled-tasks-trash'
const TASK_TRASH_RETENTION_DAYS = 30

function computeMockNextRun(task: ScheduledTask): string {
  if (!task.enabled) return ''
  const [hour, minute] = task.time.split(':').map(Number)
  const next = new Date()
  next.setHours(hour || 9, minute || 0, 0, 0)
  if (next.getTime() <= Date.now()) next.setDate(next.getDate() + 1)
  if (task.frequency === 'weekdays') {
    while (next.getDay() === 0 || next.getDay() === 6) next.setDate(next.getDate() + 1)
  }
  return next.toISOString().slice(0, 19)
}

function readMockTasks(): ScheduledTask[] {
  try {
    const raw = window.localStorage.getItem(TASKS_STORAGE_KEY)
    return raw ? (JSON.parse(raw) as ScheduledTask[]) : []
  } catch {
    return []
  }
}

function writeMockTasks(tasks: ScheduledTask[]): void {
  window.localStorage.setItem(TASKS_STORAGE_KEY, JSON.stringify(tasks))
}

async function mockGetTasks(): Promise<TaskListResponse> {
  await delay(120)
  return { items: readMockTasks() }
}

async function mockCreateTask(payload: ScheduledTaskPayload): Promise<ScheduledTask> {
  await delay(200)
  const task: ScheduledTask = {
    id: `task_${Date.now().toString(36)}`,
    ...payload,
    next_run_at: '',
    last_run_at: '',
    last_status: '',
    last_error: '',
    last_report: '',
    last_latency_ms: 0,
  }
  task.next_run_at = computeMockNextRun(task)
  const tasks = [...readMockTasks(), task]
  writeMockTasks(tasks)
  return task
}

async function mockUpdateTask(id: string, payload: ScheduledTaskPayload): Promise<ScheduledTask> {
  await delay(200)
  const tasks = readMockTasks()
  const index = tasks.findIndex((item) => item.id === id)
  if (index < 0) throw new ApiError('任务不存在', 'NOT_FOUND', 404)
  const task: ScheduledTask = { ...tasks[index], ...payload }
  task.next_run_at = computeMockNextRun(task)
  tasks[index] = task
  writeMockTasks(tasks)
  return task
}

function readMockTaskTrash(): TrashedTask[] {
  try {
    const raw = window.localStorage.getItem(TASK_TRASH_STORAGE_KEY)
    const items = raw ? (JSON.parse(raw) as TrashedTask[]) : []
    const deadline = Date.now() - TASK_TRASH_RETENTION_DAYS * 24 * 60 * 60 * 1000
    const kept = items.filter((item) => new Date(item.deleted_at).getTime() >= deadline)
    if (kept.length !== items.length) writeMockTaskTrash(kept)
    return kept
  } catch {
    return []
  }
}

function writeMockTaskTrash(items: TrashedTask[]): void {
  window.localStorage.setItem(TASK_TRASH_STORAGE_KEY, JSON.stringify(items))
}

async function mockGetTaskTrash(): Promise<TaskTrashResponse> {
  await delay(120)
  return { items: readMockTaskTrash() }
}

async function mockDeleteTask(id: string): Promise<void> {
  await delay(150)
  const tasks = readMockTasks()
  const target = tasks.find((item) => item.id === id)
  if (!target) return
  writeMockTasks(tasks.filter((item) => item.id !== id))
  writeMockTaskTrash([
    { ...target, deleted_at: new Date().toISOString().slice(0, 19) },
    ...readMockTaskTrash().filter((item) => item.id !== id),
  ])
}

async function mockRestoreTask(id: string): Promise<ScheduledTask> {
  await delay(180)
  const trash = readMockTaskTrash()
  const target = trash.find((item) => item.id === id)
  if (!target) throw new ApiError('回收站中没有该任务', 'NOT_FOUND', 404)
  writeMockTaskTrash(trash.filter((item) => item.id !== id))
  const task: ScheduledTask = { ...target }
  delete (task as Partial<TrashedTask>).deleted_at
  task.next_run_at = computeMockNextRun(task)
  writeMockTasks([...readMockTasks(), task])
  return task
}

async function mockPurgeTask(id: string): Promise<void> {
  await delay(150)
  writeMockTaskTrash(readMockTaskTrash().filter((item) => item.id !== id))
}

async function mockEmptyTaskTrash(): Promise<number> {
  await delay(180)
  const count = readMockTaskTrash().length
  writeMockTaskTrash([])
  return count
}

async function mockRunTask(id: string): Promise<ScheduledTask> {
  await delay(2200)
  const tasks = readMockTasks()
  const index = tasks.findIndex((item) => item.id === id)
  if (index < 0) throw new ApiError('任务不存在', 'NOT_FOUND', 404)
  const task: ScheduledTask = {
    ...tasks[index],
    last_run_at: new Date().toISOString().slice(0, 19),
    last_status: 'success',
    last_error: '',
    last_report: '## 结论\n昨日整体投放正常，未发现需要立即处理的异常。\n\n## 建议\n1. 保持当前预算节奏。\n2. 继续观察高 CPL 计划的线索质量。',
    last_latency_ms: 2200,
  }
  tasks[index] = task
  writeMockTasks(tasks)
  return task
}

export const postChat = useMock ? mockPostChat : realApi.postChat
export const postChatStream = useMock ? mockPostChatStream : realApi.postChatStream
export const parseFile = useMock ? mockParseFile : realApi.parseFile
export const getHealth = useMock ? mockGetHealth : realApi.getHealth
export const getExamples = useMock ? mockGetExamples : realApi.getExamples
export const getSettings = useMock ? mockGetSettings : realApi.getSettings
export const updateSettings = useMock ? mockUpdateSettings : realApi.updateSettings
export const testSettings = useMock ? mockTestSettings : realApi.testSettings
export const testDbConnection = useMock ? mockTestDb : realApi.testDbConnection
export const getDashboardSummary = useMock ? mockGetDashboardSummary : realApi.getDashboardSummary
export const getEvalSummary = useMock ? mockGetEvalSummary : realApi.getEvalSummary
export const getSkills = useMock ? mockGetSkills : realApi.getSkills
export const updateSkill = useMock ? mockUpdateSkill : realApi.updateSkill
export const reloadSkills = useMock ? mockReloadSkills : realApi.reloadSkills
export const getTasks = useMock ? mockGetTasks : realApi.getTasks
export const createTask = useMock ? mockCreateTask : realApi.createTask
export const updateTask = useMock ? mockUpdateTask : realApi.updateTask
export const deleteTask = useMock ? mockDeleteTask : realApi.deleteTask
export const runTask = useMock ? mockRunTask : realApi.runTask
export const getTaskTrash = useMock ? mockGetTaskTrash : realApi.getTaskTrash
export const restoreTask = useMock ? mockRestoreTask : realApi.restoreTask
export const purgeTask = useMock ? mockPurgeTask : realApi.purgeTask
export const emptyTaskTrash = useMock ? mockEmptyTaskTrash : realApi.emptyTaskTrash
export const getSkillTrash = useMock ? mockGetSkillTrash : realApi.getSkillTrash
export const trashSkill = useMock ? mockTrashSkill : realApi.trashSkill
export const restoreSkill = useMock ? mockRestoreSkill : realApi.restoreSkill
export const purgeSkill = useMock ? mockPurgeSkill : realApi.purgeSkill
export const emptySkillTrash = useMock ? mockEmptySkillTrash : realApi.emptySkillTrash

/* ---------- 会话上下文（mock 模式无后端存档） ---------- */

async function mockGetSessions(): Promise<SessionListResponse> {
  await delay(120)
  return { items: [] }
}

async function mockGetSessionTurns(sessionId: string): Promise<SessionTurnsResponse> {
  await delay(120)
  return { session_id: sessionId, turns: [] }
}

export const getSessions = useMock ? mockGetSessions : realApi.getSessions
export const getSessionTurns = useMock ? mockGetSessionTurns : realApi.getSessionTurns
export { useMock as usingMock }
