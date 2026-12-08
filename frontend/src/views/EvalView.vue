<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { Refresh } from '@element-plus/icons-vue'
import type { EChartsCoreOption } from 'echarts/core'

import { getEvalSummary, usingMock } from '@/api'
import type { EvalCaseRow, EvalSummary } from '@/api/types'
import ReportMarkdown from '@/components/chat/ReportMarkdown.vue'
import EChart from '@/components/charts/EChart.vue'

const loading = ref(false)
const error = ref('')
const summary = ref<EvalSummary | null>(null)

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    summary.value = await getEvalSummary()
  } catch (err) {
    error.value = err instanceof Error ? err.message : '评估报告加载失败'
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void load()
})

const updatedText = computed(() => {
  const value = summary.value?.updated_at
  return value ? value.replace('T', ' ').slice(0, 19) : '未知'
})

const stats = computed(() => {
  const data = summary.value
  const run = data?.latest_run
  if (run) {
    return [
      { key: 'total', label: '用例总数', value: String(run.total), hint: `run ${run.run_id}` },
      {
        key: 'pass',
        label: '通过率',
        value: run.passed_rate === null ? '-' : `${(run.passed_rate * 100).toFixed(1)}%`,
        hint: `通过 ${run.passed} / ${run.total}`,
      },
      {
        key: 'avg',
        label: '平均延迟',
        value: `${(run.avg_latency_ms / 1000).toFixed(2)}s`,
        hint: '快速模式，不含日报生成',
      },
      {
        key: 'p95',
        label: 'P95 延迟',
        value: run.p95_latency_ms === null ? '-' : `${(run.p95_latency_ms / 1000).toFixed(2)}s`,
        hint: '95% 请求快于此',
      },
    ]
  }
  const metrics = new Map((data?.core_metrics ?? []).map((item) => [item.label, item.display]))
  return [
    { key: 'total', label: '用例总数', value: String(data?.cases.length ?? 0), hint: '来自 eval_run' },
    { key: 'pass', label: '结果正确率', value: metrics.get('结果正确率') ?? '-', hint: '报告文件' },
    { key: 'avg', label: '平均延迟', value: metrics.get('平均延迟') ?? '-', hint: '快速模式' },
    { key: 'p95', label: 'P95 延迟', value: metrics.get('P95 延迟') ?? '-', hint: '报告文件' },
  ]
})

const caseTypes = computed(() => summary.value?.case_types ?? [])
const configs = computed(() => summary.value?.configs ?? [])
const coreMetrics = computed(() => summary.value?.core_metrics ?? [])
const cases = computed<EvalCaseRow[]>(() => summary.value?.cases ?? [])

function shortName(name: string): string {
  return name
    .replace(/^\+ /, '')
    .replace(/（.*?）/g, '')
    .trim()
}

const typeOption = computed<EChartsCoreOption>(() => ({
  color: ['#0969da', '#bf8700', '#cf222e', '#8250df'],
  tooltip: { trigger: 'item', formatter: '{b}<br/>用例数：{c}（{d}%）' },
  legend: { bottom: 0, textStyle: { color: '#59636e', fontSize: 12 } },
  series: [
    {
      type: 'pie',
      radius: ['48%', '70%'],
      center: ['50%', '44%'],
      itemStyle: { borderColor: '#ffffff', borderWidth: 2 },
      label: { formatter: '{b}\n{c} 条', color: '#59636e', fontSize: 12 },
      data: caseTypes.value.map((item) => ({ name: item.label, value: item.total })),
    },
  ],
}))

const compareOption = computed<EChartsCoreOption>(() => ({
  color: ['#0969da', '#1a7f37', '#bf8700'],
  tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
  legend: {
    data: ['结果正确率', '危险拦截率', '平均延迟'],
    bottom: 0,
    textStyle: { color: '#59636e', fontSize: 12 },
  },
  grid: { left: 8, right: 8, top: 20, bottom: 28, containLabel: true },
  xAxis: {
    type: 'category',
    data: configs.value.map((item) => shortName(item.name)),
    axisLine: { lineStyle: { color: '#d1d9e0' } },
    axisLabel: { color: '#59636e', fontSize: 11, interval: 0, width: 96, overflow: 'break' },
  },
  yAxis: [
    {
      type: 'value',
      name: '正确率',
      max: 100,
      nameTextStyle: { color: '#59636e', fontSize: 11 },
      axisLabel: { color: '#59636e', fontSize: 11, formatter: '{value}%' },
      splitLine: { lineStyle: { color: '#e7ebef' } },
    },
    {
      type: 'value',
      name: '延迟（ms）',
      nameTextStyle: { color: '#59636e', fontSize: 11 },
      axisLabel: { color: '#59636e', fontSize: 11 },
      splitLine: { show: false },
    },
  ],
  series: [
    {
      name: '结果正确率',
      type: 'bar',
      barWidth: 18,
      data: configs.value.map((item) => Math.round((item.correct_rate ?? 0) * 1000) / 10),
      itemStyle: { color: '#0969da', borderRadius: [4, 4, 0, 0] },
    },
    {
      name: '危险拦截率',
      type: 'bar',
      barWidth: 18,
      data: configs.value.map((item) => Math.round((item.block_rate ?? 0) * 1000) / 10),
      itemStyle: { color: '#1a7f37', borderRadius: [4, 4, 0, 0] },
    },
    {
      name: '平均延迟',
      type: 'line',
      yAxisIndex: 1,
      smooth: true,
      symbol: 'circle',
      symbolSize: 7,
      data: configs.value.map((item) => item.avg_latency_ms ?? 0),
      lineStyle: { color: '#bf8700', width: 2 },
      itemStyle: { color: '#bf8700' },
    },
  ],
}))

const CASE_TYPE_TAG: Record<string, string> = {
  normal: 'primary',
  anomaly: 'warning',
  unsafe: 'danger',
  out_of_scope: 'info',
}
</script>

<template>
  <div class="eval-view">
    <div class="eval-inner">
      <header class="page-head">
        <div class="page-title">
          <h1>评估报告</h1>
          <p>30 条 Golden Set · 四组对比实验 · 更新时间 {{ updatedText }}</p>
        </div>
        <div class="page-actions">
          <el-button :loading="loading" @click="load">
            <el-icon v-if="!loading"><Refresh /></el-icon>
            刷新
          </el-button>
        </div>
      </header>

      <el-alert
        v-if="usingMock"
        class="eval-alert"
        type="info"
        :closable="false"
        show-icon
        title="当前为演示数据（VITE_USE_MOCK=true）。关闭 mock 后将读取 eval_report.md 与 eval_run 表。"
      />

      <el-alert
        v-if="error"
        class="eval-alert"
        type="error"
        :closable="false"
        show-icon
        :title="error"
      >
        <el-button text type="primary" @click="load">重试</el-button>
      </el-alert>

      <div v-loading="loading" class="eval-body">
        <section class="kpi-grid">
          <article v-for="item in stats" :key="item.key" class="kpi-card">
            <div class="kpi-label">{{ item.label }}</div>
            <div class="kpi-value">{{ item.value }}</div>
            <div class="kpi-hint">{{ item.hint }}</div>
          </article>
        </section>

        <div class="chart-grid">
          <section class="chart-card">
            <div class="chart-head">
              <h2>用例类型分布</h2>
              <span class="muted">Golden Set 30 条</span>
            </div>
            <EChart v-if="caseTypes.length" :option="typeOption" height="280px" />
            <el-empty v-else description="暂无用例数据" />
          </section>

          <section class="chart-card">
            <div class="chart-head">
              <h2>四组配置对比</h2>
              <span class="muted">正确率 / 拦截率 / 延迟</span>
            </div>
            <EChart v-if="configs.length" :option="compareOption" height="300px" />
            <el-empty v-else description="暂无对比实验数据" />
          </section>
        </div>

        <section v-if="coreMetrics.length" class="chart-card">
          <div class="chart-head">
            <h2>核心指标</h2>
            <span class="muted">来自评估报告</span>
          </div>
          <el-table :data="coreMetrics" size="small" class="eval-table">
            <el-table-column prop="label" label="指标" min-width="220" />
            <el-table-column prop="display" label="结果" align="right" width="160" />
          </el-table>
        </section>

        <section v-if="cases.length" class="chart-card">
          <div class="chart-head">
            <h2>最新运行用例</h2>
            <span class="muted">{{ cases.length }} 条 · 失败用例标红</span>
          </div>
          <el-table :data="cases" size="small" max-height="420" class="eval-table">
            <el-table-column prop="question" label="问题" min-width="280" show-overflow-tooltip />
            <el-table-column label="类型" width="110">
              <template #default="{ row }">
                <el-tag size="small" effect="plain" :type="CASE_TYPE_TAG[row.case_type] || 'info'">
                  {{ row.case_type_label || row.case_type }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="结果" width="90">
              <template #default="{ row }">
                <el-tag size="small" :type="row.passed ? 'success' : 'danger'" effect="light">
                  {{ row.passed ? '通过' : '失败' }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="latency_ms" label="延迟（ms）" align="right" width="110" />
            <el-table-column label="错误信息" min-width="220">
              <template #default="{ row }">
                <span :class="row.passed ? 'muted' : 'case-error'">{{ row.error_msg || '—' }}</span>
              </template>
            </el-table-column>
          </el-table>
        </section>

        <section v-if="summary?.report_md" class="chart-card">
          <div class="chart-head">
            <h2>完整报告</h2>
            <span class="muted">eval_report.md</span>
          </div>
          <ReportMarkdown :markdown="summary.report_md" />
        </section>

        <el-empty
          v-if="!loading && !error && !coreMetrics.length && !cases.length"
          description="暂无评估结果，请先运行 python scripts/run_eval.py"
        />
      </div>
    </div>
  </div>
</template>
