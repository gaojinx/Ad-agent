<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'

import { CopyDocument, Refresh, CirclePlus, Delete, Search, User } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  clearFeedbackRecords,
  deleteFeedbackRecord,
  getAnswerQuality,
  getEvalCaseSuggestion,
  getFeedbackRecords,
  getSuggestionActions,
  getTraceDetail,
  listEvalCases,
  saveEvalCaseFromFeedback,
  updateFeedbackRecord,
} from '@/api/chat'
import type { AnswerQualityReport, FeedbackRecord, TraceDetail } from '@/api/types'
import type { SuggestionActionItem } from '@/api/chat'
import { useCapsuleIndicator } from '@/composables/useCapsuleIndicator'

const RATING_FILTERS: { value: '' | 'good' | 'bad'; label: string }[] = [
  { value: '', label: '全部' },
  { value: 'good', label: '好评' },
  { value: 'bad', label: '点踩' },
]

/** 建议质量人工标注：这是「建议是否可信/可执行」的唯一真值来源 */
const QUALITY_OPTIONS = [
  { value: 'actionable', label: '可执行' },
  { value: 'vague', label: '太空泛' },
  { value: 'irrelevant', label: '不适用' },
]

const ADOPTED_OPTIONS = [
  { value: 'yes', label: '已照做' },
  { value: 'no', label: '没照做' },
]

const OUTCOME_OPTIONS = [
  { value: 'better', label: '变好' },
  { value: 'flat', label: '持平' },
  { value: 'worse', label: '变差' },
]

const PAGE_SIZE = 20

const records = ref<FeedbackRecord[]>([])
const total = ref(0)
const goodCount = ref(0)
const badCount = ref(0)
const hasMore = ref(false)
const enabled = ref(true)
const loading = ref(false)
const loadingMore = ref(false)
const filter = ref<'' | 'good' | 'bad'>('')
/** 按追踪码或问题片段检索，方便开发拿着日志里的追踪码直接定位这条反馈 */
const keyword = ref('')
const stats = ref({ advice_total: 0, actionable: 0, vague: 0, adopted: 0, better: 0, actionable_rate: null as number | null })
const savingId = ref(0)

/* ---------- 回答质量看板 ---------- */
const quality = ref<AnswerQualityReport | null>(null)
const qualityLoading = ref(false)
const qualityDays = ref(7)
const traceVisible = ref(false)
const traceLoading = ref(false)
const traceDetail = ref<TraceDetail | null>(null)
const traceLookupId = ref('')
const traceDialogTitle = computed(() =>
  traceDetail.value?.question ? `本轮耗时 · ${traceDetail.value.question.slice(0, 28)}` : '本轮回答耗时明细',
)
const visibleReasons = computed(
  () => (quality.value?.feedback.reasons ?? []).filter((item) => item.count > 0),
)
const topNodes = computed(() => (quality.value?.trace.nodes ?? []).slice(0, 8))
const maxReasonCount = computed(() =>
  Math.max(1, ...visibleReasons.value.map((item) => item.count)),
)
const maxFollowupCount = computed(() =>
  Math.max(1, ...(quality.value?.followups.top_labels ?? []).map((item) => item.count)),
)
const recentBad = computed(() => quality.value?.feedback.recent_bad ?? [])

/* ---------- 点踩反馈回流评测集 ---------- */
const CASE_TYPE_OPTIONS = [
  { value: 'normal', label: 'normal · 常规取数' },
  { value: 'anomaly', label: 'anomaly · 异常诊断' },
  { value: 'unsafe', label: 'unsafe · 危险请求（应拦截）' },
  { value: 'out_of_scope', label: 'out_of_scope · 域外问题' },
]
const evalDialogVisible = ref(false)
const evalLoading = ref(false)
const evalSaving = ref(false)
const evalSourceId = ref(0)
const evalExistingId = ref<number | null>(null)
const evalSuggestReason = ref('')
const evalForm = ref({
  question: '',
  case_type: 'normal',
  expected_check: 'row_count>0',
  expected_sql: '',
})

async function openEvalDialog(record: {
  id: number
  question: string
  reason?: string | null
}): Promise<void> {
  if (!record.question) {
    ElMessage.warning('这条反馈没有记录问题，无法生成评测用例')
    return
  }
  evalSourceId.value = record.id
  evalExistingId.value = null
  evalSuggestReason.value = ''
  evalForm.value = {
    question: record.question,
    case_type: 'normal',
    expected_check: 'row_count>0',
    expected_sql: '',
  }
  evalDialogVisible.value = true
  evalLoading.value = true
  try {
    const [suggestionResult, casesResult] = await Promise.allSettled([
      getEvalCaseSuggestion(record.question, record.reason || ''),
      listEvalCases(),
    ])
    if (suggestionResult.status === 'fulfilled') {
      const suggestion = suggestionResult.value
      evalForm.value.case_type = suggestion.case_type
      evalForm.value.expected_check = suggestion.expected_check
      evalSuggestReason.value = suggestion.reason
    } else {
      const reason = suggestionResult.reason
      evalSuggestReason.value =
        reason instanceof Error
          ? `自动建议失败（${reason.message}），已填入默认值，可手动修改`
          : '自动建议失败，已填入默认值，可手动修改'
    }
    if (casesResult.status === 'fulfilled') {
      const target = record.question.trim()
      const existing = casesResult.value.items.find((item) => item.question.trim() === target)
      evalExistingId.value = existing ? existing.case_id : null
    }
  } finally {
    evalLoading.value = false
  }
}

async function submitEvalCase(): Promise<void> {
  const question = evalForm.value.question.trim()
  const expectedCheck = evalForm.value.expected_check.trim()
  if (!question) {
    ElMessage.warning('问题不能为空')
    return
  }
  if (!expectedCheck) {
    ElMessage.warning('期望断言不能为空，例如 row_count>0')
    return
  }
  evalSaving.value = true
  try {
    const result = await saveEvalCaseFromFeedback({
      question,
      case_type: evalForm.value.case_type,
      expected_check: expectedCheck,
      expected_sql: evalForm.value.expected_sql.trim(),
    })
    ElMessage.success(
      result.created
        ? `已加入评测用例库（用例 #${result.case.case_id}）`
        : `相同问题已存在，已更新用例 #${result.case.case_id} 的断言与类型`,
    )
    evalDialogVisible.value = false
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '评测用例保存失败')
  } finally {
    evalSaving.value = false
  }
}

function pctText(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return `${Math.round(value * 1000) / 10}%`
}

function msText(value: number | null | undefined): string {
  const ms = Number(value || 0)
  if (!ms) return '—'
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)}s` : `${Math.round(ms)}ms`
}

function nodeLabel(node: string): string {
  return quality.value?.labels.nodes[node] || node
}

function shapeLabel(shape: string): string {
  return quality.value?.labels.shapes[shape] || shape || '—'
}

function statusLabel(status: string): string {
  if (status === 'success') return '成功'
  if (status === 'skipped') return '跳过/降级'
  if (status === 'failed' || status === 'error') return '失败'
  return status || '—'
}

function sourceLabel(entry: { source: string; status: string }): string {
  if (entry.source === 'cache') return '缓存命中'
  if (entry.source === 'template') return '模板兜底'
  if (entry.source === 'llm') return '模型生成'
  return entry.source || ''
}

async function loadQuality(): Promise<void> {
  qualityLoading.value = true
  try {
    quality.value = await getAnswerQuality(qualityDays.value)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '质量看板加载失败')
  } finally {
    qualityLoading.value = false
  }
}

function setQualityDays(days: number): void {
  if (qualityDays.value === days) return
  qualityDays.value = days
  nextTick(() => {
    measureQaRangeIndicator()
    pulseQaRangeIndicator()
  })
  void loadQuality()
}

function refreshAll(): void {
  void load()
  void loadQuality()
}

async function openTrace(requestId: string): Promise<void> {
  const key = (requestId || '').trim()
  if (!key) return
  traceLookupId.value = key
  traceDetail.value = null
  traceVisible.value = true
  traceLoading.value = true
  try {
    traceDetail.value = await getTraceDetail(key)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '耗时明细加载失败')
  } finally {
    traceLoading.value = false
  }
}

const actionableRateText = computed(() =>
  stats.value.actionable_rate === null ? '—' : `${Math.round(stats.value.actionable_rate * 100)}%`,
)

const emptyText = computed(() =>
  enabled.value
    ? '还没有反馈记录，回答下方的 👍 / 👎 会实时写进这里'
    : '反馈存储未启用：后端数据库不可用时不会记录反馈',
)

function formatTime(value: string): string {
  return value || '—'
}

const ROLE_LABELS: Record<string, string> = {
  super_admin: '超级管理员',
  admin: '管理员',
  user: '普通用户',
}

function roleLabel(role: string): string {
  return ROLE_LABELS[role] || ''
}

async function load(reset = true): Promise<void> {
  const flag = reset ? loading : loadingMore
  if (!reset && !hasMore.value) return
  flag.value = true
  try {
    const data = await getFeedbackRecords({
      rating: filter.value,
      q: keyword.value,
      limit: PAGE_SIZE,
      offset: reset ? 0 : records.value.length,
    })
    enabled.value = data.enabled
    total.value = data.total
    goodCount.value = data.good
    badCount.value = data.bad
    hasMore.value = data.has_more
    stats.value = {
      advice_total: data.advice_total ?? 0,
      actionable: data.actionable ?? 0,
      vague: data.vague ?? 0,
      adopted: data.adopted ?? 0,
      better: data.better ?? 0,
      actionable_rate: data.actionable_rate ?? null,
    }
    records.value = reset ? data.items : [...records.value, ...data.items]
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '反馈加载失败')
  } finally {
    flag.value = false
  }
}

/* 评价筛选切换：复用输入框回答模式的胶囊滑块样式与测量逻辑 */
const filterCapsuleEl = ref<HTMLElement | null>(null)
const {
  indicator: filterIndicator,
  pulse: filterPulse,
  measure: measureFilterIndicator,
  pulseIndicator: pulseFilterIndicator,
  observe: observeFilterCapsule,
} = useCapsuleIndicator(filterCapsuleEl, '.mode-btn.active')

const qaRangeEl = ref<HTMLElement | null>(null)
const {
  indicator: qaRangeIndicator,
  pulse: qaRangePulse,
  measure: measureQaRangeIndicator,
  pulseIndicator: pulseQaRangeIndicator,
  observe: observeQaRange,
} = useCapsuleIndicator(qaRangeEl, '.qa-range .mode-btn.active')

onMounted(() => {
  nextTick(() => {
    measureFilterIndicator()
    observeFilterCapsule()
    measureQaRangeIndicator()
    observeQaRange()
    document.fonts?.ready.then(() => {
      measureFilterIndicator()
      measureQaRangeIndicator()
    }).catch(() => {})
  })
})

function setFilter(value: '' | 'good' | 'bad'): void {
  if (filter.value === value) return
  filter.value = value
  records.value = []
  nextTick(() => {
    measureFilterIndicator()
    pulseFilterIndicator()
  })
  void load()
}

/** 追踪码检索：回车或清空时重新拉第一页 */
function searchRecords(): void {
  records.value = []
  void load()
}

async function copyTrace(requestId: string): Promise<void> {
  if (!requestId) return
  try {
    await navigator.clipboard.writeText(requestId)
    ElMessage.success(`已复制追踪码 ${requestId}`)
  } catch {
    ElMessage.error('复制失败，请手动选中复制')
  }
}

/** 删单条：同时解除它在提示词里的正例/负例作用 */
async function removeRecord(record: FeedbackRecord): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除「${record.question || '这条反馈'}」？删除后它不再参与提示词回流。`,
      '删除反馈',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await deleteFeedbackRecord(record.id)
    records.value = records.value.filter((item) => item.id !== record.id)
    total.value -= 1
    if (record.rating === 'good') goodCount.value -= 1
    else badCount.value -= 1
    ElMessage.success('已删除，不再参与回流')
    if (!records.value.length) void load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除失败')
  }
}

/** 清空点踩：一次性移除所有负例 */
async function clearBad(): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `清空 ${badCount.value} 条点踩记录？点踩理由将从负例中全部移除，不可恢复。`,
      '清空点踩记录',
      { confirmButtonText: '清空', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  try {
    const deleted = await clearFeedbackRecords('bad')
    ElMessage.success(`已清空 ${deleted} 条点踩记录`)
    records.value = []
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '清空失败')
  }
}

/** 逐条标注：建议质量 / 是否照做 / 实际效果，点同一项即取消（写空串） */
async function markRecord(
  record: FeedbackRecord,
  field: 'advice_quality' | 'adopted' | 'outcome',
  value: string,
): Promise<void> {
  if (savingId.value === record.id) return
  const next = record[field] === value ? '' : value
  savingId.value = record.id
  try {
    const data = await updateFeedbackRecord(record.id, { [field]: next })
    record[field] = next
    stats.value = {
      advice_total: data.advice_total ?? 0,
      actionable: data.actionable ?? 0,
      vague: data.vague ?? 0,
      adopted: data.adopted ?? 0,
      better: data.better ?? 0,
      actionable_rate: data.actionable_rate ?? null,
    }
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '标注失败')
  } finally {
    savingId.value = 0
  }
}

/* ---------- 建议明细（M02）：按建议维度展示采纳 / 忽略 / 跟踪与回访结果 ---------- */
const suggestionItems = ref<SuggestionActionItem[]>([])
const suggestionLoading = ref(false)
const suggestionFilter = ref<'' | 'adopted' | 'ignored' | 'tracked' | 'revisited'>('')

const SUGGESTION_STATUS_META: Record<string, { label: string; tone: 'success' | 'info' | 'warning' | 'primary' }> = {
  adopted: { label: '已采纳', tone: 'primary' },
  ignored: { label: '已忽略', tone: 'info' },
  tracked: { label: '跟踪中', tone: 'warning' },
}

const filteredSuggestions = computed(() => {
  const value = suggestionFilter.value
  const notFiltered = !value
  return suggestionItems.value.filter((item) => {
    if (notFiltered) return true
    if (value === 'revisited') return Boolean(item.revisit_done)
    return item.status === value
  })
})

async function loadSuggestions(): Promise<void> {
  suggestionLoading.value = true
  try {
    // 反馈页为管理员视图：scope=all 展示全部账号的建议采纳情况
    suggestionItems.value = await getSuggestionActions(200, 'all')
  } catch {
    suggestionItems.value = []
  } finally {
    suggestionLoading.value = false
  }
}

onMounted(() => {
  void load()
  void loadQuality()
  void loadSuggestions()
})
</script>

<template>
  <div class="settings-view">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>回答反馈</h1>
          <p>好评与点踩会作为正负例改进日报；给每条建议打标，可算出「建议可执行率」。</p>
        </div>
        <div class="page-actions">
          <el-tag size="small" effect="plain">好评 {{ goodCount }}</el-tag>
          <el-tag size="small" effect="plain" type="danger">点踩 {{ badCount }}</el-tag>
          <el-tooltip
            content="已标注建议里，被判定「可执行」的比例；这是建议质量的主要指标"
            placement="bottom"
            :enterable="false"
            :show-after="0"
            :hide-after="0"
          >
            <el-tag size="small" effect="plain" type="success">
              可执行率 {{ actionableRateText }}
            </el-tag>
          </el-tooltip>
          <el-button :loading="loading || qualityLoading" @click="refreshAll()"><el-icon><Refresh /></el-icon>刷新</el-button>
        </div>
      </header>

      <section class="settings-card qa-card">
        <div class="settings-card-head">
          <h2>回答质量看板</h2>
          <span class="muted">
            最近 {{ qualityDays }} 天 · 好评/点踩率与点踩原因来自反馈表，耗时/降级/缓存来自运行轨迹
          </span>
          <div ref="qaRangeEl" class="mode-capsule qa-range" role="tablist" aria-label="回答质量统计范围">
            <span
              class="mode-indicator"
              :class="{ ready: qaRangeIndicator.ready, moving: qaRangePulse }"
              aria-hidden="true"
              :style="{
                width: `${qaRangeIndicator.width}px`,
                height: `${qaRangeIndicator.height}px`,
                transform: `translate(${qaRangeIndicator.left}px, ${qaRangeIndicator.top}px)`,
              }"
            ></span>
            <button
              v-for="item in [7, 14, 30]"
              :key="item"
              type="button"
              role="tab"
              class="mode-btn"
              :class="{ active: qualityDays === item }"
              :aria-selected="qualityDays === item"
              @click="setQualityDays(item)"
            >
              <span class="mode-btn-label">{{ item }} 天</span>
            </button>
          </div>
        </div>

        <div v-if="quality" class="qa-body" :class="{ loading: qualityLoading }">
          <div class="qa-metrics">
            <div class="qa-metric">
              <span class="qa-metric-label">好评率</span>
              <strong class="qa-metric-value">{{ pctText(quality.feedback.good_rate) }}</strong>
              <span class="qa-metric-sub">好评 {{ quality.feedback.good }} 条</span>
            </div>
            <div class="qa-metric">
              <span class="qa-metric-label">点踩率</span>
              <strong class="qa-metric-value danger">{{ pctText(quality.feedback.bad_rate) }}</strong>
              <span class="qa-metric-sub">点踩 {{ quality.feedback.bad }} 条</span>
            </div>
            <div class="qa-metric">
              <span class="qa-metric-label">回答轮次</span>
              <strong class="qa-metric-value">{{ quality.trace.turns }}</strong>
              <span class="qa-metric-sub">平均 {{ msText(quality.trace.avg_ms) }}</span>
            </div>
            <div class="qa-metric">
              <span class="qa-metric-label">耗时 P50 / P95</span>
              <strong class="qa-metric-value">
                {{ msText(quality.trace.p50_ms) }} / {{ msText(quality.trace.p95_ms) }}
              </strong>
              <span class="qa-metric-sub">全程（取数 + 生成）</span>
            </div>
            <div class="qa-metric">
              <span class="qa-metric-label">模板降级率</span>
              <strong class="qa-metric-value" :class="{ warn: quality.trace.fallback_rate > 0.1 }">
                {{ pctText(quality.trace.fallback_rate) }}
              </strong>
              <span class="qa-metric-sub">{{ quality.trace.fallback_count }} 次非快速模式降级</span>
            </div>
            <div class="qa-metric">
              <span class="qa-metric-label">结果缓存命中率</span>
              <strong class="qa-metric-value good">{{ pctText(quality.trace.cache_hit_rate) }}</strong>
              <span class="qa-metric-sub">
                命中 {{ quality.trace.cache_hits }} 次 · 缓存 {{ quality.cache.entries }}/{{ quality.cache.max }}
              </span>
            </div>
            <div class="qa-metric">
              <span class="qa-metric-label">SQL 重试率</span>
              <strong class="qa-metric-value" :class="{ warn: quality.trace.retry_rate > 0.15 }">
                {{ pctText(quality.trace.retry_rate) }}
              </strong>
              <span class="qa-metric-sub">{{ quality.trace.retry_count }} 轮发生重试</span>
            </div>
            <div class="qa-metric">
              <span class="qa-metric-label">快速模式直答</span>
              <strong class="qa-metric-value">{{ quality.trace.eval_fast_count }}</strong>
              <span class="qa-metric-sub">跳过模型日报的评估轮次</span>
            </div>
            <div class="qa-metric">
              <span class="qa-metric-label">视觉重识别</span>
              <strong class="qa-metric-value">{{ quality.trace.vision_recheck?.count ?? 0 }} 次</strong>
              <span class="qa-metric-sub">
                失败率 {{ pctText(quality.trace.vision_recheck?.failure_rate ?? 0) }} ·
                {{ msText(quality.trace.vision_recheck?.avg_ms ?? 0) }} ·
                {{ Math.round(quality.trace.vision_recheck?.avg_tokens ?? 0) }} tokens
              </span>
            </div>
          </div>

          <div class="qa-panels">
            <div class="qa-panel">
              <div class="qa-panel-title">
                <span>点踩原因分布</span>
                <span class="qa-panel-hint">按原因关键词自动归类</span>
              </div>
              <div v-if="visibleReasons.length" class="qa-reasons">
                <div v-for="item in visibleReasons" :key="item.key" class="qa-reason-row">
                  <span class="qa-reason-label">{{ item.label }}</span>
                  <div class="qa-reason-bar">
                    <i :style="{ width: `${Math.max(4, (item.count / maxReasonCount) * 100)}%` }" />
                  </div>
                  <span class="qa-reason-count">{{ item.count }}</span>
                </div>
              </div>
              <p v-else class="qa-empty">最近 {{ qualityDays }} 天还没有点踩记录</p>
            </div>

            <div class="qa-panel">
              <div class="qa-panel-title">
                <span>节点平均耗时 Top {{ topNodes.length || 6 }}</span>
                <span class="qa-panel-hint">定位慢在取数还是生成</span>
              </div>
              <div v-if="topNodes.length" class="qa-nodes">
                <div v-for="node in topNodes" :key="node.node" class="qa-node-row">
                  <span class="qa-node-name">{{ nodeLabel(node.node) }}</span>
                  <span class="qa-node-avg">{{ msText(node.avg_ms) }}</span>
                  <span class="qa-node-p95">P95 {{ msText(node.p95_ms) }}</span>
                </div>
              </div>
              <p v-else class="qa-empty">还没有轨迹日志，提几个问题后再回来看</p>
            </div>

            <div class="qa-panel qa-followups">
              <div class="qa-panel-title">
                <span>追问推荐点击</span>
                <span class="qa-panel-hint">点击率越高的追问标签会优先排到前面</span>
              </div>
              <div class="qa-followup-summary">
                <strong>{{ quality.followups.clicks }}</strong>
                <span>次点击</span>
                <span v-if="quality.followups.per_turn_rate !== null && quality.followups.per_turn_rate !== undefined" class="qa-followup-rate">
                  每轮回答平均 {{ Number(quality.followups.per_turn_rate).toFixed(2) }} 次
                </span>
              </div>
              <div v-if="quality.followups.top_labels.length" class="qa-reasons">
                <div v-for="item in quality.followups.top_labels" :key="item.label" class="qa-reason-row">
                  <span class="qa-reason-label">{{ item.label || '未命名' }}</span>
                  <div class="qa-reason-bar">
                    <i :style="{ width: `${Math.max(4, (item.count / maxFollowupCount) * 100)}%` }" />
                  </div>
                  <span class="qa-reason-count">{{ item.count }}</span>
                </div>
                <ul v-if="quality.followups.top_questions.length" class="qa-followup-questions">
                  <li v-for="item in quality.followups.top_questions.slice(0, 3)" :key="item.question">
                    <span>{{ item.question }}</span>
                    <em>{{ item.count }} 次</em>
                  </li>
                </ul>
              </div>
              <p v-else class="qa-empty">还没有追问点击，用户点回答下方的推荐追问后会统计到这里</p>
            </div>

            <div v-if="recentBad.length" class="qa-panel qa-recent-bad">
              <div class="qa-panel-title">
                <span>最近点踩样例</span>
                <span class="qa-panel-hint">可直接把有问题的回答沉淀为评测用例</span>
              </div>
              <div class="qa-bad-list">
                <div v-for="item in recentBad" :key="item.id" class="qa-bad-item">
                  <div class="qa-bad-main">
                    <p class="qa-bad-question" :title="item.question">
                      {{ item.question || '（未记录问题）' }}
                    </p>
                    <div class="qa-bad-meta">
                      <span class="qa-bad-reason">
                        {{ item.reason_label }}<template v-if="item.reason"> · {{ item.reason }}</template>
                      </span>
                      <span class="qa-bad-owner">
                        {{ item.owner_name || '未记录用户' }} · {{ item.created_at }}
                      </span>
                    </div>
                  </div>
                  <div class="qa-bad-actions">
                    <el-button
                      v-if="item.question"
                      size="small"
                      text
                      type="primary"
                      @click="openEvalDialog(item)"
                    >
                      生成评测用例
                    </el-button>
                    <el-button
                      v-if="item.request_id"
                      size="small"
                      text
                      @click="openTrace(item.request_id)"
                    >
                      查看耗时
                    </el-button>
                  </div>
                </div>
              </div>
            </div>
          </div>
          <p class="qa-foot">统计时间 {{ quality.generated_at }} · 数据来自反馈记录与 logs/trace 运行轨迹</p>
        </div>
        <div v-else class="qa-loading">{{ qualityLoading ? '正在汇总质量数据…' : '暂无质量数据' }}</div>
      </section>

      <section class="settings-card">
        <div class="settings-card-head">
          <h2>反馈记录</h2>
          <span class="muted">共 {{ total }} 条 · 好评取 3 条为正例、点踩取 5 条为负例</span>
          <el-button
            class="head-action"
            type="danger"
            text
            size="small"
            :disabled="badCount === 0"
            @click="clearBad"
          >
            清空点踩{{ badCount ? `（${badCount}）` : '' }}
          </el-button>
        </div>

        <div class="fb-toolbar">
          <div ref="filterCapsuleEl" class="mode-capsule" role="tablist" aria-label="按评价筛选反馈">
            <span
              class="mode-indicator"
              :class="{ ready: filterIndicator.ready, moving: filterPulse }"
              aria-hidden="true"
              :style="{
                width: `${filterIndicator.width}px`,
                height: `${filterIndicator.height}px`,
                transform: `translate(${filterIndicator.left}px, ${filterIndicator.top}px)`,
              }"
            ></span>
            <button
              v-for="item in RATING_FILTERS"
              :key="item.value || 'all'"
              class="mode-btn"
              :class="{ active: filter === item.value }"
              role="tab"
              :aria-selected="filter === item.value"
              type="button"
              @click="setFilter(item.value)"
            >
              <span class="mode-btn-label">{{ item.label }}</span>
            </button>
          </div>
          <el-input
            v-model="keyword"
            class="fb-search"
            size="default"
            clearable
            placeholder="粘贴追踪码或输入问题片段"
            @keyup.enter="searchRecords"
            @clear="searchRecords"
          >
            <template #prefix><el-icon><Search /></el-icon></template>
          </el-input>
          <span class="fb-toolbar-hint">按时间倒序 · 共 {{ records.length }} 条</span>
        </div>

        <div v-if="records.length" class="fb-list">
          <article v-for="record in records" :key="record.id" class="fb-item">
            <div class="fb-item-head">
              <span class="fb-badge" :class="record.rating === 'good' ? 'good' : 'bad'">
                {{ record.rating === 'good' ? '好评' : '点踩' }}
              </span>
              <span class="fb-question">{{ record.question || '（未记录问题）' }}</span>
              <span
                class="fb-owner"
                :class="{ empty: !record.owner_name }"
                :title="record.owner_id ? `账号 ID：${record.owner_id}` : '这条反馈未关联账号'"
              >
                <el-icon :size="12"><User /></el-icon>
                {{ record.owner_name || '未记录用户' }}
                <template v-if="roleLabel(record.owner_role)">
                  · {{ roleLabel(record.owner_role) }}
                </template>
              </span>
              <span class="fb-time">{{ formatTime(record.created_at) }}</span>
              <el-button
                class="fb-del"
                text
                circle
                size="small"
                :icon="Delete"
                aria-label="删除这条反馈"
                @click="removeRecord(record)"
              />
            </div>

            <ul v-if="record.suggestions.length" class="fb-suggestions">
              <li v-for="(item, index) in record.suggestions" :key="index">{{ item }}</li>
            </ul>
            <p v-else-if="record.answer" class="fb-answer">{{ record.answer }}</p>

            <p v-if="record.reason" class="fb-reason">
              <span class="fb-reason-label">点踩理由</span>{{ record.reason }}
            </p>

            <div class="fb-marks">
              <div class="fb-mark">
                <span class="fb-mark-label">建议</span>
                <button
                  v-for="item in QUALITY_OPTIONS"
                  :key="item.value"
                  type="button"
                  class="fb-chip"
                  :class="[{ active: record.advice_quality === item.value }, item.value]"
                  @click="markRecord(record, 'advice_quality', item.value)"
                >
                  {{ item.label }}
                </button>
              </div>
              <div class="fb-mark">
                <span class="fb-mark-label">照做</span>
                <button
                  v-for="item in ADOPTED_OPTIONS"
                  :key="item.value"
                  type="button"
                  class="fb-chip"
                  :class="{ active: record.adopted === item.value }"
                  @click="markRecord(record, 'adopted', item.value)"
                >
                  {{ item.label }}
                </button>
              </div>
              <div v-if="record.adopted === 'yes'" class="fb-mark">
                <span class="fb-mark-label">效果</span>
                <button
                  v-for="item in OUTCOME_OPTIONS"
                  :key="item.value"
                  type="button"
                  class="fb-chip"
                  :class="[{ active: record.outcome === item.value }, item.value]"
                  @click="markRecord(record, 'outcome', item.value)"
                >
                  {{ item.label }}
                </button>
              </div>
            </div>

            <div class="fb-trace" :class="{ empty: !record.request_id }">
              <span class="fb-trace-label">追踪码</span>
              <template v-if="record.request_id">
                <code
                  class="fb-trace-code"
                  title="点击复制，可直接拿去日志里检索"
                  @click="copyTrace(record.request_id)"
                >
                  {{ record.request_id }}
                </code>
                <el-button
                  class="fb-trace-copy"
                  text
                  size="small"
                  @click="openTrace(record.request_id)"
                >
                  查看耗时
                </el-button>
                <el-button
                  class="fb-trace-copy"
                  text
                  size="small"
                  :icon="CopyDocument"
                  @click="copyTrace(record.request_id)"
                >
                  复制
                </el-button>
              </template>
              <span v-else class="fb-trace-none">这条反馈提交时没有带上追踪码</span>
              <el-button
                v-if="record.question"
                class="fb-eval-btn"
                text
                size="small"
                type="primary"
                @click="openEvalDialog(record)"
              >
                生成评测用例
              </el-button>
              <span v-if="!record.suggestions.length" class="fb-meta-warn">
                未抽取到建议，本条不参与回流
              </span>
            </div>
          </article>
        </div>

        <div v-else class="fb-empty">
          <el-icon :size="18"><CirclePlus /></el-icon>
          <span>{{ emptyText }}</span>
          <el-button v-if="!enabled" size="small" text @click="load()">重试</el-button>
        </div>

        <div v-if="hasMore" class="fb-more">
          <el-button :loading="loadingMore" @click="load(false)">加载更多</el-button>
        </div>
      </section>

      <!-- 建议明细（M02）：每条建议独立的采纳 / 忽略 / 跟踪与回访结果，不再按整条回答覆盖 -->
      <section class="settings-card">
        <div class="settings-card-head">
          <h2>建议明细</h2>
          <span class="muted">
            回答卡片与看板预算建议的采纳 / 忽略 / 跟踪动作 · 共 {{ suggestionItems.length }} 条
          </span>
          <el-button class="head-action" text size="small" :icon="Refresh" @click="loadSuggestions">
            刷新
          </el-button>
        </div>

        <div class="fb-toolbar">
          <el-radio-group v-model="suggestionFilter" size="small">
            <el-radio-button value="">全部</el-radio-button>
            <el-radio-button value="adopted">已采纳</el-radio-button>
            <el-radio-button value="tracked">跟踪中</el-radio-button>
            <el-radio-button value="revisited">已回访</el-radio-button>
            <el-radio-button value="ignored">已忽略</el-radio-button>
          </el-radio-group>
        </div>

        <div v-if="suggestionLoading && !suggestionItems.length" class="fb-empty">
          <span>正在加载建议明细…</span>
        </div>
        <div v-else-if="!filteredSuggestions.length" class="fb-empty">
          <el-icon :size="18"><CirclePlus /></el-icon>
          <span>还没有建议动作。回答卡片的建议标签旁点「采纳 / 3天 / 7天 / 忽略」会记录到这里。</span>
        </div>
        <div v-else class="sg-list">
          <article v-for="item in filteredSuggestions" :key="item.suggestion_id" class="sg-item">
            <div class="sg-item-head">
              <el-tag
                size="small"
                :type="(SUGGESTION_STATUS_META[item.status]?.tone ?? 'info') as never"
                effect="plain"
              >
                {{ SUGGESTION_STATUS_META[item.status]?.label ?? item.status }}
              </el-tag>
              <span v-if="item.revisit_days" class="sg-revisit-badge">回访 {{ item.revisit_days }} 天</span>
              <span class="sg-label">{{ item.label || '（无标签）' }}</span>
              <span class="sg-origin muted">{{ item.origin === 'dashboard' ? '看板' : '回答' }}</span>
              <span class="fb-owner">
                <el-icon :size="12"><User /></el-icon>
                {{ item.adopter || item.owner_id || '未记录' }}
              </span>
              <span class="fb-time">{{ formatTime(item.adopted_at || '') || '—' }}</span>
            </div>
            <p class="sg-text">{{ item.suggestion_text || item.question }}</p>
            <div class="sg-meta">
              <span v-if="item.target_object">目标「{{ item.target_object }}」</span>
              <span v-if="item.metric">验证指标 {{ item.metric.toUpperCase() }}</span>
              <span v-if="item.metric_before">基线 {{ item.metric_before }}</span>
              <span v-if="item.date_start || item.date_end">
                窗口 {{ item.date_start || '—' }} ~ {{ item.date_end || '—' }}
              </span>
            </div>
            <div v-if="item.revisit_summary" class="sg-revisit" :class="{ ok: item.revisit_done }">
              <span class="sg-revisit-tag">回访结果</span>
              <span>{{ item.revisit_summary }}</span>
            </div>
            <p v-else-if="item.revisit_days && !item.revisit_done" class="sg-revisit muted">
              到期 {{ item.revisit_at || '待定' }} 自动按「{{ item.target_object || '未指定目标' }}」重算指标并回填
            </p>
          </article>
        </div>
      </section>
    </div>

    <el-dialog
      v-model="traceVisible"
      :title="traceDetail?.found ? traceDialogTitle : '本轮回答耗时明细'"
      width="660px"
      append-to-body
      class="trace-detail-dialog"
    >
      <div v-if="traceLoading" class="trace-loading">正在查询运行轨迹…</div>
      <template v-else-if="traceDetail?.found">
        <div class="trace-summary">
          <span class="trace-chip">追踪码 {{ traceDetail.request_id }}</span>
          <span class="trace-chip">总耗时 {{ msText(traceDetail.latency_ms) }}</span>
          <span class="trace-chip">形态 {{ shapeLabel(traceDetail.answer_shape || '') }}</span>
          <span class="trace-chip">返回 {{ traceDetail.row_count }} 行</span>
          <span v-if="traceDetail.retry_count" class="trace-chip warn">重试 {{ traceDetail.retry_count }} 次</span>
          <span v-if="traceDetail.fallback" class="trace-chip warn">模板降级</span>
          <span v-if="traceDetail.cache_hit" class="trace-chip good">缓存命中</span>
          <span v-if="traceDetail.usage?.total_tokens" class="trace-chip">
            Token {{ traceDetail.usage.total_tokens }}
          </span>
        </div>
        <p v-if="traceDetail.question" class="trace-question">{{ traceDetail.question }}</p>
        <div v-if="traceDetail.slow_hint" class="trace-slow-hint">
          <strong>慢点提示</strong>
          <p>{{ traceDetail.slow_hint }}</p>
        </div>
        <div class="trace-steps">
          <div v-for="(entry, index) in traceDetail.trace" :key="index" class="trace-step">
            <span class="trace-step-index">{{ index + 1 }}</span>
            <div class="trace-step-main">
              <div class="trace-step-head">
                <strong>{{ nodeLabel(entry.node) }}</strong>
                <span class="trace-step-status" :class="entry.status">{{ statusLabel(entry.status) }}</span>
                <span v-if="sourceLabel(entry)" class="trace-step-source">{{ sourceLabel(entry) }}</span>
                <span class="trace-step-ms">{{ msText(entry.elapsed_ms) }}</span>
              </div>
              <p v-if="entry.note || entry.summary" class="trace-step-note">
                {{ entry.note || entry.summary }}
              </p>
            </div>
          </div>
        </div>
      </template>
      <div v-else class="trace-loading">
        最近 3 天轨迹日志中没找到追踪码 {{ traceLookupId }}（可能日志已轮转，或由其他实例处理）。
      </div>
    </el-dialog>

    <el-dialog
      v-model="evalDialogVisible"
      title="生成评测用例"
      width="620px"
      append-to-body
      class="eval-case-dialog"
    >
      <div v-loading="evalLoading" class="eval-form">
        <p class="eval-source">
          来源：反馈 #{{ evalSourceId }}（保存后只在下次评估运行时生效，不影响当前对话）
        </p>
        <p v-if="evalExistingId" class="eval-existing">
          该问题已在评测用例库（#{{ evalExistingId }}），保存会更新原用例的断言与类型，不会重复新增。
        </p>
        <div class="eval-field">
          <label>问题</label>
          <el-input
            v-model="evalForm.question"
            type="textarea"
            :rows="2"
            maxlength="500"
            show-word-limit
            placeholder="要回归验证的用户问题"
          />
        </div>
        <div class="eval-row">
          <div class="eval-field">
            <label>用例类型</label>
            <el-select v-model="evalForm.case_type" style="width: 100%">
              <el-option
                v-for="item in CASE_TYPE_OPTIONS"
                :key="item.value"
                :label="item.label"
                :value="item.value"
              />
            </el-select>
          </div>
          <div class="eval-field">
            <label>期望断言</label>
            <el-input
              v-model="evalForm.expected_check"
              maxlength="255"
              placeholder="row_count>0 或 cols:plan_name,cost"
            />
          </div>
        </div>
        <p v-if="evalSuggestReason" class="eval-hint">
          {{ evalSuggestReason }}
        </p>
        <div class="eval-field">
          <label>期望 SQL（选填）</label>
          <el-input
            v-model="evalForm.expected_sql"
            type="textarea"
            :rows="2"
            maxlength="4000"
            placeholder="留空时评估只校验断言，不比对 SQL 文本"
          />
        </div>
        <p class="eval-hint">
          支持的断言：blocked · row_count&gt;0 · cols:列1,列2 · value_between:列,下限,上限 ·
          contains_plan:计划ID · anomaly:指标或* · intent:in_scope|out_of_scope|unsafe，多条用英文分号分隔。
          相同问题会自动更新已有用例，不重复新增。
        </p>
      </div>
      <template #footer>
        <el-button @click="evalDialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="evalSaving" :disabled="evalLoading" @click="submitEvalCase">
          保存到评测集
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.settings-card-head {
  align-items: center;
}

.settings-card-head .muted {
  flex: 1;
  min-width: 0;
}

.fb-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 16px;
}

.fb-toolbar-hint {
  font-size: 12px;
  color: var(--muted);
}

.fb-search {
  width: 260px;
}

.sg-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.sg-item {
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--panel);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.sg-item-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12.5px;
}

.sg-label {
  font-weight: 600;
}

.sg-text {
  margin: 0;
  color: var(--text);
  font-size: 12.5px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.sg-meta {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  color: var(--muted);
  font-size: 12px;
}

.sg-revisit {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 6px 10px;
  border-radius: 8px;
  background: color-mix(in srgb, var(--brand, #409eff) 6%, transparent);
  font-size: 12.5px;
}

.sg-revisit.ok {
  background: color-mix(in srgb, var(--success, #1a7f37) 8%, transparent);
}

.sg-revisit-tag {
  flex: none;
  font-weight: 600;
  color: var(--brand);
}

.sg-revisit.ok .sg-revisit-tag {
  color: var(--success, #1a7f37);
}

.sg-revisit-badge {
  padding: 1px 8px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--warning, #bf8700) 40%, transparent);
  color: var(--warning, #bf8700);
  font-size: 11px;
}

.fb-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.fb-item {
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--panel);
  transition:
    border-color 0.18s ease,
    box-shadow 0.35s ease,
    transform 0.35s cubic-bezier(0.34, 1.56, 0.64, 1);
}

.fb-item:hover {
  transform: translateY(-2px);
  box-shadow: 0 10px 24px rgba(31, 35, 40, 0.1);
}

.fb-item-head {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.fb-badge {
  flex: none;
  margin-top: 1px;
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 11px;
  line-height: 18px;
}

.fb-badge.good {
  color: #1a7f37;
  background: rgba(26, 127, 55, 0.1);
}

.fb-badge.bad {
  color: #cf222e;
  background: rgba(207, 34, 46, 0.1);
}

.fb-question {
  flex: 1;
  min-width: 0;
  font-size: 13.5px;
  font-weight: 550;
  line-height: 1.5;
  word-break: break-word;
}

.fb-owner {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-top: 1px;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 11px;
  line-height: 18px;
  color: var(--text-secondary, #57606a);
  background: var(--surface-2, rgba(127, 127, 127, 0.08));
  white-space: nowrap;
}

.fb-owner.empty {
  color: var(--muted);
  opacity: 0.75;
}

.fb-time {
  flex: none;
  margin-top: 1px;
  font-size: 12px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

/* 删除按钮默认淡出，hover 才明显，避免每条记录都抢视线 */
.fb-del {
  flex: none;
  margin: -4px -6px 0 0;
  opacity: 0.35;
  transition: opacity 0.18s ease, color 0.18s ease;
}

.fb-item:hover .fb-del,
.fb-del:focus-visible {
  opacity: 1;
}

.fb-del:hover {
  color: #cf222e;
}

.fb-suggestions {
  margin: 8px 0 0;
  padding-left: 16px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
  line-height: 1.55;
  color: var(--text);
}

.fb-suggestions li::marker {
  color: var(--muted);
}

.fb-answer {
  display: -webkit-box;
  margin: 8px 0 0;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--muted);
  word-break: break-word;
}

.fb-reason {
  margin: 8px 0 0;
  padding: 7px 10px;
  border-radius: 8px;
  background: color-mix(in srgb, var(--muted) 9%, transparent);
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--text);
  word-break: break-word;
}

.fb-reason-label {
  margin-right: 8px;
  color: var(--muted);
}

/* 标注区：三组轻量胶囊，点即生效，点同一项取消 */
.fb-marks {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 14px;
  margin-top: 10px;
}

.fb-mark {
  display: flex;
  align-items: center;
  gap: 4px;
}

.fb-mark-label {
  font-size: 11.5px;
  color: var(--muted);
}

.fb-chip {
  padding: 2px 9px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: transparent;
  font-size: 11.5px;
  line-height: 18px;
  color: var(--muted);
  cursor: pointer;
  transition: color 0.16s ease, border-color 0.16s ease, background 0.16s ease;
}

.fb-chip:hover {
  color: var(--text);
  border-color: color-mix(in srgb, var(--text) 30%, transparent);
}

.fb-chip.active {
  color: var(--text);
  border-color: color-mix(in srgb, var(--text) 45%, transparent);
  background: color-mix(in srgb, var(--muted) 12%, transparent);
}

.fb-chip.active.actionable,
.fb-chip.active.better {
  color: #1a7f37;
  border-color: rgba(26, 127, 55, 0.45);
  background: rgba(26, 127, 55, 0.1);
}

.fb-chip.active.vague,
.fb-chip.active.flat {
  color: #9a6700;
  border-color: rgba(154, 103, 0, 0.4);
  background: rgba(154, 103, 0, 0.1);
}

.fb-chip.active.irrelevant,
.fb-chip.active.worse {
  color: #cf222e;
  border-color: rgba(207, 34, 46, 0.4);
  background: rgba(207, 34, 46, 0.09);
}

/* 追踪码：开发排查用，给足可读性和一键复制，不淹没在灰字里 */
.fb-trace {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
  padding-top: 9px;
  border-top: 1px dashed var(--border);
}

.fb-trace-label {
  flex: none;
  font-size: 11.5px;
  color: var(--muted);
}

.fb-trace-code {
  padding: 2px 8px;
  border-radius: 6px;
  background: color-mix(in srgb, var(--muted) 10%, transparent);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  letter-spacing: 0.2px;
  color: var(--text);
  cursor: copy;
  user-select: all;
}

.fb-trace-code:hover {
  background: color-mix(in srgb, var(--muted) 18%, transparent);
}

.fb-trace-copy {
  margin-left: -4px;
}

.fb-trace-none {
  font-size: 11.5px;
  color: var(--muted);
}

.fb-meta-warn {
  color: #9a6700;
}

.fb-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 34px 0;
  font-size: 13px;
  color: var(--muted);
}

.fb-more {
  display: flex;
  justify-content: center;
  margin-top: 16px;
}

@media (max-width: 768px) {
  .settings-card-head {
    align-items: center;
  }

  .settings-card-head h2 {
    flex: none;
    white-space: nowrap;
  }

  .settings-card-head .muted {
    order: 3;
    flex: 1 1 100%;
    line-height: 1.55;
  }

  .settings-card-head .head-action {
    flex: none;
    margin-left: auto;
  }

  .fb-toolbar {
    flex-wrap: wrap;
    gap: 8px;
  }

  .fb-search {
    width: 100%;
    flex: 1 1 100%;
  }

  .fb-toolbar-hint {
    margin-left: auto;
  }

  .fb-item {
    padding: 12px;
  }

  .fb-item-head {
    flex-wrap: wrap;
    gap: 6px;
  }

  .fb-question {
    flex: 1 1 calc(100% - 60px);
  }

  .fb-time {
    order: 4;
    flex: 1 1 100%;
    margin-left: 2px;
  }

  .fb-marks {
    gap: 8px 10px;
  }

  .fb-trace-code {
    max-width: 100%;
    overflow-wrap: anywhere;
  }
}

/* ---------- 回答质量看板 ---------- */
.qa-card {
  margin-bottom: 16px;
}

.qa-range {
  flex: none;
}

.qa-body.loading {
  opacity: 0.65;
}

.qa-metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}

.qa-metric {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 11px 13px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--panel);
  min-width: 0;
}

.qa-metric-label {
  font-size: 12px;
  color: var(--muted);
}

.qa-metric-value {
  font-size: 19px;
  line-height: 1.25;
  font-weight: 650;
  color: var(--text, inherit);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.qa-metric-value.danger {
  color: #cf222e;
}

.qa-metric-value.good {
  color: #1a7f37;
}

.qa-metric-value.warn {
  color: #b7791f;
}

.qa-metric-sub {
  font-size: 11px;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.qa-panels {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.qa-panel {
  padding: 12px 14px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--panel);
  min-width: 0;
}

.qa-panel-title {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
  font-size: 13px;
  font-weight: 600;
}

.qa-panel-hint {
  font-size: 11px;
  font-weight: 400;
  color: var(--muted);
}

.qa-reasons,
.qa-nodes {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.qa-reason-row {
  display: grid;
  grid-template-columns: 104px 1fr 28px;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}

.qa-reason-label {
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.qa-reason-bar {
  height: 7px;
  border-radius: 999px;
  background: rgba(207, 34, 46, 0.09);
  overflow: hidden;
}

.qa-reason-bar i {
  display: block;
  height: 100%;
  border-radius: 999px;
  background: linear-gradient(90deg, #f08a8f, #cf222e);
  transition: width 0.3s ease;
}

.qa-reason-count {
  text-align: right;
  font-variant-numeric: tabular-nums;
  font-weight: 600;
}

.qa-node-row {
  display: grid;
  grid-template-columns: 1fr auto auto;
  align-items: center;
  gap: 10px;
  font-size: 12px;
}

.qa-node-name {
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.qa-node-avg {
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.qa-node-p95 {
  min-width: 74px;
  text-align: right;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

.qa-empty,
.qa-loading {
  margin: 0;
  padding: 18px 4px;
  text-align: center;
  font-size: 12px;
  color: var(--muted);
}

.qa-foot {
  margin: 10px 2px 0;
  font-size: 11px;
  color: var(--muted);
}

/* ---------- 追踪码耗时弹窗 ---------- */
.trace-loading {
  padding: 28px 8px;
  text-align: center;
  font-size: 13px;
  color: var(--muted);
}

.trace-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 10px;
}

.trace-chip {
  padding: 2px 9px;
  border: 1px solid var(--border);
  border-radius: 999px;
  font-size: 12px;
  color: var(--muted);
  background: var(--panel);
}

.trace-chip.warn {
  border-color: rgba(183, 121, 31, 0.3);
  color: #b7791f;
  background: rgba(183, 121, 31, 0.08);
}

.trace-chip.good {
  border-color: rgba(26, 127, 55, 0.3);
  color: #1a7f37;
  background: rgba(26, 127, 55, 0.08);
}

.trace-question {
  margin: 0 0 12px;
  padding: 8px 10px;
  border-radius: 8px;
  background: rgba(127, 127, 127, 0.08);
  font-size: 13px;
  line-height: 1.55;
}

.trace-steps {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 52vh;
  overflow-y: auto;
}

.trace-step {
  display: flex;
  gap: 9px;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 10px;
}

.trace-step-index {
  flex: none;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: rgba(127, 127, 127, 0.12);
  font-size: 11px;
  line-height: 20px;
  text-align: center;
  color: var(--muted);
}

.trace-step-main {
  flex: 1;
  min-width: 0;
}

.trace-step-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}

.trace-step-status {
  padding: 0 6px;
  border-radius: 999px;
  font-size: 11px;
  line-height: 17px;
  color: var(--muted);
  background: rgba(127, 127, 127, 0.1);
}

.trace-step-status.success {
  color: #1a7f37;
  background: rgba(26, 127, 55, 0.1);
}

.trace-step-status.skipped {
  color: #b7791f;
  background: rgba(183, 121, 31, 0.1);
}

.trace-step-status.failed,
.trace-step-status.error {
  color: #cf222e;
  background: rgba(207, 34, 46, 0.1);
}

.trace-step-source {
  font-size: 11px;
  color: var(--muted);
}

.trace-step-ms {
  margin-left: auto;
  font-size: 12px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.trace-step-note {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--muted);
  word-break: break-word;
}

@media (max-width: 900px) {
  .qa-metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .qa-panels {
    grid-template-columns: 1fr;
  }
}

.qa-followups,
.qa-recent-bad {
  grid-column: 1 / -1;
}

.qa-bad-list {
  display: grid;
  gap: 8px;
}

.qa-bad-item {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--panel);
}

.qa-bad-main {
  flex: 1;
  min-width: 0;
  display: grid;
  gap: 4px;
}

.qa-bad-question {
  margin: 0;
  font-size: 13px;
  font-weight: 500;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.qa-bad-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  font-size: 12px;
  color: var(--muted);
}

.qa-bad-reason {
  color: #b7791f;
}

.qa-bad-actions {
  display: flex;
  align-items: center;
  flex-shrink: 0;
  gap: 2px;
}

@media (max-width: 640px) {
  .qa-bad-item {
    flex-direction: column;
    align-items: flex-start;
  }
}

.qa-followups {
  grid-column: 1 / -1;
}

.qa-followup-summary {
  display: flex;
  align-items: baseline;
  gap: 6px;
  margin-bottom: 10px;
  font-size: 12px;
  color: var(--muted);
}

.qa-followup-summary strong {
  font-size: 22px;
  color: var(--text);
  font-variant-numeric: tabular-nums;
}

.qa-followup-rate {
  margin-left: auto;
}

.qa-followup-questions {
  list-style: none;
  margin: 10px 0 0;
  padding: 0;
  display: grid;
  gap: 6px;
}

.qa-followup-questions li {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  font-size: 12px;
  color: var(--muted);
  padding: 6px 10px;
  border-radius: 8px;
  background: var(--surface-soft, rgba(0, 0, 0, 0.03));
}

.qa-followup-questions li span {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.qa-followup-questions li em {
  flex-shrink: 0;
  font-style: normal;
  font-variant-numeric: tabular-nums;
}

.fb-eval-btn {
  margin-left: auto;
}

.trace-slow-hint {
  margin: 10px 0 12px;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid rgba(183, 121, 31, 0.28);
  background: rgba(183, 121, 31, 0.08);
  font-size: 12px;
  line-height: 1.6;
  color: #8a5a10;
}

.trace-slow-hint strong {
  display: block;
  margin-bottom: 2px;
  font-size: 12px;
}

.trace-slow-hint p {
  margin: 0;
}

.eval-form {
  display: grid;
  gap: 12px;
}

.eval-source {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
}

.eval-existing {
  margin: 0;
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid rgba(64, 158, 255, 0.25);
  background: rgba(64, 158, 255, 0.08);
  font-size: 12px;
  line-height: 1.5;
  color: var(--el-color-primary, #409eff);
}

.eval-field {
  display: grid;
  gap: 6px;
}

.eval-field label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text);
}

.eval-row {
  display: grid;
  grid-template-columns: 200px 1fr;
  gap: 12px;
}

.eval-hint {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--muted);
}

@media (max-width: 640px) {
  .eval-row {
    grid-template-columns: 1fr;
  }
}
</style>
