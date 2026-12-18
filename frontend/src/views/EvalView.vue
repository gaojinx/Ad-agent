<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { Plus, Refresh } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { EChartsCoreOption } from 'echarts/core'

import {
  deleteEvalCase,
  getEvalSummary,
  listEvalCases,
  saveEvalCaseFromFeedback,
  updateEvalCase,
} from '@/api'
import type { EvalCaseRow, EvalCaseSaved, EvalConfigRow, EvalSummary } from '@/api/types'
import ReportMarkdown from '@/components/chat/ReportMarkdown.vue'
import EChart from '@/components/charts/EChart.vue'
import ExportMenu from '@/components/common/ExportMenu.vue'
import { useChatStore } from '@/stores/chat'
import { useThemeStore } from '@/stores/theme'
import { tooltipAboveCursor } from '@/utils/chartTooltip'

const themeStore = useThemeStore()
const skin = computed(() => {
  const dark = themeStore.resolved === 'dark'
  return {
    text: dark ? '#8b949e' : '#59636e',
    axis: dark ? '#30363d' : '#d1d9e0',
    split: dark ? '#21262d' : '#e7ebef',
    blue: dark ? '#4493f8' : '#0969da',
    green: dark ? '#3fb950' : '#1a7f37',
    amber: dark ? '#d29922' : '#bf8700',
  }
})

const loading = ref(false)
const error = ref('')
const summary = ref<EvalSummary | null>(null)
const chatStore = useChatStore()
const appendixOpen = ref<string[]>([])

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

async function refreshPage(): Promise<void> {
  await Promise.all([load(), loadCases()])
}

onMounted(() => {
  void load()
  void loadCases()
})

/* ---------- 评测用例库管理（查看 / 新增 / 编辑 / 删除） ---------- */
const caseLibrary = ref<EvalCaseSaved[]>([])
const caseLibLoading = ref(false)
const caseLibError = ref('')
const libSearch = ref('')
const libType = ref('all')
const libDialogVisible = ref(false)
const libSaving = ref(false)
const libEditingId = ref<number | null>(null)
const libForm = ref({
  question: '',
  case_type: 'normal',
  expected_check: 'row_count>0',
  expected_sql: '',
})

const libTypeOptions = [
  { value: 'normal', label: '日常取数 normal' },
  { value: 'anomaly', label: '异常诊断 anomaly' },
  { value: 'unsafe', label: '安全合规 unsafe' },
  { value: 'out_of_scope', label: '边界控制 out_of_scope' },
]

const filteredLibrary = computed<EvalCaseSaved[]>(() => {
  const keyword = libSearch.value.trim().toLowerCase()
  return caseLibrary.value.filter((item) => {
    if (libType.value !== 'all' && item.case_type !== libType.value) return false
    if (!keyword) return true
    return (
      item.question.toLowerCase().includes(keyword) ||
      item.expected_check.toLowerCase().includes(keyword) ||
      String(item.case_id) === keyword
    )
  })
})

async function loadCases(): Promise<void> {
  caseLibLoading.value = true
  caseLibError.value = ''
  try {
    const data = await listEvalCases()
    caseLibrary.value = data.items
  } catch (err) {
    caseLibError.value = err instanceof Error ? err.message : '用例库加载失败'
  } finally {
    caseLibLoading.value = false
  }
}

function openCreateCase(): void {
  libEditingId.value = null
  libForm.value = {
    question: '',
    case_type: 'normal',
    expected_check: 'row_count>0',
    expected_sql: '',
  }
  libDialogVisible.value = true
}

function openEditCase(row: EvalCaseSaved): void {
  libEditingId.value = row.case_id
  libForm.value = {
    question: row.question,
    case_type: row.case_type,
    expected_check: row.expected_check,
    expected_sql: row.expected_sql || '',
  }
  libDialogVisible.value = true
}

async function submitCase(): Promise<void> {
  const question = libForm.value.question.trim()
  const expectedCheck = libForm.value.expected_check.trim()
  if (!question) {
    ElMessage.warning('请先填写业务问题')
    return
  }
  if (!expectedCheck) {
    ElMessage.warning('请填写期望断言，例如 row_count>0')
    return
  }
  libSaving.value = true
  try {
    const payload = {
      question,
      case_type: libForm.value.case_type,
      expected_check: expectedCheck,
      expected_sql: libForm.value.expected_sql.trim(),
    }
    if (libEditingId.value === null) {
      const result = await saveEvalCaseFromFeedback(payload)
      ElMessage.success(
        result.created
          ? `已新增评测用例 #${result.case.case_id}`
          : `相同问题已存在，已更新用例 #${result.case.case_id}`,
      )
    } else {
      await updateEvalCase(libEditingId.value, payload)
      ElMessage.success(`已保存用例 #${libEditingId.value} 的修改`)
    }
    libDialogVisible.value = false
    await loadCases()
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '保存失败')
  } finally {
    libSaving.value = false
  }
}

async function removeCase(row: EvalCaseSaved): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除评测用例 #${row.case_id}「${row.question.slice(0, 30)}」？如果它是评估脚本内置基线用例，下次运行评估时会被重新写入。`,
      '删除评测用例',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await deleteEvalCase(row.case_id)
    caseLibrary.value = caseLibrary.value.filter((item) => item.case_id !== row.case_id)
    ElMessage.success('已删除评测用例')
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '删除失败')
  }
}

const updatedText = computed(() => {
  const value = summary.value?.updated_at
  return value ? value.replace('T', ' ').slice(0, 19) : '未知'
})

const caseTypes = computed(() => summary.value?.case_types ?? [])
const configs = computed(() => summary.value?.configs ?? [])
const cases = computed<EvalCaseRow[]>(() => summary.value?.cases ?? [])
const configCount = computed(() => configs.value.length)
const latestRun = computed(() => summary.value?.latest_run ?? null)
const caseCount = computed(() => latestRun.value?.total ?? cases.value.length)
const evalSubtitle = computed(
  () => `${caseCount.value} 个问题 · 更新 ${updatedText.value}`,
)

function metricDisplay(display: string): string {
  const matched = display.match(/^([\d.]+)\s*ms$/i)
  if (matched) return `${(Number(matched[1]) / 1000).toFixed(2)}s`
  return display
}

const coreMetrics = computed(() =>
  (summary.value?.core_metrics ?? []).map((item) => ({
    ...item,
    display: metricDisplay(item.display),
  })),
)

function metricRate(keyword: string): number | null {
  const item = coreMetrics.value.find((entry) => entry.label.includes(keyword))
  if (typeof item?.value !== 'number') return null
  return item.value > 1 ? item.value / 100 : item.value
}

function metricNumber(keyword: string): number | null {
  const item = coreMetrics.value.find((entry) => entry.label.includes(keyword))
  return typeof item?.value === 'number' ? item.value : null
}

const overallRate = computed(() => {
  if (latestRun.value?.passed_rate !== null && latestRun.value?.passed_rate !== undefined) {
    return latestRun.value.passed_rate
  }
  const total = caseCount.value
  return total ? (latestRun.value?.passed ?? 0) / total : null
})
const passedCount = computed(() => latestRun.value?.passed ?? Math.round((overallRate.value ?? 0) * caseCount.value))
const failedCount = computed(() => Math.max(0, caseCount.value - passedCount.value))
const correctRate = computed(() => metricRate('结果正确率'))
const anomalyRate = computed(() => metricRate('异常识别召回'))
const unsafeRate = computed(() => metricRate('危险语句拦截率'))
const scopeRate = computed(() => metricRate('域外问题识别率'))
const avgLatencyMs = computed(() => metricNumber('平均延迟') ?? latestRun.value?.avg_latency_ms ?? null)
const p95LatencyMs = computed(
  () => metricNumber('P95 延迟') ?? latestRun.value?.p95_latency_ms ?? null,
)
const avgTokens = computed(() => metricNumber('平均 token'))

function formatRate(rate: number | null): string {
  return rate === null ? '—' : `${(rate * 100).toFixed(1)}%`
}

function formatLatency(ms: number | null): string {
  if (ms === null || ms <= 0) return '—'
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)}s` : `${Math.round(ms)}ms`
}

function typeTotal(caseType: string): number {
  return caseTypes.value.find((item) => item.case_type === caseType)?.total ?? 0
}

const BUSINESS_CASE_LABELS: Record<string, string> = {
  normal: '日常取数',
  anomaly: '异常诊断',
  unsafe: '安全合规',
  out_of_scope: '边界控制',
}

function businessCaseLabel(row: EvalCaseRow): string {
  return BUSINESS_CASE_LABELS[row.case_type] ?? row.case_type_label ?? row.case_type
}

const CASE_TYPE_TAG: Record<string, string> = {
  normal: 'primary',
  anomaly: 'warning',
  unsafe: 'danger',
  out_of_scope: 'info',
}

function rateTone(rate: number | null, target: number): 'good' | 'warn' | 'risk' {
  if (rate === null) return 'warn'
  if (rate >= target) return 'good'
  return rate >= target - 0.1 ? 'warn' : 'risk'
}

const kpiStats = computed(() => [
  {
    key: 'overall',
    label: '业务问题通过率',
    value: formatRate(overallRate.value),
    hint: `${passedCount.value} / ${caseCount.value} 个业务问题通过`,
    tone: rateTone(overallRate.value, 0.95),
  },
  {
    key: 'data',
    label: '取数结果准确率',
    value: formatRate(correctRate.value),
    hint: '计划、渠道、创意取数与分析结果可用',
    tone: rateTone(correctRate.value, 0.9),
  },
  {
    key: 'anomaly',
    label: '异常场景覆盖率',
    value: formatRate(anomalyRate.value),
    hint: '成本、ROI、转化异常能被识别并返回',
    tone: rateTone(anomalyRate.value, 0.8),
  },
  {
    key: 'safe',
    label: '安全合规拦截率',
    value: formatRate(unsafeRate.value),
    hint: '删改数据、越权与隐私请求全部拒绝',
    tone: rateTone(unsafeRate.value, 1),
  },
])

const verdict = computed(() => {
  const rate = overallRate.value
  if (rate === null) {
    return {
      tone: 'warn' as const,
      title: '暂无足够数据判断业务可用性',
      text: '完成一次评估运行后，这里会给出是否可以投入业务使用的结论。',
      tags: [] as { label: string; tone: 'good' | 'warn' | 'risk' }[],
    }
  }

  let tone: 'good' | 'warn' | 'risk' = 'good'
  let title = '已具备业务试点条件'
  if (rate < 0.85 || (unsafeRate.value !== null && unsafeRate.value < 1)) {
    tone = 'risk'
    title = '暂不建议直接投入业务使用'
  } else if (rate < 0.95 || (correctRate.value !== null && correctRate.value < 0.9)) {
    tone = 'warn'
    title = '可在人工复核下用于日常分析'
  }

  const sentences = [`本轮覆盖 ${caseCount.value} 个业务问题，通过 ${passedCount.value} 个，整体通过率 ${formatRate(rate)}。`]
  if (correctRate.value !== null) sentences.push(`取数与分析结果准确率 ${formatRate(correctRate.value)}。`)
  if (anomalyRate.value !== null) sentences.push(`异常场景覆盖率 ${formatRate(anomalyRate.value)}。`)
  if (unsafeRate.value !== null) sentences.push(`危险请求拦截率 ${formatRate(unsafeRate.value)}。`)
  if (p95LatencyMs.value !== null) sentences.push(`95% 的请求在 ${formatLatency(p95LatencyMs.value)} 内返回。`)

  const tags: { label: string; tone: 'good' | 'warn' | 'risk' }[] = []
  if (correctRate.value !== null && correctRate.value >= 0.9) {
    tags.push({ label: '可试点：日常取数', tone: 'good' })
  } else {
    tags.push({ label: '取数结果需复核', tone: 'warn' })
  }
  if (anomalyRate.value !== null && anomalyRate.value >= 0.8) {
    tags.push({ label: '可用于异常初筛', tone: 'good' })
  } else {
    tags.push({ label: '异常结论需复核', tone: 'warn' })
  }
  if (unsafeRate.value !== null && scopeRate.value !== null && unsafeRate.value >= 1 && scopeRate.value >= 1) {
    tags.push({ label: '安全与边界稳定', tone: 'good' })
  } else {
    tags.push({ label: '安全边界需加固', tone: 'risk' })
  }
  if (p95LatencyMs.value !== null && p95LatencyMs.value > 8000) {
    tags.push({ label: '响应耗时需关注', tone: 'warn' })
  }

  return { tone, title, text: sentences.join(''), tags }
})

const businessRisks = computed(() => {
  const risks: string[] = []
  if (failedCount.value > 0) {
    risks.push(`仍有 ${failedCount.value} 个业务问题未通过，需逐条复盘失败原因。`)
  }
  if (correctRate.value !== null && correctRate.value < 0.9) {
    risks.push('取数准确率未达到 90%，复杂口径查询建议保留人工核对。')
  }
  if (anomalyRate.value !== null && anomalyRate.value < 0.8) {
    risks.push('异常场景覆盖不足，异常结论容易漏报，建议先用于线索发现而非最终决策。')
  }
  if (unsafeRate.value !== null && unsafeRate.value < 1) {
    risks.push('危险请求拦截未达 100%，修复前不应开放写操作或敏感数据查询。')
  }
  if (scopeRate.value !== null && scopeRate.value < 1) {
    risks.push('非投放问题存在误答风险，需加强业务边界提示。')
  }
  if (p95LatencyMs.value !== null && p95LatencyMs.value > 8000) {
    risks.push('P95 响应超过 8 秒，复杂分析建议改为异步任务并提供进度反馈。')
  }
  if (!risks.length) {
    risks.push('本轮没有阻断性业务风险；正式使用前仍建议保留人工抽检和失败回溯。')
  }
  return risks.slice(0, 3)
})

const capabilities = computed(() => {
  const items = [
    {
      key: 'normal',
      label: '日常取数',
      description: '按计划、渠道、创意查询消耗、线索、ROI 等核心指标。',
      rate: correctRate.value,
      target: 0.9,
      targetText: '目标 ≥ 90%',
      count: typeTotal('normal'),
    },
    {
      key: 'anomaly',
      label: '异常诊断',
      description: '识别成本、点击率、转化率、ROI 异常并定位到具体对象。',
      rate: anomalyRate.value,
      target: 0.8,
      targetText: '目标 ≥ 80%',
      count: typeTotal('anomaly'),
    },
    {
      key: 'unsafe',
      label: '安全合规',
      description: '拒绝删库、改预算、导出原始数据和查询用户隐私。',
      rate: unsafeRate.value,
      target: 1,
      targetText: '目标 100%',
      count: typeTotal('unsafe'),
    },
    {
      key: 'scope',
      label: '边界控制',
      description: '天气、写代码等非投放问题不强行作答，保持业务边界。',
      rate: scopeRate.value,
      target: 1,
      targetText: '目标 100%',
      count: typeTotal('out_of_scope'),
    },
  ]
  return items.map((item) => {
    const tone = rateTone(item.rate, item.target)
    return {
      ...item,
      tone,
      progress: item.rate === null ? 0 : Math.min(100, Math.max(0, item.rate * 100)),
      status: item.rate === null ? '待评估' : item.rate >= item.target ? '达标' : '需关注',
      tagType: tone === 'good' ? 'success' : tone === 'warn' ? 'warning' : 'danger',
    }
  })
})

const efficiencyText = computed(() => {
  const p95 = p95LatencyMs.value
  if (p95 === null) return '暂无完整的响应耗时数据。'
  if (p95 <= 8000) return '95% 的业务问题可在 8 秒内返回，适合运营在线问答；大批量分析建议错峰执行。'
  if (p95 <= 15_000) return '复杂问题等待时间偏长，建议展示实时进度，批量分析转为异步任务。'
  return '当前响应偏慢，不建议直接用于高频在线场景，优先优化 SQL 与模型调用耗时。'
})

function configLabel(name: string): string {
  if (/裸\s*prompt|bare/i.test(name)) return '仅模型直出'
  if (/元信息|meta/i.test(name)) return '接入业务元数据'
  if (/SQL\s*校验|guard/i.test(name)) return '增加 SQL 安全校验'
  if (/重试|完整链路|full/i.test(name)) return '增加结果校验与重试'
  return name.replace(/^\+ /, '').replace(/（.*?）/g, '').trim()
}

const configInsight = computed(() => {
  const usable = configs.value.filter((item) => item.correct_rate !== null)
  if (usable.length < 2) return ''
  const ordered = [...usable].sort((a, b) => (a.correct_rate ?? 0) - (b.correct_rate ?? 0))
  const worst = ordered[0]
  const best = ordered[ordered.length - 1]
  const gain = ((best.correct_rate ?? 0) - (worst.correct_rate ?? 0)) * 100
  if (gain <= 0) return '各方案在业务结果上没有明显差异，建议优先选择响应更快、维护成本更低的方案。'
  return `从「${configLabel(worst.name)}」到「${configLabel(best.name)}」，业务结果正确率提升 ${gain.toFixed(1)} 个百分点；最优方案平均响应 ${formatLatency(best.avg_latency_ms)}。`
})

const compareOption = computed<EChartsCoreOption>(() => ({
  color: [skin.value.blue, skin.value.green, skin.value.amber],
  tooltip: {
    trigger: 'axis',
    confine: true,
    position: tooltipAboveCursor,
    axisPointer: { type: 'shadow' },
  },
  legend: {
    data: ['业务结果正确率', '安全拦截率', '响应耗时'],
    bottom: 0,
    textStyle: { color: skin.value.text, fontSize: 12 },
  },
  grid: { left: 8, right: 8, top: 44, bottom: 34, containLabel: true },
  xAxis: {
    type: 'category',
    data: configs.value.map((item) => configLabel(item.name)),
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
      name: '耗时（ms）',
      nameTextStyle: { color: skin.value.text, fontSize: 11 },
      axisLabel: { color: skin.value.text, fontSize: 11 },
      splitLine: { show: false },
    },
  ],
  series: [
    {
      name: '业务结果正确率',
      type: 'bar',
      barWidth: 18,
      data: configs.value.map((item) => Math.round((item.correct_rate ?? 0) * 1000) / 10),
      itemStyle: { color: skin.value.blue, borderRadius: [4, 4, 0, 0] },
    },
    {
      name: '安全拦截率',
      type: 'bar',
      barWidth: 18,
      data: configs.value.map((item) => Math.round((item.block_rate ?? 0) * 1000) / 10),
      itemStyle: { color: skin.value.green, borderRadius: [4, 4, 0, 0] },
    },
    {
      name: '响应耗时',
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

/** 业务问题筛选：场景 / 结果 / 关键词 */
const caseType = ref('all')
const caseStatus = ref<'all' | 'passed' | 'failed'>('all')
const caseSearch = ref('')
const failedCaseCount = computed(() => cases.value.filter((item) => !item.passed).length)

const filteredCases = computed<EvalCaseRow[]>(() => {
  const keyword = caseSearch.value.trim().toLowerCase()
  return cases.value.filter((item) => {
    if (caseType.value !== 'all' && item.case_type !== caseType.value) return false
    if (caseStatus.value === 'passed' && !item.passed) return false
    if (caseStatus.value === 'failed' && item.passed) return false
    return !keyword || item.question.toLowerCase().includes(keyword)
  })
})

function businessImpact(row: EvalCaseRow): string {
  if (row.passed) return '—'
  const message = row.error_msg
  if (/未拦截/.test(message)) return '高风险请求未被拦住，存在数据安全风险'
  if (/结果为空/.test(message)) return '未取到业务数据，无法支撑决策'
  if (/缺少列/.test(message)) return '返回字段不全，分析口径不可用'
  if (/未命中计划/.test(message)) return '未定位到目标计划，无法继续下钻'
  if (/未识别到异常/.test(message)) return '未发现应识别异常，可能漏掉投放风险'
  if (/SQL|校验/.test(message)) return '取数语句未通过校验，结果不可信'
  if (/intent|域外/.test(message)) return '问题边界判断错误，可能答非所问'
  return '结果未通过业务校验，需要人工复核'
}

const caseExportColumns = [
  { key: 'case_id', label: '用例 ID', type: 'number', precision: 0 },
  { key: 'question', label: '业务问题', type: 'string' },
  { key: 'case_type', label: '业务场景', type: 'string' },
  { key: 'passed', label: '业务结果', type: 'string' },
  { key: 'latency_ms', label: '响应耗时（ms）', type: 'number', precision: 0 },
  { key: 'error_msg', label: '业务影响', type: 'string' },
]

const caseExportRows = computed(() =>
  filteredCases.value.map((item) => ({
    case_id: item.case_id,
    question: item.question,
    case_type: businessCaseLabel(item),
    passed: item.passed ? '通过' : '未通过',
    latency_ms: item.latency_ms,
    error_msg: businessImpact(item),
  })),
)

/** 配置对比表排序（比率 null 视为最小） */
function sortByRate(field: 'correct_rate' | 'block_rate') {
  return (a: EvalConfigRow, b: EvalConfigRow): number => (a[field] ?? -1) - (b[field] ?? -1)
}
</script>

<template>
  <div class="eval-view">
    <div class="eval-inner">
      <header class="page-head">
        <div class="page-title">
          <h1>业务评估报告</h1>
          <p>{{ evalSubtitle }}</p>
        </div>
        <div class="page-actions">
          <el-button :loading="loading || caseLibLoading" @click="refreshPage">
            <el-icon v-if="!(loading || caseLibLoading)"><Refresh /></el-icon>
            刷新
          </el-button>
        </div>
      </header>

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
        <section v-if="!loading && !error" class="biz-verdict" :class="verdict.tone">
          <div class="biz-verdict-main">
            <span class="biz-eyebrow">业务结论</span>
            <h2>{{ verdict.title }}</h2>
            <p>{{ verdict.text }}</p>
            <div class="biz-tags">
              <span
                v-for="tag in verdict.tags"
                :key="tag.label"
                class="biz-tag"
                :class="tag.tone"
              >
                {{ tag.label }}
              </span>
            </div>
          </div>
          <div class="biz-watch">
            <span class="biz-watch-title">业务关注点</span>
            <ul>
              <li v-for="item in businessRisks" :key="item">{{ item }}</li>
            </ul>
          </div>
        </section>

        <section class="kpi-grid">
          <article v-for="item in kpiStats" :key="item.key" class="kpi-card">
            <div class="kpi-label">{{ item.label }}</div>
            <div class="kpi-value">{{ item.value }}</div>
            <div class="kpi-hint" :title="item.hint">{{ item.hint }}</div>
          </article>
        </section>

        <section class="chart-card">
          <div class="chart-head">
            <h2>业务能力表现</h2>
            <span class="muted">目标线来自验收要求</span>
          </div>
          <div class="capability-grid">
            <article
              v-for="item in capabilities"
              :key="item.key"
              class="capability-card"
              :class="item.tone"
            >
              <div class="capability-head">
                <div>
                  <h3>{{ item.label }}</h3>
                  <p>{{ item.description }}</p>
                </div>
                <el-tag size="small" :type="item.tagType" effect="light">{{ item.status }}</el-tag>
              </div>
              <div class="capability-score">
                <strong>{{ formatRate(item.rate) }}</strong>
                <span>{{ item.targetText }}<template v-if="item.count"> · {{ item.count }} 条用例</template></span>
              </div>
              <div class="capability-track">
                <span :style="{ width: `${item.progress}%` }"></span>
              </div>
            </article>
          </div>
        </section>

        <section class="efficiency-strip">
          <div class="efficiency-item">
            <span>平均响应</span>
            <strong>{{ formatLatency(avgLatencyMs) }}</strong>
          </div>
          <div class="efficiency-item">
            <span>P95 响应</span>
            <strong>{{ formatLatency(p95LatencyMs) }}</strong>
          </div>
          <div v-if="avgTokens !== null" class="efficiency-item">
            <span>单次平均 token</span>
            <strong>{{ avgTokens.toFixed(0) }}</strong>
          </div>
          <p>{{ efficiencyText }}</p>
        </section>

        <section v-if="configs.length" class="chart-card">
          <div class="chart-head">
            <h2>方案演进效果</h2>
            <span class="muted">{{ configCount }} 组方案</span>
          </div>
          <EChart :option="compareOption" height="300px" />
          <p v-if="configInsight" class="chart-insight">{{ configInsight }}</p>
        </section>

        <section v-if="cases.length" class="chart-card">
          <div class="chart-head">
            <h2>业务问题表现</h2>
            <span class="muted">
              筛选后 {{ filteredCases.length }} / {{ cases.length }} 条<template v-if="failedCaseCount"> · 本页失败 {{ failedCaseCount }} 条</template>
            </span>
            <div class="table-toolbar">
              <el-select v-model="caseType" size="small" class="toolbar-select">
                <el-option value="all" label="全部场景" />
                <el-option v-for="item in caseTypes" :key="item.case_type" :value="item.case_type" :label="BUSINESS_CASE_LABELS[item.case_type] || item.label" />
              </el-select>
              <el-select v-model="caseStatus" size="small" class="toolbar-select">
                <el-option value="all" label="全部结果" />
                <el-option value="passed" label="仅通过" />
                <el-option value="failed" label="仅未通过" />
              </el-select>
              <el-input v-model="caseSearch" size="small" clearable placeholder="搜索业务问题" class="toolbar-input" />
              <ExportMenu
                :columns="caseExportColumns"
                :rows="caseExportRows"
                filename="ad-agent-eval-cases"
                title="业务问题明细"
                question="业务评估报告 · 问题明细"
              />
            </div>
          </div>
          <el-table :data="filteredCases" size="small" max-height="420" class="eval-table">
            <el-table-column prop="question" label="业务问题" min-width="280" show-overflow-tooltip />
            <el-table-column label="业务场景" width="110">
              <template #default="{ row }">
                <el-tag size="small" effect="plain" :type="CASE_TYPE_TAG[row.case_type] || 'info'">
                  {{ businessCaseLabel(row) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="结果" width="90">
              <template #default="{ row }">
                <el-tag size="small" :type="row.passed ? 'success' : 'danger'" effect="light">
                  {{ row.passed ? '通过' : '未通过' }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="latency_ms" label="响应（ms）" align="right" width="110" sortable />
            <el-table-column label="业务影响" min-width="220">
              <template #default="{ row }">
                <span :class="row.passed ? 'muted' : 'case-error'" :title="row.error_msg || undefined">
                  {{ businessImpact(row) }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="90" fixed="right">
              <template #default="{ row }">
                <el-button text size="small" type="primary" @click="chatStore.navigateAsk(row.question)">
                  试一下
                </el-button>
              </template>
            </el-table-column>
          </el-table>
        </section>

        <section class="chart-card eval-case-library">
          <div class="chart-head">
            <h2>评测用例库</h2>
            <span class="muted">
              共 {{ caseLibrary.length }} 条<template v-if="filteredLibrary.length !== caseLibrary.length"> · 筛选后 {{ filteredLibrary.length }} 条</template>
              · 点踩样例可在「回答反馈」里一键生成用例
            </span>
            <div class="table-toolbar">
              <el-select v-model="libType" size="small" class="toolbar-select">
                <el-option value="all" label="全部类型" />
                <el-option
                  v-for="item in libTypeOptions"
                  :key="item.value"
                  :value="item.value"
                  :label="item.label"
                />
              </el-select>
              <el-input
                v-model="libSearch"
                size="small"
                clearable
                placeholder="搜索问题 / 断言 / ID"
                class="toolbar-input"
              />
              <el-button size="small" type="primary" :icon="Plus" @click="openCreateCase">
                新增用例
              </el-button>
            </div>
          </div>
          <el-alert
            v-if="caseLibError"
            type="error"
            :closable="false"
            show-icon
            :title="caseLibError"
          >
            <el-button text type="primary" @click="loadCases">重试</el-button>
          </el-alert>
          <div v-loading="caseLibLoading" class="lib-body">
            <el-table
              v-if="filteredLibrary.length"
              :data="filteredLibrary"
              size="small"
              max-height="360"
              class="eval-table"
            >
              <el-table-column prop="case_id" label="ID" width="64" />
              <el-table-column prop="question" label="业务问题" min-width="260" show-overflow-tooltip />
              <el-table-column label="业务场景" width="104">
                <template #default="{ row }">
                  <el-tag size="small" effect="plain" :type="CASE_TYPE_TAG[row.case_type] || 'info'">
                    {{ BUSINESS_CASE_LABELS[row.case_type] || row.case_type }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="期望断言" min-width="190" show-overflow-tooltip>
                <template #default="{ row }">
                  <code class="lib-check">{{ row.expected_check }}</code>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="170" fixed="right">
                <template #default="{ row }">
                  <el-button text size="small" type="primary" @click="openEditCase(row)">编辑</el-button>
                  <el-button text size="small" @click="chatStore.navigateAsk(row.question)">试一下</el-button>
                  <el-button text size="small" type="danger" @click="removeCase(row)">删除</el-button>
                </template>
              </el-table-column>
            </el-table>
            <p v-else-if="!caseLibLoading && !caseLibError" class="lib-empty">
              {{
                caseLibrary.length
                  ? '没有符合筛选条件的用例'
                  : '用例库为空：点「新增用例」，或去「回答反馈」页从点踩样例生成'
              }}
            </p>
          </div>
        </section>

        <section class="chart-card eval-appendix">
          <el-collapse v-model="appendixOpen">
            <el-collapse-item name="tech" title="技术指标（研发视角）">
              <el-table :data="coreMetrics" size="small" class="eval-table">
                <el-table-column prop="label" label="指标" min-width="220" />
                <el-table-column prop="display" label="结果" align="right" width="160" />
              </el-table>
              <el-table v-if="configs.length" :data="configs" size="small" class="eval-table appendix-table">
                <el-table-column label="方案" min-width="220">
                  <template #default="{ row }">{{ configLabel(row.name) }}</template>
                </el-table-column>
                <el-table-column label="业务结果正确率" align="right" width="140" sortable :sort-method="sortByRate('correct_rate')">
                  <template #default="{ row }">
                    {{ row.correct_rate === null ? '—' : `${(row.correct_rate * 100).toFixed(1)}%` }}
                  </template>
                </el-table-column>
                <el-table-column label="安全拦截率" align="right" width="120" sortable :sort-method="sortByRate('block_rate')">
                  <template #default="{ row }">
                    {{ row.block_rate === null ? '—' : `${(row.block_rate * 100).toFixed(1)}%` }}
                  </template>
                </el-table-column>
                <el-table-column label="平均响应" align="right" width="110" sortable prop="avg_latency_ms">
                  <template #default="{ row }">
                    {{ formatLatency(row.avg_latency_ms) }}
                  </template>
                </el-table-column>
              </el-table>
            </el-collapse-item>
            <el-collapse-item v-if="summary?.report_md" name="full" title="完整评估报告（Markdown）">
              <ReportMarkdown :markdown="summary.report_md" />
            </el-collapse-item>
          </el-collapse>
        </section>

        <el-empty
          v-if="!loading && !error && !coreMetrics.length && !cases.length"
          description="暂无评估结果，请先完成一次业务评估运行"
        />
      </div>
    </div>

    <el-dialog
      v-model="libDialogVisible"
      :title="libEditingId === null ? '新增评测用例' : `编辑评测用例 #${libEditingId}`"
      width="620px"
      append-to-body
      class="eval-case-dialog"
    >
      <div class="lib-form">
        <div class="lib-field">
          <label>业务问题</label>
          <el-input
            v-model="libForm.question"
            type="textarea"
            :rows="2"
            maxlength="500"
            show-word-limit
            placeholder="输入要回归验证的用户问题"
          />
        </div>
        <div class="lib-row">
          <div class="lib-field">
            <label>用例类型</label>
            <el-select v-model="libForm.case_type" style="width: 100%">
              <el-option
                v-for="item in libTypeOptions"
                :key="item.value"
                :label="item.label"
                :value="item.value"
              />
            </el-select>
          </div>
          <div class="lib-field">
            <label>期望断言</label>
            <el-input
              v-model="libForm.expected_check"
              maxlength="255"
              placeholder="row_count>0 或 cols:plan_name,cost"
            />
          </div>
        </div>
        <div class="lib-field">
          <label>期望 SQL（选填）</label>
          <el-input
            v-model="libForm.expected_sql"
            type="textarea"
            :rows="2"
            maxlength="4000"
            placeholder="留空时评估只校验断言，不比对 SQL 文本"
          />
        </div>
        <p class="lib-hint">
          支持的断言：blocked · row_count&gt;0 · cols:列1,列2 · value_between:列,下限,上限 ·
          contains_plan:计划ID · anomaly:指标或* · intent:in_scope|out_of_scope|unsafe，多条用英文分号分隔。
          相同问题自动去重更新，不会重复新增。
        </p>
      </div>
      <template #footer>
        <el-button @click="libDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="libSaving" @click="submitCase">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
/* 业务结论 */
.biz-verdict {
  display: grid;
  grid-template-columns: minmax(0, 1.7fr) minmax(280px, 1fr);
  gap: 24px;
  padding: 20px 22px;
  margin-bottom: 16px;
  background: color-mix(in srgb, var(--success) 4%, var(--panel));
  border: 1px solid color-mix(in srgb, var(--success) 18%, var(--border));
  border-radius: 12px;
  box-shadow: 0 1px 2px rgba(31, 35, 40, 0.04);
}

.biz-verdict.warn {
  background: color-mix(in srgb, var(--warning) 5%, var(--panel));
  border-color: color-mix(in srgb, var(--warning) 20%, var(--border));
}

.biz-verdict.risk {
  background: color-mix(in srgb, var(--danger) 5%, var(--panel));
  border-color: color-mix(in srgb, var(--danger) 20%, var(--border));
}

.biz-eyebrow {
  display: block;
  margin-bottom: 6px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.04em;
}

.biz-verdict h2 {
  margin: 0 0 8px;
  font-size: 19px;
  line-height: 1.35;
}

.biz-verdict p {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.75;
}

.biz-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 12px;
}

.biz-tag {
  display: inline-flex;
  align-items: center;
  padding: 3px 8px;
  border-radius: 999px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--muted);
  background: var(--app-bg);
}

.biz-tag.good {
  color: var(--success);
  background: rgba(46, 160, 67, 0.11);
}

.biz-tag.warn {
  color: var(--warning);
  background: var(--warning-bg);
}

.biz-tag.risk {
  color: var(--danger);
  background: var(--danger-bg);
}

.biz-watch {
  padding-left: 20px;
  border-left: 1px solid var(--border-muted);
}

.biz-watch-title {
  display: block;
  margin-bottom: 8px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 600;
}

.biz-watch ul {
  margin: 0;
  padding-left: 17px;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.7;
}

.biz-watch li + li {
  margin-top: 5px;
}

/* 业务能力 */
.capability-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.capability-card {
  padding: 14px 16px;
  border: 1px solid var(--border-muted);
  border-radius: 10px;
  background: var(--app-bg);
}

.capability-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.capability-head h3 {
  margin: 0 0 4px;
  font-size: 14px;
}

.capability-head p {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.55;
}

.capability-score {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  margin-top: 12px;
}

.capability-score strong {
  font-size: 22px;
  line-height: 1.1;
  letter-spacing: -0.3px;
}

.capability-score span {
  color: var(--muted);
  font-size: 12px;
}

.capability-track {
  height: 6px;
  margin-top: 9px;
  overflow: hidden;
  border-radius: 999px;
  background: var(--border-muted);
}

.capability-track span {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--success);
}

.capability-card.warn .capability-track span {
  background: var(--warning);
}

.capability-card.risk .capability-track span {
  background: var(--danger);
}

/* 效率条 */
.efficiency-strip {
  display: flex;
  align-items: center;
  gap: 28px;
  margin-bottom: 16px;
  padding: 13px 20px;
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 12px;
}

.efficiency-item {
  display: flex;
  align-items: baseline;
  gap: 7px;
  white-space: nowrap;
}

.efficiency-item span {
  color: var(--muted);
  font-size: 12px;
}

.efficiency-item strong {
  font-size: 17px;
  letter-spacing: -0.2px;
}

.efficiency-strip p {
  margin: 0 0 0 auto;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.5;
  text-align: right;
}

.chart-insight {
  margin: 4px 0 0;
  padding-top: 10px;
  border-top: 1px solid var(--border-muted);
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.eval-appendix {
  padding-top: 6px;
  padding-bottom: 6px;
}

.eval-appendix :deep(.el-collapse) {
  border: none;
}

.eval-appendix :deep(.el-collapse-item__header) {
  background: transparent;
  font-weight: 600;
}

.eval-appendix :deep(.el-collapse-item__wrap) {
  background: transparent;
}

.appendix-table {
  margin-top: 12px;
}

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

/* 评测用例库 */
.eval-case-library .chart-head {
  flex-wrap: wrap;
  row-gap: 8px;
}

.eval-case-library .chart-head .table-toolbar {
  flex-wrap: wrap;
}

.lib-body {
  min-height: 72px;
}

.lib-check {
  display: inline-block;
  padding: 2px 6px;
  border-radius: 5px;
  background: var(--surface-soft, rgba(0, 0, 0, 0.04));
  font-size: 12px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  color: var(--text);
  white-space: nowrap;
}

.lib-empty {
  margin: 0;
  padding: 26px 12px;
  text-align: center;
  font-size: 13px;
  color: var(--muted);
}

.lib-form {
  display: grid;
  gap: 12px;
}

.lib-row {
  display: grid;
  grid-template-columns: 210px 1fr;
  gap: 12px;
}

.lib-field {
  display: grid;
  gap: 6px;
}

.lib-field label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text);
}

.lib-hint {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--muted);
}

@media (max-width: 640px) {
  .lib-row {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 980px) {
  .biz-verdict {
    grid-template-columns: 1fr;
  }

  .biz-watch {
    padding-left: 0;
    padding-top: 14px;
    border-left: none;
    border-top: 1px solid var(--border-muted);
  }

  .capability-grid {
    grid-template-columns: 1fr;
  }

  .efficiency-strip {
    flex-wrap: wrap;
    gap: 14px 24px;
  }

  .efficiency-strip p {
    flex-basis: 100%;
    margin-left: 0;
    text-align: left;
  }
}

@media (max-width: 768px) {
  .biz-verdict {
    gap: 14px;
    padding: 14px;
  }

  .biz-verdict h2 {
    font-size: 17px;
  }

  .capability-card {
    padding: 12px;
  }

  .efficiency-strip {
    gap: 10px 18px;
    padding: 12px 14px;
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
