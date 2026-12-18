<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'

import { Refresh } from '@element-plus/icons-vue'
import type { EChartsCoreOption } from 'echarts/core'

import { getDashboardSummary } from '@/api'
import type { Anomaly, DashboardSummary, KpiItem } from '@/api/types'
import AnomalyList from '@/components/chat/AnomalyList.vue'
import EChart from '@/components/charts/EChart.vue'
import ExportMenu from '@/components/common/ExportMenu.vue'
import RollingNumber from '@/components/common/RollingNumber.vue'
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
            <el-radio-group v-model="days" @change="onRangeChange">
              <el-radio-button v-for="item in RANGES" :key="item.value" :value="item.value">
                {{ item.label }}
              </el-radio-button>
            </el-radio-group>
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
  </div>
</template>

<style scoped>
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

/* 图标始终在位，只做旋转；避免 loading 时按钮宽度变化带动整组横移 */
.refresh-btn {
  flex: 0 0 auto;
  min-width: 74px;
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
  .dash-action-row :deep(.el-radio-group) {
    display: flex;
    flex: 1 1 auto;
    min-width: 0;
  }

  .dash-action-row :deep(.el-radio-button) {
    flex: 1 1 0;
    min-width: 0;
  }

  .dash-action-row :deep(.el-radio-button__inner) {
    width: 100%;
    padding-right: 4px;
    padding-left: 4px;
  }

  .refresh-btn {
    min-width: 64px;
    padding-right: 10px;
    padding-left: 10px;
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
</style>
