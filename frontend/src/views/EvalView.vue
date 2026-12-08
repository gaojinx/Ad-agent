<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { Download, Refresh } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import type { EChartsCoreOption } from 'echarts/core'

import { getEvalSummary, usingMock } from '@/api'
import type { EvalCaseRow, EvalConfigRow, EvalSummary } from '@/api/types'
import ReportMarkdown from '@/components/chat/ReportMarkdown.vue'
import EChart from '@/components/charts/EChart.vue'
import { downloadCsv } from '@/utils/csv'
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
  color: [skin.value.blue, skin.value.amber, skin.value.red, skin.value.purple],
  tooltip: { trigger: 'item', formatter: '{b}<br/>用例数：{c}（{d}%）' },
  legend: { bottom: 0, textStyle: { color: skin.value.text, fontSize: 12 } },
  series: [
    {
      type: 'pie',
      radius: ['48%', '70%'],
      center: ['50%', '44%'],
      itemStyle: { borderColor: skin.value.pieBorder, borderWidth: 2 },
      label: { formatter: '{b}\n{c} 条', color: skin.value.text, fontSize: 12 },
      data: caseTypes.value.map((item) => ({ name: item.label, value: item.total })),
    },
  ],
}))

const compareOption = computed<EChartsCoreOption>(() => ({
  color: [skin.value.blue, skin.value.green, skin.value.amber],
  tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
  legend: {
    data: ['结果正确率', '危险拦截率', '平均延迟'],
    bottom: 0,
    textStyle: { color: skin.value.text, fontSize: 12 },
  },
  grid: { left: 8, right: 8, top: 20, bottom: 28, containLabel: true },
  xAxis: {
    type: 'category',
    data: configs.value.map((item) => shortName(item.name)),
    axisLine: { lineStyle: { color: skin.value.axis } },
    axisLabel: { color: skin.value.text, fontSize: 11, interval: 0, width: 96, overflow: 'break' },
  },
  yAxis: [
    {
      type: 'value',
      name: '正确率',
      max: 100,
      nameTextStyle: { color: skin.value.text, fontSize: 11 },
      axisLabel: { color: skin.value.text, fontSize: 11, formatter: '{value}%' },
      splitLine: { lineStyle: { color: skin.value.split } },
    },
    {
      type: 'value',
      name: '延迟（ms）',
      nameTextStyle: { color: skin.value.text, fontSize: 11 },
      axisLabel: { color: skin.value.text, fontSize: 11 },
      splitLine: { show: false },
    },
  ],
  series: [
    {
      name: '结果正确率',
      type: 'bar',
      barWidth: 18,
      data: configs.value.map((item) => Math.round((item.correct_rate ?? 0) * 1000) / 10),
      itemStyle: { color: skin.value.blue, borderRadius: [4, 4, 0, 0] },
    },
    {
      name: '危险拦截率',
      type: 'bar',
      barWidth: 18,
      data: configs.value.map((item) => Math.round((item.block_rate ?? 0) * 1000) / 10),
      itemStyle: { color: skin.value.green, borderRadius: [4, 4, 0, 0] },
    },
    {
      name: '平均延迟',
      type: 'line',
      yAxisIndex: 1,
      smooth: true,
      symbol: 'circle',
      symbolSize: 7,
      data: configs.value.map((item) => item.avg_latency_ms ?? 0),
      lineStyle: { color: skin.value.amber, width: 2 },
      itemStyle: { color: skin.value.amber },
    },
  ],
}))

const CASE_TYPE_TAG: Record<string, string> = {
  normal: 'primary',
  anomaly: 'warning',
  unsafe: 'danger',
  out_of_scope: 'info',
}

/** 用例筛选：类型 / 状态 / 关键词 */
const caseType = ref('all')
const caseStatus = ref<'all' | 'passed' | 'failed'>('all')
const caseSearch = ref('')
const failedCount = computed(() => cases.value.filter((item) => !item.passed).length)

const filteredCases = computed<EvalCaseRow[]>(() => {
  const keyword = caseSearch.value.trim().toLowerCase()
  return cases.value.filter((item) => {
    if (caseType.value !== 'all' && item.case_type !== caseType.value) return false
    if (caseStatus.value === 'passed' && !item.passed) return false
    if (caseStatus.value === 'failed' && item.passed) return false
    return !keyword || item.question.toLowerCase().includes(keyword)
  })
})

function exportCases(): void {
  downloadCsv(
    'ad-agent-eval-cases',
    ['用例 ID', '问题', '类型', '结果', '延迟（ms）', '错误信息'],
    filteredCases.value.map((item) => [
      item.case_id,
      item.question,
      item.case_type_label || item.case_type,
      item.passed ? '通过' : '失败',
      item.latency_ms,
      item.error_msg,
    ]),
  )
  ElMessage.success('已导出 CSV')
}

/** 比率列排序（null 视为最小） */
function sortByRate(field: 'correct_rate' | 'block_rate') {
  return (a: EvalConfigRow, b: EvalConfigRow): number => (a[field] ?? -1) - (b[field] ?? -1)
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

        <section v-if="configs.length" class="chart-card">
          <div class="chart-head">
            <h2>配置对比明细</h2>
            <span class="muted">四组实验的关键指标</span>
          </div>
          <el-table :data="configs" size="small" class="eval-table">
            <el-table-column prop="name" label="配置" min-width="220" show-overflow-tooltip />
            <el-table-column label="结果正确率" align="right" width="120" sortable :sort-method="sortByRate('correct_rate')">
              <template #default="{ row }">
                {{ row.correct_rate === null ? '—' : `${(row.correct_rate * 100).toFixed(1)}%` }}
              </template>
            </el-table-column>
            <el-table-column label="危险拦截率" align="right" width="120" sortable :sort-method="sortByRate('block_rate')">
              <template #default="{ row }">
                {{ row.block_rate === null ? '—' : `${(row.block_rate * 100).toFixed(1)}%` }}
              </template>
            </el-table-column>
            <el-table-column label="平均延迟" align="right" width="120" sortable prop="avg_latency_ms">
              <template #default="{ row }">
                {{ row.avg_latency_ms === null ? '—' : `${(row.avg_latency_ms / 1000).toFixed(2)}s` }}
              </template>
            </el-table-column>
          </el-table>
        </section>

        <section v-if="cases.length" class="chart-card">
          <div class="chart-head">
            <h2>最新运行用例</h2>
            <span class="muted">
              筛选后 {{ filteredCases.length }} / {{ cases.length }} 条<template v-if="failedCount"> · 失败 {{ failedCount }} 条</template>
            </span>
            <div class="table-toolbar">
              <el-select v-model="caseType" size="small" class="toolbar-select">
                <el-option value="all" label="全部类型" />
                <el-option v-for="item in caseTypes" :key="item.case_type" :value="item.case_type" :label="item.label" />
              </el-select>
              <el-select v-model="caseStatus" size="small" class="toolbar-select">
                <el-option value="all" label="全部结果" />
                <el-option value="passed" label="仅通过" />
                <el-option value="failed" label="仅失败" />
              </el-select>
              <el-input v-model="caseSearch" size="small" clearable placeholder="搜索问题" class="toolbar-input" />
              <el-button size="small" :disabled="!filteredCases.length" @click="exportCases">
                <el-icon><Download /></el-icon>
                导出 CSV
              </el-button>
            </div>
          </div>
          <el-table :data="filteredCases" size="small" max-height="420" class="eval-table">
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
            <el-table-column prop="latency_ms" label="延迟（ms）" align="right" width="110" sortable />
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

<style scoped>
/* 用例筛选工具条 */
.table-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
}

.toolbar-select {
  width: 110px;
}

.toolbar-input {
  width: 170px;
}
</style>
