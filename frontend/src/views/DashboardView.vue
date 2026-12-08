<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { Refresh } from '@element-plus/icons-vue'
import type { EChartsCoreOption } from 'echarts/core'

import { getDashboardSummary, usingMock } from '@/api'
import type { Anomaly, DashboardSummary, KpiItem } from '@/api/types'
import AnomalyList from '@/components/chat/AnomalyList.vue'
import EChart from '@/components/charts/EChart.vue'
import { useThemeStore } from '@/stores/theme'

const themeStore = useThemeStore()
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
const loading = ref(false)
const error = ref('')
const summary = ref<DashboardSummary | null>(null)

const RANGES = [
  { value: 7, label: '近 7 天' },
  { value: 30, label: '近 30 天' },
  { value: 90, label: '近 90 天' },
]

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    summary.value = await getDashboardSummary(days.value)
  } catch (err) {
    error.value = err instanceof Error ? err.message : '看板数据加载失败'
  } finally {
    loading.value = false
  }
}

onMounted(() => {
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
  })),
)

const rangeText = computed(() => {
  const data = summary.value
  if (!data || !data.start_date) return '暂无数据'
  return `${data.start_date} ~ ${data.end_date}`
})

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

const trendOption = computed<EChartsCoreOption>(() => ({
  color: [skin.value.blue, skin.value.red],
  tooltip: { trigger: 'axis' },
  legend: {
    data: ['消耗', '线索成本'],
    top: 0,
    right: 0,
    textStyle: { color: skin.value.text, fontSize: 12 },
  },
  grid: { left: 8, right: 8, top: 36, bottom: 4, containLabel: true },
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
      name: '消耗（元）',
      nameTextStyle: { color: skin.value.text, fontSize: 11 },
      axisLabel: { color: skin.value.text, fontSize: 11, formatter: (value: number) => `${Math.round(value / 10000)}万` },
      splitLine: { lineStyle: { color: skin.value.split } },
    },
    {
      type: 'value',
      name: 'CPL（元）',
      nameTextStyle: { color: skin.value.text, fontSize: 11 },
      axisLabel: { color: skin.value.text, fontSize: 11 },
      splitLine: { show: false },
    },
  ],
  series: [
    {
      name: '消耗',
      type: 'line',
      smooth: true,
      symbol: 'none',
      data: trend.value.map((item) => Math.round(item.cost)),
      lineStyle: { width: 2, color: skin.value.blue },
      itemStyle: { color: skin.value.blue },
      areaStyle: { color: 'skin.value.area' },
    },
    {
      name: '线索成本',
      type: 'line',
      yAxisIndex: 1,
      smooth: true,
      symbol: 'none',
      data: trend.value.map((item) => item.cpl ?? 0),
      lineStyle: { width: 2, type: 'dashed', color: skin.value.red },
      itemStyle: { color: skin.value.red },
    },
  ],
}))

const channelOption = computed<EChartsCoreOption>(() => ({
  color: [skin.value.blue, skin.value.green, skin.value.amber, skin.value.purple],
  tooltip: {
    trigger: 'item',
    formatter: '{b}<br/>消耗：{c} 元（{d}%）',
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
  tooltip: {
    trigger: 'axis',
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
          <p>近 {{ days }} 天 · {{ rangeText }} · 数据来源 ad_stat</p>
        </div>
        <div class="page-actions">
          <el-radio-group v-model="days" :disabled="loading" @change="load">
            <el-radio-button v-for="item in RANGES" :key="item.value" :value="item.value">
              {{ item.label }}
            </el-radio-button>
          </el-radio-group>
          <el-button :loading="loading" @click="load">
            <el-icon v-if="!loading"><Refresh /></el-icon>
            刷新
          </el-button>
        </div>
      </header>

      <el-alert
        v-if="usingMock"
        class="dash-alert"
        type="info"
        :closable="false"
        show-icon
        title="当前为演示数据（VITE_USE_MOCK=true）。关闭 mock 后将读取数据库真实投放数据。"
      />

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

      <div v-loading="loading" class="dash-body">
        <section class="kpi-grid">
          <article v-for="kpi in kpis" :key="kpi.key" class="kpi-card">
            <div class="kpi-label">{{ kpi.label }}</div>
            <div class="kpi-value">
              {{ kpi.display }}
              <span v-if="kpi.unit && !kpi.display.includes('万')" class="kpi-unit">{{ kpi.unit }}</span>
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
            <span class="muted">按日聚合 · CPL 取当日 cost / leads</span>
          </div>
          <EChart v-if="trend.length" :option="trendOption" height="300px" />
          <el-empty v-else description="暂无趋势数据" />
        </section>

        <div class="chart-grid">
          <section class="chart-card">
            <div class="chart-head">
              <h2>渠道消耗占比</h2>
              <span class="muted">按消耗</span>
            </div>
            <EChart v-if="channels.length" :option="channelOption" height="280px" />
            <el-empty v-else description="暂无渠道数据" />
          </section>

          <section class="chart-card">
            <div class="chart-head">
              <h2>计划消耗 TOP</h2>
              <span class="muted">按消耗降序</span>
            </div>
            <EChart v-if="plans.length" :option="planOption" height="300px" />
            <el-empty v-else description="暂无计划数据" />
          </section>
        </div>

        <section class="chart-card anomaly-card">
          <AnomalyList :anomalies="anomalies" />
        </section>
      </div>
    </div>
  </div>
</template>
