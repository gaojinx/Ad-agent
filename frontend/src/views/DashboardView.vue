<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'

import { Aim, Bell, Delete, EditPen, Plus, Refresh } from '@element-plus/icons-vue'
import type { EChartsCoreOption } from 'echarts/core'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  createTarget,
  deleteTarget,
  getBudgetSuggestions,
  getDashboardSummary,
  getDigestOverview,
  getTargetsOverview,
  getTargetTrend,
  previewDigest,
  saveDigestSubscription,
  sendDigestNow,
  updateTarget,
} from '@/api'
import type {
  Anomaly,
  DashboardSummary,
  DigestOverview,
  DigestResult,
  KpiItem,
  TargetEvaluation,
  TargetItem,
  TargetPayload,
  TargetsOverview,
  TargetTrend,
  BudgetSuggestion,
} from '@/api/types'
import AnomalyList from '@/components/chat/AnomalyList.vue'
import EChart from '@/components/charts/EChart.vue'
import ExportMenu from '@/components/common/ExportMenu.vue'
import RollingNumber from '@/components/common/RollingNumber.vue'
import { useCapsuleIndicator } from '@/composables/useCapsuleIndicator'
import { useChatStore } from '@/stores/chat'
import { usePreferencesStore } from '@/stores/preferences'
import { useThemeStore } from '@/stores/theme'
import { tooltipAboveCursor } from '@/utils/chartTooltip'

const themeStore = useThemeStore()
const chatStore = useChatStore()
const preferences = usePreferencesStore()
const skin = computed(() => {
  const dark = themeStore.resolved === 'dark'
  return {
    text: dark ? '#8b949e' : '#59636e',
    axis: dark ? '#30363d' : '#d1d9e0',
    split: dark ? '#21262d' : '#e7ebef',
    blue: dark ? '#4493f8' : '#0969da',
    red: dark ? '#f85149' : '#cf222e',
    green: dark ? '#3fb950' : '#1a7f37',
    amber: dark ? '#d29922' : '#bf8700',
    purple: dark ? '#a371f7' : '#8250df',
    pieBorder: dark ? '#161b22' : '#ffffff',
    area: dark ? 'rgba(68, 147, 248, 0.14)' : 'rgba(9, 105, 218, 0.10)',
  }
})

const days = ref(7)
/** 是否用自定义区间；开启后忽略预设天数 */
const custom = ref(false)
const customRange = ref<[string, string] | null>(null)
const loading = ref(false)
const error = ref('')
const summary = ref<DashboardSummary | null>(null)

const RANGES = [
  { value: 7, label: '近 7 天' },
  { value: 30, label: '近 30 天' },
  { value: 90, label: '近 90 天' },
  { value: 0, label: '自定义' },
]

function pad(value: number): string {
  return String(value).padStart(2, '0')
}

function daySpan(range: [string, string]): number {
  const start = new Date(`${range[0]}T00:00:00`).getTime()
  const end = new Date(`${range[1]}T00:00:00`).getTime()
  return Math.max(1, Math.round((end - start) / 86400000) + 1)
}

let loadSeq = 0

function errorText(err: unknown): string {
  if (err instanceof Error && err.message && err.message !== '[object Object]') {
    return err.message
  }
  return typeof err === 'string' && err.trim() ? err.trim() : '看板数据加载失败'
}

/** 今日预算建议（只读）：降/观察/稳/加四档 */
const advice = ref<BudgetSuggestion[] | null>(null)
const adviceNote = ref('')
const adviceLoading = ref(false)

const ACTION_TONE: Record<string, string> = {
  reduce: 'bad',
  watch: 'warn',
  hold: 'info',
  scale: 'good',
}

async function loadAdvice(): Promise<void> {
  adviceLoading.value = true
  try {
    const res = await getBudgetSuggestions(7)
    advice.value = res.items
    adviceNote.value = res.note
  } catch {
    advice.value = null
  } finally {
    adviceLoading.value = false
  }
}

async function load(): Promise<void> {
  // 刚切到自定义、还没选日期时不要拿旧区间/预设天数去查
  if (custom.value && !customRange.value) {
    error.value = ''
    return
  }
  const seq = ++loadSeq
  loading.value = true
  error.value = ''
  try {
    const result =
      custom.value && customRange.value
        ? await getDashboardSummary(
            daySpan(customRange.value),
            customRange.value[0],
            customRange.value[1],
          )
        : await getDashboardSummary(days.value)
    if (seq !== loadSeq) return
    summary.value = result
  } catch (err) {
    if (seq !== loadSeq) return
    error.value = errorText(err)
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

function scheduleLoad(): void {
  // 先让按钮高亮/日期选择器完成一帧，再发请求渲染图表，避免点击瞬间掉帧
  requestAnimationFrame(() => {
    window.setTimeout(() => void load(), 0)
  })
}

function onRangeChange(value: string | number | boolean | undefined): void {
  if (value === 0) {
    // 只展开日期选择器，等用户选完区间再请求，避免点“自定义”就刷新
    custom.value = true
    customRange.value = null
    error.value = ''
    return
  }
  custom.value = false
  customRange.value = null
  days.value = Number(value) || 7
  scheduleLoad()
}

/* 时间范围切换：与全站胶囊横条切换同款滑块设计 */
const rangeCapsuleEl = ref<HTMLElement | null>(null)
const {
  indicator: rangeIndicator,
  pulse: rangePulse,
  measure: measureRangeIndicator,
  pulseIndicator: pulseRangeIndicator,
  observe: observeRangeCapsule,
} = useCapsuleIndicator(rangeCapsuleEl, '.dash-range-btn.active')

function selectRange(value: number): void {
  if (days.value === value) return
  days.value = value
  onRangeChange(value)
  nextTick(() => {
    measureRangeIndicator()
    pulseRangeIndicator()
  })
}

watch(days, () => {
  nextTick(() => measureRangeIndicator())
})

onMounted(() => {
  nextTick(() => {
    measureRangeIndicator()
    observeRangeCapsule()
    document.fonts?.ready.then(() => measureRangeIndicator()).catch(() => {})
  })
})

function onCustomChange(value: [string, string] | null): void {
  if (value && value[0] && value[1]) {
    customRange.value = value
    custom.value = true
    scheduleLoad()
  }
}

function disabledFuture(date: Date): boolean {
  return date.getTime() > Date.now()
}

/** 生成时间精确到分钟，跨天时补日期 */
function formatUpdated(iso: string): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  const time = `${pad(date.getHours())}:${pad(date.getMinutes())}`
  const today = new Date()
  if (date.toDateString() === today.toDateString()) return time
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${time}`
}

onMounted(() => {
  restoreView()
  void nextTick(() => {
    viewRestoring = false
  })
  void load()
  void loadAdvice()
  void loadTargetOptions()
  void loadDigestBadge()
})

const kpis = computed<KpiItem[]>(() => summary.value?.kpis ?? [])
const trend = computed(() => summary.value?.trend ?? [])
const channels = computed(() => summary.value?.channels ?? [])
const plans = computed(() => summary.value?.plans ?? [])
const anomalies = computed<Anomaly[]>(() =>
  (summary.value?.anomalies ?? []).map((item) => ({
    metric: item.metric,
    metric_label: item.metric_label,
    object: item.object,
    value: item.value,
    threshold: item.threshold,
    threshold_op: item.threshold_op,
    kind: item.kind,
    level: item.level,
    ratio: item.ratio ?? undefined,
    unit: item.unit,
  })),
)

/** KPI 卡片点击下钻：跳到问数页，把问题填进输入框，由用户确认发送 */
const KPI_DRILL_QUESTIONS: Record<string, string> = {
  cost: '最近 7 天各渠道的消耗对比',
  leads: '最近 7 天线索数最多的 5 个计划',
  cpl: '最近 7 天线索成本最高的 5 个计划',
  roi: '最近 7 天投产比最低的 5 个计划',
  ctr: '最近 7 天点击率最低的 5 个计划',
  cvr: '最近 7 天转化率最低的 5 个计划',
}

function drillKpi(kpi: KpiItem): void {
  const question = KPI_DRILL_QUESTIONS[kpi.key]
  if (question) chatStore.navigateCompose(question)
}

function drillPlan(planName: string): void {
  if (planName) chatStore.navigateCompose(`近 7 天计划「${planName}」的每日消耗和线索成本趋势`)
}

const rangeText = computed(() => {
  if (custom.value && !customRange.value) return '请选择日期区间'
  const data = summary.value
  if (!data || !data.start_date) return '暂无数据'
  return `${data.start_date} ~ ${data.end_date}`
})

const rangeLabel = computed(() => (custom.value ? '自定义区间' : `近 ${days.value} 天`))
const updatedText = computed(() => formatUpdated(summary.value?.generated_at || ''))
/** 导出文件名跟随当前区间；未选自定义日期时沿用上次结果天数 */
const rangeDays = computed(() => {
  if (custom.value) {
    return customRange.value ? daySpan(customRange.value) : (summary.value?.days || 7)
  }
  return days.value
})

/** 趋势图可切换的指标 */
const TREND_METRICS = [
  { key: 'cost', label: '消耗' },
  { key: 'leads', label: '线索数' },
  { key: 'cpl', label: '线索成本' },
]
const visibleTrend = ref(['cost', 'cpl'])

/** 记住上次的区间与指标勾选（按账号存入数据库），下次进来直接还原 */
interface DashboardViewState {
  days?: number
  custom?: boolean
  custom_range?: [string, string] | null
  metrics?: string[]
}

let viewRestoring = true

function restoreView(): void {
  const saved = preferences.prefs.dashboard_view as DashboardViewState | undefined
  if (!saved || typeof saved !== 'object') return
  if (typeof saved.days === 'number' && RANGES.some((item) => item.value === saved.days)) {
    days.value = saved.days
  }
  if (
    saved.custom &&
    Array.isArray(saved.custom_range) &&
    saved.custom_range.length === 2
  ) {
    const [start, end] = saved.custom_range
    if (start && end) {
      custom.value = true
      customRange.value = [String(start), String(end)]
    }
  }
  if (Array.isArray(saved.metrics) && saved.metrics.length) {
    const valid = saved.metrics.filter((key) => TREND_METRICS.some((item) => item.key === key))
    if (valid.length) visibleTrend.value = valid
  }
}

function saveView(): void {
  if (viewRestoring) return
  preferences.set({
    dashboard_view: {
      days: days.value,
      custom: custom.value,
      custom_range: customRange.value,
      metrics: [...visibleTrend.value],
    },
  })
}

watch([days, custom, customRange, visibleTrend], saveView, { deep: true })

/** 计划明细筛选与导出 */
const planSearch = ref('')
const planChannel = ref('all')
const channelOptions = computed(() =>
  channels.value.map((item) => ({ value: item.channel, label: item.label })),
)
const filteredPlans = computed(() => {
  const keyword = planSearch.value.trim().toLowerCase()
  return plans.value.filter(
    (item) =>
      (planChannel.value === 'all' || item.channel === planChannel.value) &&
      (!keyword || item.plan_name.toLowerCase().includes(keyword)),
  )
})

function fmtNum(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined) return '—'
  return value.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

function fmtPercent(value: number | null | undefined): string {
  return value === null || value === undefined ? '—' : `${(value * 100).toFixed(2)}%`
}

const planExportColumns = [
  { key: 'plan_name', label: '计划名称', type: 'string' },
  { key: 'channel', label: '渠道', type: 'string' },
  { key: 'cost', label: '消耗（元）', type: 'currency' },
  { key: 'leads', label: '线索数', type: 'number', precision: 0 },
  { key: 'cpl', label: '线索成本（元）', type: 'currency' },
  { key: 'ctr', label: '点击率', type: 'percent' },
  { key: 'cvr', label: '转化率', type: 'percent' },
  { key: 'roi', label: '投产比', type: 'number', precision: 2 },
]

const planExportRows = computed(() =>
  filteredPlans.value.map((item) => ({
    plan_name: item.plan_name,
    channel: item.channel_label || item.channel,
    cost: item.cost,
    leads: item.leads,
    cpl: item.cpl,
    ctr: item.ctr,
    cvr: item.cvr,
    roi: item.roi,
  })),
)

function deltaText(kpi: KpiItem): string {
  if (kpi.delta === null) return '—'
  const sign = kpi.delta > 0 ? '+' : ''
  return `${sign}${kpi.delta.toFixed(1)}%`
}

function deltaClass(kpi: KpiItem): string {
  if (kpi.delta === null || kpi.delta === 0) return 'flat'
  const rising = kpi.delta > 0
  const good = (kpi.good_when === 'up') === rising
  return good ? 'good' : 'bad'
}

const rightAxisName = computed(() =>
  [
    visibleTrend.value.includes('leads') ? '线索数' : '',
    visibleTrend.value.includes('cpl') ? 'CPL' : '',
  ]
    .filter(Boolean)
    .join(' / '),
)

const trendOption = computed<EChartsCoreOption>(() => {
  const series: Record<string, unknown>[] = []
  if (visibleTrend.value.includes('cost')) {
    series.push({
      name: '消耗',
      type: 'line',
      smooth: true,
      symbol: 'none',
      data: trend.value.map((item) => Math.round(item.cost)),
      lineStyle: { width: 2, color: skin.value.blue },
      itemStyle: { color: skin.value.blue },
      areaStyle: { color: skin.value.area },
    })
  }
  if (visibleTrend.value.includes('leads')) {
    series.push({
      name: '线索数',
      type: 'line',
      yAxisIndex: 1,
      smooth: true,
      symbol: 'none',
      data: trend.value.map((item) => item.leads),
      lineStyle: { width: 2, color: skin.value.green },
      itemStyle: { color: skin.value.green },
    })
  }
  if (visibleTrend.value.includes('cpl')) {
    series.push({
      name: '线索成本',
      type: 'line',
      yAxisIndex: 1,
      smooth: true,
      symbol: 'none',
      data: trend.value.map((item) => item.cpl ?? 0),
      lineStyle: { width: 2, type: 'dashed', color: skin.value.red },
      itemStyle: { color: skin.value.red },
    })
  }
  return {
    color: [skin.value.blue, skin.value.green, skin.value.red],
    // 切区间时不重放过渡动画，首次绘制也压缩到 300ms，避免整屏跳动与掉帧
    animationDuration: 300,
    animationDurationUpdate: 0,
    tooltip: { trigger: 'axis', confine: true, position: tooltipAboveCursor },
    legend: {
      data: series.map((item) => item.name),
      top: 0,
      left: 'center',
      textStyle: { color: skin.value.text, fontSize: 12 },
    },
    grid: { left: 8, right: 8, top: 32, bottom: 4, containLabel: true },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: trend.value.map((item) => item.date.slice(5)),
      axisLine: { lineStyle: { color: skin.value.axis } },
      axisLabel: { color: skin.value.text, fontSize: 11 },
    },
    yAxis: [
      {
        type: 'value',
        name: visibleTrend.value.includes('cost') ? '消耗（元）' : '',
        // 轴名贴轴顶，图例居中，两者错开
        nameGap: 10,
        nameTextStyle: { color: skin.value.text, fontSize: 11 },
        axisLabel: {
          color: skin.value.text,
          fontSize: 11,
          formatter: (value: number) => `${Math.round(value / 10000)}万`,
        },
        splitLine: { lineStyle: { color: skin.value.split } },
      },
      {
        type: 'value',
        name: rightAxisName.value,
        nameGap: 10,
        nameTextStyle: { color: skin.value.text, fontSize: 11 },
        axisLabel: { color: skin.value.text, fontSize: 11 },
        splitLine: { show: false },
      },
    ],
    series,
  }
})

const channelOption = computed<EChartsCoreOption>(() => ({
  color: [skin.value.blue, skin.value.green, skin.value.amber, skin.value.purple],
  animationDuration: 300,
  animationDurationUpdate: 0,
  tooltip: {
    trigger: 'item',
    confine: true,
    position: tooltipAboveCursor,
    formatter: (params: unknown) => {
      const item = channels.value[(params as { dataIndex: number }).dataIndex]
      if (!item) return ''
      return [
        item.label,
        `消耗：${fmtNum(Math.round(item.cost), 0)} 元`,
        `线索数：${fmtNum(item.leads, 0)}`,
        `线索成本：${fmtNum(item.cpl)} 元`,
        `投产比：${fmtNum(item.roi)}`,
      ].join('<br/>')
    },
  },
  legend: { bottom: 0, textStyle: { color: skin.value.text, fontSize: 12 } },
  series: [
    {
      type: 'pie',
      radius: ['50%', '72%'],
      center: ['50%', '44%'],
      avoidLabelOverlap: true,
      itemStyle: { borderColor: skin.value.pieBorder, borderWidth: 2 },
      label: { formatter: '{b}\n{d}%', color: skin.value.text, fontSize: 12 },
      data: channels.value.map((item) => ({ name: item.label, value: Math.round(item.cost) })),
    },
  ],
}))

const planOption = computed<EChartsCoreOption>(() => ({
  animationDuration: 300,
  animationDurationUpdate: 0,
  tooltip: {
    trigger: 'axis',
    confine: true,
    position: tooltipAboveCursor,
    axisPointer: { type: 'shadow' },
    formatter: (params: unknown) => {
      const list = params as { name: string; value: number; dataIndex: number }[]
      const first = list[0]
      if (!first) return ''
      const plan = plans.value[first.dataIndex]
      const cpl = plan?.cpl === null || plan?.cpl === undefined ? '-' : plan.cpl.toFixed(2)
      return `${first.name}<br/>消耗：${first.value.toLocaleString('zh-CN')} 元<br/>CPL：${cpl} 元`
    },
  },
  grid: { left: 8, right: 64, top: 8, bottom: 4, containLabel: true },
  xAxis: {
    type: 'value',
    axisLabel: {
      color: skin.value.text,
      fontSize: 11,
      formatter: (value: number) => `${Math.round(value / 10000)}万`,
    },
    splitLine: { lineStyle: { color: skin.value.split } },
  },
  yAxis: {
    type: 'category',
    inverse: true,
    data: plans.value.map((item) => item.plan_name),
    axisLine: { lineStyle: { color: skin.value.axis } },
    axisLabel: { color: skin.value.text, fontSize: 11, width: 108, overflow: 'truncate' },
  },
  series: [
    {
      type: 'bar',
      barWidth: 14,
      data: plans.value.map((item) => Math.round(item.cost)),
      itemStyle: { color: skin.value.blue, borderRadius: [0, 7, 7, 0] },
      label: {
        show: true,
        position: 'right',
        color: skin.value.text,
        fontSize: 11,
        formatter: (params: unknown) => {
          const value = Number((params as { value: number }).value)
          return `${(value / 10000).toFixed(1)}万`
        },
      },
    },
  ],
}))

/* ---------- 投放目标 / 预算与达成率 ---------- */

const targets = computed<TargetEvaluation[]>(() => summary.value?.targets ?? [])

const targetExportColumns = [
  { key: 'name', label: '目标名称', type: 'string' },
  { key: 'metric_label', label: '指标', type: 'string' },
  { key: 'target_text', label: '目标值', type: 'string' },
  { key: 'actual_text', label: '当前实际值', type: 'string' },
  { key: 'pct_text', label: '达成率', type: 'string' },
  { key: 'status_label', label: '状态', type: 'string' },
  { key: 'gap_text', label: '差距说明', type: 'string' },
  { key: 'projection_text', label: '周期末预测', type: 'string' },
  { key: 'scope_label', label: '统计范围', type: 'string' },
  { key: 'period_label', label: '周期', type: 'string' },
  { key: 'data_end_text', label: '数据截至', type: 'string' },
]

const targetExportRows = computed(() =>
  targets.value.map((item) => ({
    name: item.name,
    metric_label: item.metric_label,
    target_text: `${item.op === 'lte' ? '≤' : '≥'} ${item.target_text}`,
    actual_text: item.actual_text,
    pct_text: item.pct === null ? '—' : `${item.pct.toFixed(1)}%`,
    status_label: targetStatusLabel(item),
    gap_text: item.gap_text,
    projection_text: item.projection?.text || '—',
    scope_label: item.scope_label,
    period_label: item.period_label,
    data_end_text: item.data_end || '—',
  })),
)
const targetOptions = ref<TargetsOverview | null>(null)
const targetManageVisible = ref(false)
const targetManageLoading = ref(false)
const targetFormVisible = ref(false)
const targetSaving = ref(false)
const targetEditingId = ref('')
const targetRange = ref<[string, string] | null>(null)

interface TargetDraft {
  name: string
  metric: string
  op: string
  target_value: number
  scope_type: string
  scope_value: string
  period_type: string
  note: string
  enabled: boolean
}

const targetDraft = reactive<TargetDraft>({
  name: '',
  metric: 'cpl',
  op: 'lte',
  target_value: 80,
  scope_type: 'all',
  scope_value: '',
  period_type: 'monthly',
  note: '',
  enabled: true,
})

function targetBarWidth(item: TargetEvaluation): string {
  if (item.pct === null || item.pct === undefined) return '0%'
  return `${Math.min(100, Math.max(4, item.pct))}%`
}

function targetStatusLabel(item: TargetEvaluation): string {
  if (item.status === 'achieved') return '已达成'
  if (item.status === 'no_data') return '暂无数据'
  if (item.status === 'error') return '取数失败'
  return '未达成'
}

function targetStatusTagType(item: TargetEvaluation): 'success' | 'info' | 'danger' {
  if (item.status === 'achieved') return 'success'
  if (item.status === 'no_data' || item.status === 'error') return 'info'
  return 'danger'
}

async function loadTargetOptions(): Promise<void> {
  try {
    targetOptions.value = await getTargetsOverview()
  } catch {
    /* 静默：目标管理接口失败不影响看板主体 */
  }
}

async function openTargetManage(): Promise<void> {
  targetManageVisible.value = true
  targetManageLoading.value = true
  await loadTargetOptions()
  targetManageLoading.value = false
}

function resetTargetDraft(): void {
  targetDraft.name = ''
  targetDraft.metric = 'cpl'
  targetDraft.op = 'lte'
  targetDraft.target_value = 80
  targetDraft.scope_type = 'all'
  targetDraft.scope_value = ''
  targetDraft.period_type = 'monthly'
  targetDraft.note = ''
  targetDraft.enabled = true
  targetRange.value = null
}

function openTargetForm(item?: TargetItem): void {
  if (item) {
    targetEditingId.value = item.id
    targetDraft.name = item.name
    targetDraft.metric = item.metric
    targetDraft.op = item.op
    targetDraft.target_value = item.target_value
    targetDraft.scope_type = item.scope_type
    targetDraft.scope_value = item.scope_value
    targetDraft.period_type = item.period_type
    targetDraft.note = item.note
    targetDraft.enabled = item.enabled
    targetRange.value =
      item.start_date && item.end_date ? [item.start_date, item.end_date] : null
  } else {
    targetEditingId.value = ''
    resetTargetDraft()
  }
  targetFormVisible.value = true
}

function onTargetMetricChange(value: string): void {
  const meta = targetOptions.value?.metrics.find((item) => item.value === value)
  if (meta?.default_op) targetDraft.op = meta.default_op
}

function onTargetScopeChange(): void {
  targetDraft.scope_value = ''
}

function targetPayload(): TargetPayload {
  return {
    name: targetDraft.name.trim() || undefined,
    metric: targetDraft.metric,
    op: targetDraft.op,
    target_value: Number(targetDraft.target_value),
    scope_type: targetDraft.scope_type,
    scope_value: targetDraft.scope_type === 'all' ? '' : targetDraft.scope_value.trim(),
    period_type: targetDraft.period_type,
    start_date: targetDraft.period_type === 'custom' ? (targetRange.value?.[0] ?? null) : null,
    end_date: targetDraft.period_type === 'custom' ? (targetRange.value?.[1] ?? null) : null,
    note: targetDraft.note.trim(),
    enabled: targetDraft.enabled,
  }
}

async function saveTarget(): Promise<void> {
  const payload = targetPayload()
  if (!(payload.target_value > 0)) {
    ElMessage.warning('目标值必须大于 0')
    return
  }
  if (payload.scope_type !== 'all' && !payload.scope_value) {
    ElMessage.warning(payload.scope_type === 'channel' ? '请选择渠道' : '请填写计划名称')
    return
  }
  if (payload.period_type === 'custom' && !(payload.start_date && payload.end_date)) {
    ElMessage.warning('自定义区间需要选择起止日期')
    return
  }
  targetSaving.value = true
  try {
    if (targetEditingId.value) {
      await updateTarget(targetEditingId.value, payload)
    } else {
      await createTarget(payload)
    }
    ElMessage.success(targetEditingId.value ? '目标已更新' : '目标已添加')
    targetFormVisible.value = false
    await loadTargetOptions()
    void load()
  } catch (err) {
    ElMessage.error(errorText(err))
  } finally {
    targetSaving.value = false
  }
}

function targetItemPayload(item: TargetItem, enabled: boolean): TargetPayload {
  return {
    name: item.name,
    metric: item.metric,
    op: item.op,
    target_value: item.target_value,
    scope_type: item.scope_type,
    scope_value: item.scope_value,
    period_type: item.period_type,
    start_date: item.start_date,
    end_date: item.end_date,
    note: item.note,
    enabled,
  }
}

async function toggleTarget(item: TargetItem, enabled: boolean): Promise<void> {
  try {
    await updateTarget(item.id, targetItemPayload(item, enabled))
    if (targetOptions.value) {
      targetOptions.value = {
        ...targetOptions.value,
        targets: targetOptions.value.targets.map((entry) =>
          entry.id === item.id ? { ...entry, enabled } : entry,
        ),
      }
    }
    ElMessage.success(enabled ? '目标已启用' : '目标已停用')
    void load()
  } catch (err) {
    ElMessage.error(errorText(err))
    await loadTargetOptions()
  }
}

async function removeTarget(item: TargetItem): Promise<void> {
  try {
    await ElMessageBox.confirm(`删除目标「${item.name}」？`, '删除目标', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  try {
    await deleteTarget(item.id)
    ElMessage.success('目标已删除')
    await loadTargetOptions()
    void load()
  } catch (err) {
    ElMessage.error(errorText(err))
  }
}

/* ---------- 目标达成趋势 ---------- */

const targetTrendVisible = ref(false)
const targetTrendLoading = ref(false)
const targetTrendError = ref('')
const targetTrend = ref<TargetTrend | null>(null)
let trendSeq = 0

async function openTargetTrend(item: TargetEvaluation): Promise<void> {
  targetTrendVisible.value = true
  targetTrend.value = null
  targetTrendError.value = ''
  targetTrendLoading.value = true
  const seq = ++trendSeq
  try {
    // 与看板使用同一个参照日，周期窗口与卡片口径保持一致
    const refDate = summary.value?.end_date || undefined
    const result = await getTargetTrend(item.id, refDate)
    if (seq !== trendSeq) return
    targetTrend.value = result
  } catch (err) {
    if (seq !== trendSeq) return
    targetTrendError.value = errorText(err)
  } finally {
    if (seq === trendSeq) targetTrendLoading.value = false
  }
}

const targetTrendOption = computed<EChartsCoreOption>(() => {
  const data = targetTrend.value
  if (!data) return {}
  const points = data.points
  const actualName = data.metric_label + (data.unit ? `（${data.unit}）` : '')
  return {
    color: [skin.value.blue, skin.value.green],
    animationDuration: 300,
    animationDurationUpdate: 0,
    tooltip: {
      trigger: 'axis',
      confine: true,
      position: tooltipAboveCursor,
      formatter: (params: unknown) => {
        const list = params as { dataIndex: number }[]
        const point = points[list[0]?.dataIndex ?? -1]
        if (!point) return ''
        const pct = point.pct === null ? '—' : `${point.pct.toFixed(1)}%`
        return [
          point.date,
          `实际值：${point.actual_text}`,
          `目标值：${data.target_text}`,
          `达成率：${pct}`,
          `状态：${point.achieved ? '已达成' : '未达成'}`,
        ].join('<br/>')
      },
    },
    legend: {
      data: ['达成率', actualName],
      top: 0,
      left: 'center',
      textStyle: { color: skin.value.text, fontSize: 12 },
    },
    grid: { left: 8, right: 8, top: 38, bottom: 4, containLabel: true },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: points.map((item) => item.date.slice(5)),
      axisLine: { lineStyle: { color: skin.value.axis } },
      axisLabel: { color: skin.value.text, fontSize: 11 },
    },
    yAxis: [
      {
        type: 'value',
        name: '达成率（%）',
        min: 0,
        max: (value: { max: number }) => Math.max(100, Math.ceil(value.max / 20) * 20),
        nameGap: 10,
        nameTextStyle: { color: skin.value.text, fontSize: 11 },
        axisLabel: { color: skin.value.text, fontSize: 11, formatter: '{value}%' },
        splitLine: { lineStyle: { color: skin.value.split } },
      },
      {
        type: 'value',
        name: actualName,
        nameGap: 10,
        nameTextStyle: { color: skin.value.text, fontSize: 11 },
        axisLabel: { color: skin.value.text, fontSize: 11 },
        splitLine: { show: false },
      },
    ],
    series: [
      {
        name: '达成率',
        type: 'line',
        smooth: true,
        symbol: 'circle',
        symbolSize: 7,
        yAxisIndex: 0,
        data: points.map((point) => ({
          value: point.pct,
          itemStyle: { color: point.achieved ? skin.value.green : skin.value.red },
        })),
        lineStyle: { width: 2, color: skin.value.blue },
        itemStyle: { color: skin.value.blue },
        markLine: {
          silent: true,
          symbol: 'none',
          label: {
            formatter: '达标线 100%',
            color: skin.value.green,
            fontSize: 11,
            position: 'insideEndTop',
          },
          lineStyle: { color: skin.value.green, type: 'dashed', width: 1 },
          data: [{ yAxis: 100 }],
        },
      },
      {
        name: actualName,
        type: 'line',
        smooth: true,
        symbol: 'circle',
        symbolSize: 6,
        yAxisIndex: 1,
        data: points.map((point) => point.actual),
        lineStyle: { width: 2, type: 'dashed', color: skin.value.green },
        itemStyle: { color: skin.value.green },
      },
    ],
  }
})

/* ---------- 定时投放简报（日报 / 周报） ---------- */

const digestVisible = ref(false)
const digestLoading = ref(false)
const digestSaving = ref(false)
const digestSending = ref(false)
const digestPreviewing = ref(false)
const digestError = ref('')
const digestOverview = ref<DigestOverview | null>(null)
const digestPreview = ref<DigestResult | null>(null)
const digestDraft = reactive({
  enabled: false,
  frequency: 'daily',
  time: '09:00',
  weekday: 0,
})

const digestEnabled = computed(() => Boolean(digestOverview.value?.subscription.enabled))
const digestFrequencyOptions = computed(() =>
  digestOverview.value?.frequencies?.length
    ? digestOverview.value.frequencies
    : [
        { value: 'daily', label: '日报' },
        { value: 'weekly', label: '周报' },
      ],
)
const digestWeekdayOptions = computed(() =>
  digestOverview.value?.weekdays?.length
    ? digestOverview.value.weekdays
    : [
        { value: 0, label: '周一' },
        { value: 1, label: '周二' },
        { value: 2, label: '周三' },
        { value: 3, label: '周四' },
        { value: 4, label: '周五' },
        { value: 5, label: '周六' },
        { value: 6, label: '周日' },
      ],
)

function applyDigestOverview(overview: DigestOverview): void {
  digestOverview.value = overview
  const sub = overview.subscription
  digestDraft.enabled = Boolean(sub.enabled)
  digestDraft.frequency = sub.frequency || 'daily'
  digestDraft.time = sub.time || '09:00'
  digestDraft.weekday = Number(sub.weekday ?? 0)
}

async function loadDigestBadge(): Promise<void> {
  try {
    applyDigestOverview(await getDigestOverview())
  } catch {
    /* 静默：简报状态失败不影响看板主体 */
  }
}

async function openDigest(): Promise<void> {
  digestVisible.value = true
  digestError.value = ''
  digestPreview.value = null
  digestLoading.value = true
  try {
    applyDigestOverview(await getDigestOverview())
  } catch (err) {
    digestError.value = errorText(err)
  } finally {
    digestLoading.value = false
  }
}

/** 只刷新最近发送结果与历史，不覆盖用户正在编辑的表单草稿 */
async function refreshDigestMeta(): Promise<void> {
  try {
    const overview = await getDigestOverview()
    if (digestOverview.value) {
      digestOverview.value = {
        ...digestOverview.value,
        last_result: overview.last_result,
        last_sent_date: overview.last_sent_date,
        history: overview.history,
      }
    } else {
      applyDigestOverview(overview)
    }
  } catch {
    /* 忽略：下次打开再刷新 */
  }
}

async function saveDigest(): Promise<void> {
  if (digestSaving.value) return
  if (!digestDraft.time) {
    ElMessage.warning('请选择推送时间')
    return
  }
  digestSaving.value = true
  try {
    applyDigestOverview(
      await saveDigestSubscription({
        enabled: digestDraft.enabled,
        frequency: digestDraft.frequency,
        time: digestDraft.time,
        weekday: Number(digestDraft.weekday),
      }),
    )
    ElMessage.success(
      digestDraft.enabled
        ? `已开启定时${digestDraft.frequency === 'weekly' ? '周报' : '日报'}`
        : '已保存，定时简报保持关闭',
    )
  } catch (err) {
    ElMessage.error(errorText(err))
  } finally {
    digestSaving.value = false
  }
}

async function runDigestPreview(): Promise<void> {
  if (digestPreviewing.value) return
  digestPreviewing.value = true
  try {
    digestPreview.value = await previewDigest(digestDraft.frequency)
  } catch (err) {
    ElMessage.error(errorText(err))
  } finally {
    digestPreviewing.value = false
  }
}

async function sendDigest(): Promise<void> {
  if (digestSending.value) return
  try {
    await ElMessageBox.confirm(
      '立即按最新数据生成一份简报送达管理员通知，并沿已配置的通知外发通道推送？',
      '立即发送简报',
      { type: 'info', confirmButtonText: '发送', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  digestSending.value = true
  try {
    const result = await sendDigestNow()
    digestPreview.value = result
    if (!result.ok) {
      ElMessage.warning(result.title || '暂无可用于生成简报的数据')
    } else if (result.notified_count) {
      ElMessage.success(`简报已发送（${result.notified_count} 位管理员）`)
    } else {
      ElMessage.warning('简报已生成，但当前没有可接收通知的管理员')
    }
    await refreshDigestMeta()
  } catch (err) {
    ElMessage.error(errorText(err))
  } finally {
    digestSending.value = false
  }
}
</script>

<template>
  <div class="dash-view">
    <div class="dash-inner">
      <header class="page-head">
        <div class="page-title">
          <h1>数据看板</h1>
          <p>{{ rangeLabel }} · {{ rangeText }} · 更新于 {{ updatedText }}</p>
        </div>
        <div class="page-actions dash-actions">
          <div class="dash-action-row">
            <div ref="rangeCapsuleEl" class="dash-range-capsule" role="tablist" aria-label="时间范围">
              <span
                class="dash-range-indicator"
                :class="{ ready: rangeIndicator.ready, moving: rangePulse }"
                aria-hidden="true"
                :style="{
                  width: `${rangeIndicator.width}px`,
                  height: `${rangeIndicator.height}px`,
                  transform: `translate(${rangeIndicator.left}px, ${rangeIndicator.top}px)`,
                }"
              ></span>
              <button
                v-for="item in RANGES"
                :key="item.value"
                type="button"
                role="tab"
                class="dash-range-btn"
                :class="{ active: days === item.value }"
                :aria-selected="days === item.value"
                @click="selectRange(item.value)"
              >
                <span class="dash-range-label">{{ item.label }}</span>
              </button>
            </div>
            <el-button class="target-manage-btn" @click="openTargetManage">
              <el-icon><Aim /></el-icon>
              目标
            </el-button>
            <el-button class="digest-btn" :class="{ 'is-on': digestEnabled }" @click="openDigest">
              <el-icon><Bell /></el-icon>
              {{ digestEnabled ? '简报 · 开' : '简报' }}
            </el-button>
            <el-button class="refresh-btn" :aria-busy="loading" @click="load">
              <el-icon :class="{ 'is-spinning': loading }"><Refresh /></el-icon>
              刷新
            </el-button>
          </div>
          <div
            class="dash-custom-row"
            :class="{ 'is-placeholder': !custom }"
            :aria-hidden="!custom"
          >
            <span class="dash-custom-label">自定义区间</span>
            <el-date-picker
              v-model="customRange"
              class="range-picker"
              type="daterange"
              value-format="YYYY-MM-DD"
              range-separator="至"
              start-placeholder="开始日期"
              end-placeholder="结束日期"
              :disabled="loading"
              :disabled-date="disabledFuture"
              :clearable="false"
              size="default"
              @change="onCustomChange"
            />
          </div>
        </div>
      </header>

      <el-alert
        v-if="error"
        class="dash-alert"
        type="error"
        :closable="false"
        show-icon
        :title="error"
      >
        <el-button text type="primary" @click="load">重试</el-button>
      </el-alert>

      <div v-loading="loading && !summary" class="dash-body">
        <section class="kpi-grid">
          <article
            v-for="kpi in kpis"
            :key="kpi.key"
            class="kpi-card"
            :class="{ clickable: Boolean(KPI_DRILL_QUESTIONS[kpi.key]) }"
            role="button"
            tabindex="0"
            :title="KPI_DRILL_QUESTIONS[kpi.key] ? '点击查看明细' : undefined"
            @click="drillKpi(kpi)"
            @keydown.enter.prevent="drillKpi(kpi)"
          >
            <div class="kpi-label">{{ kpi.label }}</div>
            <div class="kpi-value">
              <RollingNumber :text="kpi.display" />
              <span
                v-if="kpi.unit && !kpi.display.includes('万') && !kpi.display.includes(kpi.unit)"
                class="kpi-unit"
              >{{ kpi.unit }}</span>
            </div>
            <div class="kpi-delta" :class="deltaClass(kpi)">
              <span class="delta-arrow">{{ kpi.delta === null ? '' : kpi.delta > 0 ? '▲' : kpi.delta < 0 ? '▼' : '' }}</span>
              <span>{{ deltaText(kpi) }}</span>
              <span class="delta-suffix">环比</span>
            </div>
          </article>
        </section>

        <section v-if="advice && advice.length" class="chart-card advice-card">
          <div class="advice-head">
            <h3>今日预算建议</h3>
            <span class="muted">近 7 天 · 只读参考，请在投放平台人工执行</span>
          </div>
          <div class="advice-grid">
            <article
              v-for="item in advice.slice(0, 6)"
              :key="item.plan_id"
              class="advice-item"
              :class="ACTION_TONE[item.action]"
            >
              <div class="advice-item-head">
                <span class="advice-action">{{ item.action_label }}</span>
                <span class="advice-plan" :title="item.plan_name">{{ item.plan_name }}</span>
                <span class="muted advice-channel">{{ item.channel_label }}</span>
              </div>
              <ul class="advice-reasons">
                <li v-for="(reason, index) in item.reasons.slice(0, 2)" :key="index">{{ reason }}</li>
              </ul>
              <p class="advice-impact">→ {{ item.impact[0] }}</p>
              <p class="muted advice-metrics">
                消耗 ¥{{ Math.round(item.metrics.cost) }}
                <template v-if="item.metrics.roi !== null"> · ROI {{ item.metrics.roi }}</template>
                <template v-if="item.metrics.cpl !== null"> · CPL ¥{{ item.metrics.cpl }}</template>
              </p>
            </article>
          </div>
        </section>

        <section v-if="summary" class="chart-card target-card">
          <div class="chart-head">
            <h2>目标达成</h2>
            <div class="target-head-right">
              <span class="muted">按目标自身周期统计，参照日 {{ summary.end_date }}</span>
              <ExportMenu
                v-if="targets.length"
                :columns="targetExportColumns"
                :rows="targetExportRows"
                filename="目标达成"
                title="目标达成情况"
                :date-start="summary.start_date"
                :date-end="summary.end_date"
                source-note="按各目标自身周期与统计范围计算，参照日见数据截至列"
              />
            </div>
          </div>
          <div v-if="targets.length" class="target-grid">
            <article
              v-for="item in targets"
              :key="item.id"
              class="target-item clickable"
              :class="`is-${item.status}`"
              role="button"
              tabindex="0"
              title="点击查看该目标的达成趋势"
              @click="openTargetTrend(item)"
              @keydown.enter.prevent="openTargetTrend(item)"
            >
              <div class="target-head">
                <strong class="target-name" :title="item.name">{{ item.name }}</strong>
                <el-tag size="small" :type="targetStatusTagType(item)" effect="light">
                  {{ targetStatusLabel(item) }}
                </el-tag>
              </div>
              <div class="target-desc">
                {{ item.scope_label }} · {{ item.period_label }} · 目标
                {{ item.op === 'lte' ? '≤' : '≥' }} {{ item.target_text }}
              </div>
              <div class="target-values">
                <span class="target-actual">{{ item.actual_text }}</span>
                <span v-if="item.pct !== null" class="target-pct">达成率 {{ item.pct.toFixed(1) }}%</span>
              </div>
              <div class="target-bar" :aria-label="`达成率 ${item.pct ?? 0}%`">
                <div
                  class="target-bar-fill"
                  :class="{ achieved: item.achieved }"
                  :style="{ width: targetBarWidth(item) }"
                />
              </div>
              <div
                v-if="item.projection"
                class="target-forecast"
                :class="item.projection.will_achieve ? 'is-good' : 'is-bad'"
                :title="item.projection.text"
              >
                <span class="target-forecast-label">
                  {{ item.projection.finished ? '周期最终' : '周期末预测' }}
                </span>
                <span class="target-forecast-value">{{ item.projection.value_text }}</span>
                <span class="target-forecast-state">
                  {{
                    item.projection.finished
                      ? item.projection.will_achieve
                        ? '已达标'
                        : '未达标'
                      : item.projection.will_achieve
                        ? '预计达标'
                        : '预计未达标'
                  }}
                </span>
              </div>
              <div class="target-foot">
                <span :class="item.achieved ? 'target-good' : 'target-bad'">{{ item.gap_text }}</span>
                <span class="target-foot-right">
                  <span v-if="item.data_end" class="muted">截至 {{ item.data_end }}</span>
                  <span class="target-trend-link">趋势 ›</span>
                </span>
              </div>
            </article>
          </div>
          <el-empty v-else :image-size="56">
            <template #description>
              <span>还没有设定目标，点击右上角「目标」添加，例如「本月线索成本 ≤ 80 元」</span>
            </template>
          </el-empty>
        </section>

        <section class="chart-card trend-card">
          <div class="chart-head">
            <h2>消耗与线索成本趋势</h2>
            <el-checkbox-group v-model="visibleTrend" size="small" class="metric-toggles">
              <el-checkbox-button v-for="item in TREND_METRICS" :key="item.key" :value="item.key">
                {{ item.label }}
              </el-checkbox-button>
            </el-checkbox-group>
          </div>
          <EChart
            v-if="trend.length && visibleTrend.length"
            :option="trendOption"
            height="300px"
            merge-on-update
          />
          <el-empty v-else :description="visibleTrend.length ? '暂无趋势数据' : '请至少选择一个指标'" />
        </section>

        <div class="chart-grid">
          <section class="chart-card">
            <div class="chart-head">
              <h2>渠道消耗占比</h2>
              <span class="muted">按消耗</span>
            </div>
            <EChart v-if="channels.length" :option="channelOption" height="280px" merge-on-update />
            <el-empty v-else description="暂无渠道数据" />
          </section>

          <section class="chart-card">
            <div class="chart-head">
              <h2>计划消耗 TOP</h2>
              <span class="muted">按消耗降序</span>
            </div>
            <EChart v-if="plans.length" :option="planOption" height="300px" merge-on-update />
            <el-empty v-else description="暂无计划数据" />
          </section>
        </div>

        <section class="chart-card">
          <div class="chart-head">
            <h2>计划明细</h2>
            <span class="muted">筛选后 {{ filteredPlans.length }} / {{ plans.length }} 条</span>
            <div class="table-toolbar">
              <el-select v-model="planChannel" size="small" class="toolbar-select">
                <el-option value="all" label="全部渠道" />
                <el-option v-for="item in channelOptions" :key="item.value" :value="item.value" :label="item.label" />
              </el-select>
              <el-input
                v-model="planSearch"
                size="small"
                clearable
                placeholder="搜索计划名称"
                class="toolbar-input"
              />
              <ExportMenu
                :columns="planExportColumns"
                :rows="planExportRows"
                :filename="`ad-agent-plans-${rangeDays}d`"
                title="计划明细"
                question="数据看板 · 计划明细"
                :date-start="summary?.start_date"
                :date-end="summary?.end_date"
              />
            </div>
          </div>
          <el-table v-if="plans.length" :data="filteredPlans" size="small" max-height="420">
            <el-table-column prop="plan_name" label="计划名称" min-width="190" show-overflow-tooltip />
            <el-table-column label="渠道" width="90">
              <template #default="{ row }">{{ row.channel_label || row.channel }}</template>
            </el-table-column>
            <el-table-column prop="cost" label="消耗（元）" align="right" width="130" sortable>
              <template #default="{ row }">{{ fmtNum(row.cost) }}</template>
            </el-table-column>
            <el-table-column prop="leads" label="线索数" align="right" width="100" sortable>
              <template #default="{ row }">{{ fmtNum(row.leads, 0) }}</template>
            </el-table-column>
            <el-table-column prop="cpl" label="线索成本（元）" align="right" width="130" sortable>
              <template #default="{ row }">{{ fmtNum(row.cpl) }}</template>
            </el-table-column>
            <el-table-column prop="ctr" label="点击率" align="right" width="100" sortable>
              <template #default="{ row }">{{ fmtPercent(row.ctr) }}</template>
            </el-table-column>
            <el-table-column prop="cvr" label="转化率" align="right" width="100" sortable>
              <template #default="{ row }">{{ fmtPercent(row.cvr) }}</template>
            </el-table-column>
            <el-table-column prop="roi" label="投产比" align="right" width="100" sortable>
              <template #default="{ row }">
                <span :class="row.roi === null ? '' : row.roi >= 1 ? 'roi-good' : 'roi-bad'">{{ fmtNum(row.roi) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="90" fixed="right">
              <template #default="{ row }">
                <el-button text size="small" type="primary" @click="drillPlan(row.plan_name)">
                  问一句
                </el-button>
              </template>
            </el-table-column>
          </el-table>
          <el-empty v-else description="暂无计划数据" />
        </section>

        <section class="chart-card anomaly-card">
          <!-- drill 只跳转并填入输入框，由用户修改后手动发送 -->
          <AnomalyList :anomalies="anomalies" @drill="chatStore.navigateCompose" />
        </section>
      </div>
    </div>

    <el-dialog v-model="targetManageVisible" title="目标与预算" width="680px" append-to-body>
      <div class="target-manage">
        <div class="target-manage-head">
          <span class="muted">设定目标后，看板展示当前值与达成率，问答也会自动对照目标。</span>
          <el-button size="small" type="primary" plain :icon="Plus" @click="openTargetForm()">
            添加目标
          </el-button>
        </div>
        <p class="field-hint target-manage-hint">
          <span>
            也可以直接在对话框说：「本月线索成本目标不超过 80」「本周抖音 ROI 目标不低于 2」，我会自动设置或更新目标；说「删除本月线索成本目标」可删除对应目标。
          </span>
        </p>
        <div v-if="targetManageLoading" class="target-manage-loading">
          <el-skeleton :rows="3" animated />
        </div>
        <template v-else-if="targetOptions">
          <div v-if="!targetOptions.targets.length" class="target-manage-empty muted">
            还没有目标，点击「添加目标」创建第一条，例如「本月线索成本 ≤ 80 元」。
          </div>
          <div v-else class="target-rule-list">
            <div v-for="item in targetOptions.targets" :key="item.id" class="target-rule-row">
              <div class="target-rule-main">
                <div class="target-rule-title">
                  <strong>{{ item.name }}</strong>
                  <el-tag size="small" :type="item.enabled ? 'success' : 'info'" effect="light">
                    {{ item.enabled ? '启用中' : '已停用' }}
                  </el-tag>
                </div>
                <span class="muted">
                  {{ item.description }}{{ item.note ? ` · ${item.note}` : '' }}
                </span>
              </div>
              <div class="target-rule-actions">
                <el-switch
                  :model-value="item.enabled"
                  size="small"
                  @change="(val: string | number | boolean) => toggleTarget(item, Boolean(val))"
                />
                <el-button size="small" :icon="EditPen" @click="openTargetForm(item)" />
                <el-button size="small" type="danger" plain :icon="Delete" @click="removeTarget(item)" />
              </div>
            </div>
          </div>
        </template>
      </div>
    </el-dialog>

    <el-dialog
      v-model="targetFormVisible"
      :title="targetEditingId ? '编辑目标' : '添加目标'"
      width="600px"
      append-to-body
    >
      <el-form label-position="top" class="target-form">
        <el-form-item label="目标名称（可选，留空自动生成）">
          <el-input v-model="targetDraft.name" maxlength="80" placeholder="如：12月线索成本目标" />
        </el-form-item>
        <div class="form-grid">
          <el-form-item label="指标">
            <el-select
              v-model="targetDraft.metric"
              class="full-width"
              @change="onTargetMetricChange"
            >
              <el-option
                v-for="item in targetOptions?.metrics || []"
                :key="item.value"
                :label="`${item.label}（${item.value}）`"
                :value="item.value"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="目标方向与数值">
            <div class="target-value-row">
              <el-select v-model="targetDraft.op" class="target-op-select">
                <el-option
                  v-for="item in targetOptions?.ops || []"
                  :key="item.value"
                  :label="item.label"
                  :value="item.value"
                />
              </el-select>
              <el-input-number
                v-model="targetDraft.target_value"
                :min="0"
                :step="1"
                :precision="4"
                controls-position="right"
                class="target-value-input"
              />
            </div>
          </el-form-item>
        </div>
        <p class="field-hint">
          <span>
            点击率 / 转化率请填小数（0.02 表示 2%）；成本类选「≤」表示不高于目标，消耗 / ROI / 线索数选「≥」表示不低于目标。
          </span>
        </p>
        <div class="form-grid">
          <el-form-item label="统计周期">
            <el-select v-model="targetDraft.period_type" class="full-width">
              <el-option
                v-for="item in targetOptions?.periods || []"
                :key="item.value"
                :label="item.label"
                :value="item.value"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="对象范围">
            <el-select
              v-model="targetDraft.scope_type"
              class="full-width"
              @change="onTargetScopeChange"
            >
              <el-option
                v-for="item in targetOptions?.scopes || []"
                :key="item.value"
                :label="item.label"
                :value="item.value"
              />
            </el-select>
          </el-form-item>
        </div>
        <el-form-item v-if="targetDraft.period_type === 'custom'" label="自定义区间">
          <el-date-picker
            v-model="targetRange"
            type="daterange"
            value-format="YYYY-MM-DD"
            range-separator="至"
            start-placeholder="开始日期"
            end-placeholder="结束日期"
            class="full-width"
          />
        </el-form-item>
        <el-form-item v-if="targetDraft.scope_type === 'channel'" label="渠道">
          <el-select v-model="targetDraft.scope_value" class="full-width">
            <el-option
              v-for="item in targetOptions?.channels || []"
              :key="item.value"
              :label="`${item.label}（${item.value}）`"
              :value="item.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item
          v-else-if="targetDraft.scope_type === 'plan'"
          label="计划名称（需与 ad_plan.plan_name 完全一致）"
        >
          <el-input v-model="targetDraft.scope_value" maxlength="128" placeholder="如：抖音-计划3" />
        </el-form-item>
        <el-form-item label="备注（可选）">
          <el-input v-model="targetDraft.note" maxlength="120" placeholder="如：客户 12 月 KPI" />
        </el-form-item>
        <el-form-item label="启用状态">
          <el-switch v-model="targetDraft.enabled" active-text="启用" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="targetFormVisible = false">取消</el-button>
        <el-button type="primary" :loading="targetSaving" @click="saveTarget">
          {{ targetEditingId ? '保存' : '添加' }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="targetTrendVisible"
      :title="targetTrend ? `目标趋势 · ${targetTrend.name}` : '目标趋势'"
      width="720px"
      append-to-body
    >
      <div v-loading="targetTrendLoading" class="target-trend-body">
        <el-alert
          v-if="targetTrendError"
          class="target-trend-alert"
          type="error"
          :closable="false"
          show-icon
          :title="targetTrendError"
        />
        <template v-else-if="targetTrend">
          <div class="target-trend-meta">
            <span class="muted">
              {{ targetTrend.scope_label }} · {{ targetTrend.period_label }}（{{ targetTrend.period_start }} ~ {{ targetTrend.period_end }}）
            </span>
            <el-tag size="small" effect="light" :type="targetTrend.op === 'lte' ? 'warning' : 'success'">
              目标 {{ targetTrend.op === 'lte' ? '≤' : '≥' }} {{ targetTrend.target_text }}
            </el-tag>
          </div>
          <div
            v-if="targetTrend.projection"
            class="target-trend-projection"
            :class="targetTrend.projection.will_achieve ? 'is-good' : 'is-bad'"
          >
            <div class="target-trend-projection-main">
              <span class="target-trend-projection-tag">
                {{ targetTrend.projection.finished ? '周期已结束' : '周期末预测' }}
              </span>
              <strong>{{ targetTrend.projection.text }}</strong>
            </div>
            <span class="muted target-trend-projection-meta">
              已过 {{ targetTrend.projection.days_elapsed }} / {{ targetTrend.projection.days_total }} 天<template v-if="targetTrend.projection.days_left > 0"> · 剩余 {{ targetTrend.projection.days_left }} 天</template>
            </span>
          </div>
          <EChart
            v-if="targetTrend.points.length"
            :option="targetTrendOption"
            height="300px"
            merge-on-update
          />
          <el-empty
            v-else
            :image-size="56"
            description="当前周期内还没有该目标的数据，导入最新投放数据后再查看"
          />
          <p class="field-hint target-trend-hint">
            <span>按日累计当前周期内的实际值折算达成率；折线上的圆点绿色表示当天累计已达标，红色表示未达标，水平虚线为达标线 100%。</span>
          </p>
        </template>
        <el-skeleton v-else :rows="4" animated />
      </div>
    </el-dialog>

    <el-dialog v-model="digestVisible" title="定时投放简报" width="640px" append-to-body>
      <div v-loading="digestLoading" class="digest-body">
        <el-alert
          v-if="digestError"
          class="digest-alert"
          type="error"
          :closable="false"
          show-icon
          :title="digestError"
        />
        <p class="field-hint digest-intro">
          <span>
            按设定的时间自动生成日报 / 周报并写入管理员通知中心，同时沿「设置 → 通知」里已配置的外发通道（企业微信 / 飞书 / 钉钉 / 通用 webhook）推送。
          </span>
        </p>
        <div class="digest-switch-row">
          <div class="digest-switch-text">
            <strong>启用定时推送</strong>
            <span class="muted">
              最近发送：{{ digestOverview?.last_sent_date || '尚未发送' }}
            </span>
          </div>
          <el-switch v-model="digestDraft.enabled" inline-prompt active-text="开" inactive-text="关" :width="46" />
        </div>
        <el-form label-position="top" class="digest-form">
          <div class="form-grid">
            <el-form-item label="简报频率">
              <el-radio-group v-model="digestDraft.frequency">
                <el-radio-button
                  v-for="item in digestFrequencyOptions"
                  :key="String(item.value)"
                  :value="item.value"
                >
                  {{ item.label }}
                </el-radio-button>
              </el-radio-group>
            </el-form-item>
            <el-form-item v-if="digestDraft.frequency === 'weekly'" label="每周发送日">
              <el-select v-model="digestDraft.weekday" class="full-width">
                <el-option
                  v-for="item in digestWeekdayOptions"
                  :key="String(item.value)"
                  :label="item.label"
                  :value="Number(item.value)"
                />
              </el-select>
            </el-form-item>
            <el-form-item label="推送时间（每天到点后发送）">
              <el-time-picker
                v-model="digestDraft.time"
                format="HH:mm"
                value-format="HH:mm"
                :clearable="false"
                placeholder="选择时间"
                class="digest-time-picker"
              />
            </el-form-item>
          </div>
        </el-form>
        <p class="field-hint digest-basis">
          <span>
            日报：统计最新数据日当天，附日环比；周报：统计最新数据日往前 7 天，附周环比。内容包含核心指标、渠道表现、目标达成与指标异常。
          </span>
        </p>
        <div v-if="digestPreview || digestOverview?.last_result" class="digest-preview">
          <div class="digest-preview-head">
            <strong>{{ (digestPreview || digestOverview?.last_result)?.title || '简报内容' }}</strong>
            <span class="muted">
              <template v-if="digestPreview">
                {{ digestPreview.sent_at ? `已发送 ${digestPreview.sent_at}` : '预览（未发送）' }}
              </template>
              <template v-else-if="digestOverview?.last_result?.sent_at">
                上次发送 {{ digestOverview.last_result.sent_at }}
              </template>
            </span>
          </div>
          <p class="digest-preview-detail">
            {{ (digestPreview || digestOverview?.last_result)?.detail || '暂无内容' }}
          </p>
        </div>
      </div>
      <template #footer>
        <div class="digest-footer">
          <div class="digest-footer-left">
            <el-button :loading="digestPreviewing" @click="runDigestPreview">预览内容</el-button>
            <el-button :loading="digestSending" @click="sendDigest">立即发送</el-button>
          </div>
          <div class="digest-footer-right">
            <el-button @click="digestVisible = false">关闭</el-button>
            <el-button type="primary" :loading="digestSaving" @click="saveDigest">保存订阅</el-button>
          </div>
        </div>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.target-head-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

/* 页头操作：自定义区间单独成行，避免把预设按钮挤成一条长横排 */
.page-actions.dash-actions {
  flex-direction: column;
  align-items: flex-end;
  justify-content: flex-start;
  gap: 8px;
}

.dash-action-row {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 20px;
}

/* 时间范围切换：与全站胶囊横条切换同款滑块设计 */
.dash-range-capsule {
  position: relative;
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: color-mix(in srgb, var(--muted) 8%, transparent);
}

.dash-range-indicator {
  position: absolute;
  top: 0;
  left: 0;
  z-index: 0;
  border-radius: 999px;
  background: var(--brand-soft);
  box-shadow:
    0 1px 5px color-mix(in srgb, var(--brand) 20%, transparent),
    inset 0 0 0 1px color-mix(in srgb, var(--brand) 16%, transparent);
  pointer-events: none;
  opacity: 0;
  will-change: transform, width;
  transform-origin: center;
  transition: none;
}

.dash-range-indicator.ready {
  opacity: 1;
  transition:
    transform 0.42s cubic-bezier(0.3, 1.45, 0.45, 1),
    width 0.36s cubic-bezier(0.3, 1.45, 0.45, 1),
    opacity 0.16s ease;
}

.dash-range-indicator.ready.moving {
  animation: dash-range-indicator-stretch 0.42s cubic-bezier(0.3, 1.2, 0.4, 1);
}

@keyframes dash-range-indicator-stretch {
  0% {
    scale: 0.94 1;
  }
  38% {
    scale: 1.08 1.06;
  }
  72% {
    scale: 1.02 1;
  }
  100% {
    scale: 1 1;
  }
}

.dash-range-btn {
  position: relative;
  z-index: 1;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 6px 12px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12.5px;
  font-weight: 500;
  line-height: 1.25;
  white-space: nowrap;
  cursor: pointer;
  transition: color 0.22s ease;
}

.dash-range-btn:hover {
  color: var(--text);
}

.dash-range-btn.active {
  color: var(--brand);
}

.dash-range-label {
  display: inline-block;
  transform-origin: center;
}

.dash-range-btn.active .dash-range-label {
  animation: dash-range-label-pop 0.38s cubic-bezier(0.34, 1.56, 0.64, 1);
}

@keyframes dash-range-label-pop {
  0% {
    transform: scale(0.86);
    opacity: 0.45;
  }
  58% {
    transform: scale(1.1);
    opacity: 1;
  }
  100% {
    transform: scale(1);
    opacity: 1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .dash-range-indicator.ready {
    transition: opacity 0.12s ease;
  }

  .dash-range-indicator.ready.moving,
  .dash-range-btn.active .dash-range-label {
    animation: none;
  }
}

/* 图标始终在位，只做旋转；避免 loading 时按钮宽度变化带动整组横移 */
.refresh-btn {
  flex: 0 0 auto;
  min-width: 74px;
}

.digest-btn.is-on {
  color: var(--brand);
  border-color: color-mix(in srgb, var(--brand) 40%, var(--el-border-color));
}

/* 目标卡可点击查看趋势：沿用 KPI 卡的同款弹簧悬浮 */
.target-item.clickable {
  cursor: pointer;
  transition:
    transform 0.45s cubic-bezier(0.34, 1.56, 0.64, 1),
    box-shadow 0.45s cubic-bezier(0.34, 1.56, 0.64, 1);
}

.target-item.clickable:hover {
  transform: translateY(-2px);
  box-shadow: var(--lift-shadow);
}

.target-item.clickable:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 2px;
}

.target-foot-right {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.target-trend-link {
  color: var(--brand);
  white-space: nowrap;
}

.refresh-btn .el-icon.is-spinning {
  animation: refresh-spin 0.9s linear infinite;
}

@keyframes refresh-spin {
  to {
    transform: rotate(360deg);
  }
}

.dash-custom-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

/* 隐藏时保留占位，切换自定义不再把下方看板整体推动 */
.dash-custom-row.is-placeholder {
  visibility: hidden;
  pointer-events: none;
}

.dash-custom-label {
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
}

.dash-actions .range-picker {
  width: 272px;
}

@media (max-width: 960px) {
  .page-actions.dash-actions {
    width: 100%;
    align-items: stretch;
  }

  .dash-action-row {
    justify-content: flex-start;
  }

  .dash-custom-row {
    width: 100%;
  }

  .dash-actions .range-picker {
    flex: 1;
    width: auto;
  }
}

/* KPI 卡点击下钻：叠加全局弹簧悬浮（scoped specificity 高于全局 transition，需显式带上 transform/box-shadow） */
.kpi-card.clickable {
  cursor: pointer;
  transition:
    transform 0.45s cubic-bezier(0.34, 1.56, 0.64, 1),
    box-shadow 0.45s cubic-bezier(0.34, 1.56, 0.64, 1);
}

/* 趋势指标切换 */
.metric-toggles {
  margin-left: auto;
  white-space: nowrap;
}

/* 计划明细工具条 */
.table-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
}

.toolbar-select {
  width: 120px;
}

.toolbar-input {
  width: 180px;
}

/* 投产比红绿标示 */
.roi-good {
  color: var(--success);
}

.roi-bad {
  color: var(--danger);
}

/* 看板卡片统一间距：纵向由 dash-body 统一控制，栅格内部横纵使用同一间距 */
.dash-body {
  display: flex;
  flex-direction: column;
  gap: 24px;
}

.dash-body > .kpi-grid,
.dash-body > .chart-card,
.dash-body .chart-grid .chart-card {
  margin-bottom: 0;
}

.dash-body .kpi-grid,
.dash-body .chart-grid {
  gap: 24px;
}

.dash-body .anomaly-card {
  margin-top: 0;
}

@media (max-width: 768px) {
  .page-actions.dash-actions {
    align-items: stretch;
  }

  .dash-action-row {
    width: 100%;
    gap: 8px;
    flex-wrap: nowrap;
  }

  /* 窄屏把预设区间等分铺满，与刷新按钮保持同一行，避免刷新按钮单独换行 */
  .dash-range-capsule {
    display: flex;
    flex: 1 1 auto;
    min-width: 0;
  }

  .dash-range-btn {
    flex: 1 1 0;
    min-width: 0;
    padding-right: 4px;
    padding-left: 4px;
  }

  .refresh-btn {
    min-width: 64px;
    padding-right: 10px;
    padding-left: 10px;
  }

  /* 多一个按钮后：预设区间独占一行，目标/简报/刷新三等分，避免挤出换行 */
  .dash-action-row {
    flex-wrap: wrap;
  }

  .dash-range-capsule {
    flex: 1 1 100%;
  }

  .dash-action-row .target-manage-btn,
  .dash-action-row .digest-btn,
  .dash-action-row .refresh-btn {
    flex: 1 1 0;
    min-width: 0;
    padding-right: 8px;
    padding-left: 8px;
    margin-left: 0;
  }

  /* 未选自定义区间时不再保留隐藏的日期选择器占位，收回 40px 空白 */
  .dash-custom-row.is-placeholder {
    display: none;
  }

  .dash-custom-row {
    flex-wrap: wrap;
  }

  .dash-custom-label {
    display: none;
  }

  .dash-body {
    gap: 14px;
  }

  .dash-body .kpi-grid,
  .dash-body .chart-grid {
    gap: 10px;
  }

  .metric-toggles {
    margin-left: 0;
    white-space: normal;
  }

  .table-toolbar {
    width: 100%;
    margin-left: 0;
    flex-wrap: wrap;
  }

  .toolbar-select {
    flex: 1 1 110px;
    width: auto;
  }

  .toolbar-input {
    flex: 1 1 150px;
    width: auto;
  }
}

/* ================= 今日预算建议 ================= */
.advice-card {
  margin-top: 14px;
}

.advice-head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 10px;
}

.advice-head h3 {
  margin: 0;
  font-size: 14px;
}

.advice-head .muted {
  font-size: 12px;
}

.advice-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 10px;
}

.advice-item {
  border: 1px solid var(--border);
  border-left: 3px solid var(--muted);
  border-radius: 10px;
  padding: 10px 12px;
  font-size: 13px;
}

.advice-item.good { border-left-color: var(--success); }
.advice-item.warn { border-left-color: var(--warning); }
.advice-item.bad { border-left-color: var(--danger); }
.advice-item.info { border-left-color: var(--brand); }

.advice-item-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  min-width: 0;
}

.advice-action {
  flex-shrink: 0;
  font-size: 12px;
  font-weight: 700;
  border-radius: 6px;
  padding: 2px 8px;
}

.advice-item.good .advice-action { color: var(--success); background: color-mix(in srgb, var(--success) 12%, transparent); }
.advice-item.warn .advice-action { color: var(--warning); background: color-mix(in srgb, var(--warning) 14%, transparent); }
.advice-item.bad .advice-action { color: var(--danger); background: color-mix(in srgb, var(--danger) 12%, transparent); }
.advice-item.info .advice-action { color: var(--brand); background: color-mix(in srgb, var(--brand) 10%, transparent); }

.advice-plan {
  font-weight: 600;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.advice-channel {
  flex-shrink: 0;
  font-size: 12px;
}

.advice-reasons {
  margin: 0 0 6px;
  padding-left: 16px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.advice-impact {
  margin: 0 0 4px;
  font-size: 12px;
}

.advice-metrics {
  margin: 0;
  font-size: 11px;
}
</style>
