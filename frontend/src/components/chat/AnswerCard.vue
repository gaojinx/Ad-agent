<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, reactive, ref, watch } from 'vue'

import {
  ChatLineSquare,
  CircleCheck,
  CopyDocument,
  EditPen,
  Link,
  List,
  Reading,
  RefreshRight,
  Search,
  SwitchButton,
} from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import { submitFeedback, submitSuggestionAction, trackFollowupClick } from '@/api/chat'
import {
  CORRECTION_NODE_FALLBACK,
  createCorrectionRule,
  listCorrectionRules,
} from '@/api/corrections'
import ExportMenu from '@/components/common/ExportMenu.vue'
import { useChatStore } from '@/stores/chat'
import { usePreferencesStore } from '@/stores/preferences'
import { useSkillsStore } from '@/stores/skills'
import type { ChatMessage } from '@/stores/chat'
import type { CorrectionNodeOption } from '@/api/types'
import { columnsFromMeta, suggestFilename } from '@/utils/exportFile'
import { withTimeRange } from '@/utils/suggestionTime'

import AnomalyList from './AnomalyList.vue'
import PeriodChanges from './PeriodChanges.vue'
import ReasoningBlock from './ReasoningBlock.vue'
import ThinkingProcess from './ThinkingProcess.vue'
import ToolCallList from './ToolCallList.vue'

// AG Grid / ECharts / 代码高亮体积较大：按需加载，首屏不再预下载 900KB+ 表格依赖
const ResultGrid = defineAsyncComponent(() => import('./ResultGrid.vue'))
const StreamMarkdown = defineAsyncComponent(() => import('./StreamMarkdown.vue'))

let heavyPrefetched = false
function prefetchHeavyChunks(): void {
  if (heavyPrefetched) return
  heavyPrefetched = true
  void import('./ResultGrid.vue')
  void import('./StreamMarkdown.vue')
}

const props = defineProps<{ message: ChatMessage }>()
const preferences = usePreferencesStore()

// 用户一发出问题（pending）就提前拉取表格与 Markdown 渲染 chunk，回答到达时无需等待
watch(
  () => props.message.status,
  (status) => {
    if (status === 'pending') prefetchHeavyChunks()
  },
  { immediate: true },
)
const emit = defineEmits<{
  (event: 'retry'): void
  (event: 'ask', question: string): void
  /** 表格双击下钻：只填入输入框，由用户修改后发送 */
  (event: 'drill', question: string): void
  /** 引用这条问答，带回输入框继续追问 */
  (event: 'quote', payload: { id: string; label: string; text: string }): void
  (event: 'stop'): void
}>()

const NODE_LABELS: Record<string, string> = {
  understand: '理解问题',
  clarify: '请求澄清',
  intent: '意图判定',
  retrieve_meta: '查找数据',
  gen_sql: '生成查询',
  validate_sql: '安全检查',
  execute_sql: '读取数据',
  check_result: '核对结果',
  gen_report: '生成结论',
  answer_attachment: '解读附件',
  vision_recheck: '重新识别画面',
  general_answer: '组织回答',
  mcp_answer: '调用外部工具',
  action: '执行操作',
  trace_log: '整理结果',
  reject: '已拦截',
}

/** SSE 已返回的节点进度；为空时展示“理解问题”占位步骤 */
const progressSteps = computed(() =>
  (props.message.progress ?? []).map((event, index) => ({
    key: `${event.node}-${index}`,
    node: event.node,
    label: NODE_LABELS[event.node] ?? event.node,
    status: event.status === 'failed' ? ('failed' as const) : ('success' as const),
    duration: event.duration_ms >= 1 ? formatDuration(event.duration_ms) : '',
    summary: event.summary || '',
  })),
)

const SKILL_LABELS: Record<string, string> = {
  anomaly_diagnosis: '异常诊断',
  channel_compare: '渠道对比',
  daily_report: '日报汇报',
}

/** 未识别到时间范围时的快捷重问 */
const TIME_SUGGESTS = [
  { label: '昨天', question: '昨天各计划的消耗和线索成本' },
  { label: '上周', question: '上周各计划的消耗和线索成本' },
  { label: '本月', question: '本月各渠道的消耗和线索成本' },
  { label: '最近 30 天', question: '最近30天各计划的消耗和线索成本' },
]

const skillsStore = useSkillsStore()
const view = computed(() => props.message.response)
const skillInfo = computed(
  () => skillsStore.skills.find((item) => item.name === view.value?.skill) ?? null,
)
const skillLabel = computed(
  () => skillInfo.value?.title ?? SKILL_LABELS[view.value?.skill ?? ''] ?? view.value?.skill ?? '',
)
const intent = computed(() => view.value?.intent ?? 'in_scope')
const intentReason = computed(() => view.value?.intent_reason ?? '我目前只处理短视频投放数据的取数与诊断。')
const validateMsg = computed(() => view.value?.validate_msg ?? '')
const requestId = computed(() => view.value?.request_id || props.message.requestId || '')
/** 追踪码完整展示（过长时保留首尾，完整值放进 tooltip / 剪贴板） */
const shortRequestId = computed(() =>
  requestId.value.length > 26
    ? `${requestId.value.slice(0, 16)}…${requestId.value.slice(-4)}`
    : requestId.value,
)

/** 点击推荐追问：先上报点击事件（用于按点击率优化推荐排序），再把上下文问题填入输入框供编辑后发送 */
function onSuggestionClick(item: { label: string; question: string }, index: number): void {
  void trackFollowupClick({
    request_id: requestId.value,
    question: item.question,
    label: item.label,
    index,
    total: suggestions.value.length,
  })
  emit('drill', item.question)
}

/* ---------- 建议级采纳与执行闭环（M02）：每条建议独立采纳 / 忽略 / 设为跟踪任务 ---------- */

const suggestionActionBusy = ref(false)
/** 每条建议当前选中的回访天数（3 / 7），切换时只保留最后一次选择并同步高亮 */
const revisitChoice = ref<Record<string, number>>({})
const trackedQueues = new Map<string, Promise<void>>()

function suggestionKey(item: { id?: string; label: string; question: string }, index: number): string {
  return item.id || item.question || `s-${index}`
}

function hasRevisitChoice(item: { id?: string; label: string; question: string }, index: number): boolean {
  return Boolean(revisitChoice.value[suggestionKey(item, index)])
}

/**
 * 点击「3天 / 7天」：把建议问法的时间范围改写成所选天数并立即填入输入框，
 * 再把该建议登记为对应天数的回访任务；连续切换时后一次选择覆盖前一次（输入框与后端记录一致）。
 */
function onSuggestionTime(
  item: { id?: string; label: string; question: string },
  index: number,
  days: 3 | 7,
): void {
  const key = suggestionKey(item, index)
  revisitChoice.value = { ...revisitChoice.value, [key]: days }
  emit('drill', withTimeRange(item.question, days))
  const prev = trackedQueues.get(key) ?? Promise.resolve()
  const next = prev
    .catch(() => undefined)
    .then(() => onSuggestionAction(item, index, 'tracked', days))
  trackedQueues.set(key, next)
  void next.finally(() => {
    if (trackedQueues.get(key) === next) trackedQueues.delete(key)
  })
}

/** 记录建议动作：采纳 / 忽略 / 跟踪回访（revisitDays=3/7 时到期自动核对指标） */
async function onSuggestionAction(
  item: { id?: string; label: string; question: string },
  index: number,
  action: 'adopted' | 'ignored' | 'tracked',
  revisitDays = 0,
): Promise<void> {
  const notPending = !props.message.task && props.message.status !== 'pending'
  if (!notPending) return
  if (suggestionActionBusy.value) return
  suggestionActionBusy.value = true
  try {
    await submitSuggestionAction({
      suggestion_id: item.id || '',
      request_id: requestId.value,
      question: props.message.question || props.message.text,
      label: item.label,
      suggestion_text: item.question,
      origin: 'chat',
      status: action,
      revisit_days: revisitDays,
    })
    if (action === 'ignored') {
      ElMessage.info('已忽略这条建议，可在「对话与反馈」的建议明细里查看')
    } else if (action === 'tracked') {
      ElMessage.success(`已按「最近 ${revisitDays} 天」填入输入框，并设为 ${revisitDays} 天回访任务`)
    } else {
      ElMessage.success('已采纳：可在「对话与反馈」的建议明细里查看采纳记录')
    }
    // 上报点击便于排序优化；采纳/忽略本身也是一种反馈
    void trackFollowupClick({
      request_id: requestId.value,
      question: item.question,
      label: item.label,
      index,
      total: suggestions.value.length,
    }).catch(() => undefined)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '建议动作记录失败')
  } finally {
    suggestionActionBusy.value = false
  }
}

async function copyRequestId(): Promise<void> {
  if (!requestId.value) return
  try {
    await navigator.clipboard.writeText(requestId.value)
    ElMessage.success('追踪码已复制')
  } catch {
    ElMessage.error('复制失败，请手动复制')
  }
}
const sqlValid = computed(() => view.value?.sql_valid ?? false)
const report = computed(() => view.value?.report ?? (props.message.task ? props.message.text : ''))
/** 流式正文：与最终 report 一致时保留到结束，避免收尾整段重排 */
const isStreaming = computed(() => Boolean(props.message.streamText))
const liveReport = computed(() => props.message.streamText ?? report.value)
const rows = computed(() => view.value?.rows ?? [])
const columns = computed(() => view.value?.columns ?? [])
const columnMeta = computed(() => view.value?.column_meta ?? [])
const anomalies = computed(() => view.value?.anomalies ?? [])
const periodChanges = computed(() => view.value?.period_changes ?? [])
const trace = computed(() => view.value?.trace ?? [])
/** 导出文件名贴合本轮问句与统计区间，而不是无意义的请求 ID */
const filename = computed(() =>
  suggestFilename(
    props.message.question || props.message.text,
    view.value?.date_start,
    view.value?.date_end,
  ),
)
/** 导出标题优先用真实问句，避免所有 Word/PDF 都叫「投放数据」 */
const exportTitle = computed(() => {
  const raw =
    view.value?.intent_title ||
    props.message.question ||
    props.message.text ||
    '投放数据'
  return raw.replace(/\s+/g, ' ').trim().slice(0, 60) || '投放数据'
})
const attachmentNames = computed(() => view.value?.attachments ?? [])
const truncated = computed(() => view.value?.truncated ?? false)
const dataWarning = computed(() => view.value?.data_warning ?? '')
/** 主模型不可用时已由兜底模型接管：如实告知，避免用户以为是主模型答的 */
const fallbackNotice = computed(() => {
  if (!view.value?.fallback_used) return ''
  const model = view.value.model || ''
  const profile = view.value.answer_profile || ''
  // 配置名与模型名可能重复（如配置就叫「兜底模型」），去重后只保留有信息量的部分
  const who = profile && profile !== model ? `${profile}（${model}）` : model
  return who
    ? `主模型暂时不可用，本轮已自动切换到${who}继续作答，对话上下文已完整带过去`
    : '主模型暂时不可用，本轮已自动切换兜底模型继续作答，对话上下文已完整带过去'
})

/** 本轮确实检索到了外部资料：标出条数与来源，让「联网」有可见依据 */
const webNotice = computed(() => {
  const info = view.value?.web_lookup
  if (!info || info.ok === undefined) return ''
  if (info.ok) {
    const count = info.count ?? info.urls?.length ?? 0
    return count ? `已联网检索到 ${count} 条外部资料，回答已结合这些信息` : ''
  }
  // 失败也让用户知道原因，否则会误以为联网已经生效
  const reason = info.error || ''
  if (reason.includes('API Key')) return '联网搜索已开启但未配置检索 Key，当前回答未使用外部信息'
  if (reason.includes('关闭')) return ''
  return '本轮未能获取实时外部信息，回答基于已有知识'
})

const webNoticeTone = computed(() => (view.value?.web_lookup?.ok ? 'ok' : 'warn'))

/** 本轮回答引用了知识库（含 AI 外部学习自动启用的知识）：标出标题与来源/版本，让学习结果可见（M11） */
const knowledgeNotice = computed(() => {
  const refs = view.value?.knowledge_refs ?? []
  if (!refs.length) return ''
  const titles = refs.map((item) => item.title).filter(Boolean)
  if (!titles.length) return ''
  const autoCount = refs.filter((item) => item.auto).length
  const autoText = autoCount ? `（含 ${autoCount} 条 AI 自动学习）` : ''
  return `已引用知识库 ${titles.length} 条${autoText}：${titles.join('、')}`
})

/** 知识引用详情（来源 + 版本/创建时间），挂在提示气泡里（M11） */
const knowledgeNoticeTip = computed(() => {
  const refs = view.value?.knowledge_refs ?? []
  return refs
    .map((item) => {
      const source = item.sources?.length ? `来源：${item.sources.slice(0, 2).join('、')}` : '来源：内置知识'
      const version = item.created_at ? `版本：${item.created_at}` : item.version ? `版本：${item.version}` : ''
      return `${item.title}（${[source, version].filter(Boolean).join(' · ')}）`
    })
    .join('\n')
})

/** 本轮命中技能的来源与版本（M11）：区分「技能」与「知识」 */
const skillMetaTip = computed(() => {
  const meta = view.value?.skill_meta
  if (!meta) return ''
  const origin = meta.auto ? '自动学习' : '内置/手工'
  const source = meta.source ? `来源：${meta.source}` : ''
  const version = meta.version ? `版本：${meta.version}` : ''
  return [origin, source, version].filter(Boolean).join(' · ')
})

/** 本轮按用户教的自定义流程执行：标出流程名与步骤数，失败步骤如实提示 */
const playbookNotice = computed(() => {
  const info = view.value?.playbook
  if (!info?.name) return ''
  const total = info.steps?.length ?? 0
  const failed = info.failed ?? 0
  const tail = failed ? `，${failed} 步失败` : ''
  return `已按自定义流程「${info.name}」执行（${total} 步${tail}）`
})

/** 链接内容分析：让用户知道本轮确实读取了链接正文，失败时展示原因 */
const linkNotice = computed(() => {
  const info = view.value?.link_lookup
  if (!info || info.ok === undefined) return ''
  if (info.ok) {
    const count = info.success_count ?? info.count ?? 0
    const total = info.count ?? info.links?.length ?? count
    const failed = info.links?.filter((item) => !item.ok).length ?? 0
    if (failed > 0) {
      return `已读取 ${count}/${total} 个链接的正文内容，另有 ${failed} 个链接读取失败`
    }
    return count ? `已读取 ${count} 个链接的正文内容，回答基于这些信息` : ''
  }
  const reason = info.links?.find((item) => !item.ok)?.error || ''
  return reason ? `本轮未能读取链接内容：${reason}` : '本轮未能读取链接内容'
})

/** 外部来源链接只放行 http(s)：检索结果原样透传，防 javascript: 等协议注入 */
function safeExternalUrl(raw: unknown): string {
  const url = String(raw ?? '').trim()
  return /^https?:\/\//i.test(url) ? url : ''
}

const linkNoticeTone = computed(() => (view.value?.link_lookup?.ok ? 'ok' : 'warn'))

const localCorrectionNotice = ref('')
const correctionDialogOpen = ref(false)
const correctionSaving = ref(false)
const correctionCanGlobal = ref(false)
const correctionNodes = ref<CorrectionNodeOption[]>([...CORRECTION_NODE_FALLBACK])
const correctionForm = reactive({
  trigger: '',
  wrong_behavior: '',
  correct_behavior: '',
  target_node: 'all',
  priority: 50,
  scope: 'user' as 'user' | 'global',
})

const correctionLearnedNotice = computed(() => {
  if (localCorrectionNotice.value) return localCorrectionNotice.value
  const learned = view.value?.correction_learned
  if (!learned?.correct_behavior) return ''
  const slot = learned.target_node_label ? `（作用于${learned.target_node_label}）` : ''
  return `已记住这条纠错规则：${learned.correct_behavior}${slot}`
})

const appliedCorrections = computed(() => {
  const items = view.value?.corrections_applied
  return Array.isArray(items)
    ? items.filter((item) => Boolean(item && item.correct_behavior))
    : []
})

const correctionAppliedNotice = computed(() => {
  // 有“已记住/已添加”提示时优先展示新规则反馈，避免两条绿色提示堆叠
  if (correctionLearnedNotice.value) return ''
  const items = appliedCorrections.value
  if (!items.length) return ''
  const first = items[0].correct_behavior
  const extra = items.length > 1 ? ` 等 ${items.length} 条` : ''
  return `本次已应用纠错规则：${first}${extra}`
})

const correctionAppliedTip = computed(() =>
  appliedCorrections.value
    .map((item, index) => {
      const slot = item.target_node_label ? `（${item.target_node_label}）` : ''
      return `${index + 1}. ${item.correct_behavior}${slot}`
    })
    .join('\n'),
)

async function openCorrectionDialog(): Promise<void> {
  if (correctionSaving.value || props.message.status === 'pending') return
  correctionForm.trigger = (props.message.question || props.message.text || '').trim().slice(0, 120)
  correctionForm.wrong_behavior = ''
  correctionForm.correct_behavior = ''
  correctionForm.target_node = 'all'
  correctionForm.priority = 50
  correctionForm.scope = 'user'
  correctionDialogOpen.value = true
  try {
    const data = await listCorrectionRules()
    correctionCanGlobal.value = data.can_manage_global
    if (data.nodes.length) correctionNodes.value = data.nodes
  } catch {
    // 规则选项加载失败时继续使用内置节点，不阻塞用户提交纠错
  }
}

async function submitCorrection(): Promise<void> {
  if (correctionSaving.value) return
  const correct = correctionForm.correct_behavior.trim()
  if (correct.length < 2) {
    ElMessage.warning('请填写正确做法')
    return
  }
  correctionSaving.value = true
  try {
    const created = await createCorrectionRule({
      trigger: correctionForm.trigger.trim(),
      wrong_behavior: correctionForm.wrong_behavior.trim(),
      correct_behavior: correct,
      examples: (props.message.question || props.message.text || '').trim().slice(0, 800),
      target_node: correctionForm.target_node,
      priority: Number(correctionForm.priority ?? 50),
      scope: correctionCanGlobal.value ? correctionForm.scope : 'user',
    })
    localCorrectionNotice.value = `已添加纠错规则：${created.correct_behavior}（作用于${created.target_node_label}）`
    correctionDialogOpen.value = false
    ElMessage.success('已保存纠错规则，后续会按节点生效')
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '保存纠错规则失败')
  } finally {
    correctionSaving.value = false
  }
}
const linkSourceUrl = computed(() => {
  const item = view.value?.link_lookup?.links?.find((link) => link.ok)
  return safeExternalUrl(item?.final_url || item?.url)
})
const webSourceUrl = computed(() => safeExternalUrl(view.value?.web_lookup?.urls?.[0]))

/* ---------- 深度思考：实时显示推理摘要，正文开始后折叠成一行 ---------- */
const reasoningText = computed(() => (view.value?.reasoning?.text ?? '').trim())
/** 流式接收中的思考增量 */
const liveThinking = computed(() => (props.message.streamThinking ?? '').trim())
/** 优先展示流式增量；收尾后回落到后端落库的推理摘要 */
const thinkingText = computed(() => liveThinking.value || reasoningText.value)
/** 思考仍在流入（正文未开始）：展开 + 打字光标 */
const thinkingLive = computed(() => Boolean(liveThinking.value) && !isStreaming.value)
const autoMode = computed(() => view.value?.thinking_mode === 'auto')
const autoDeep = computed(
  () => autoMode.value && (view.value?.thinking_resolved ?? 'fast') === 'deep',
)
/** 自动模式判定为快速时，如实说明一句，避免用户以为自动模式没生效 */
const autoFastNote = computed(() => {
  if (!autoMode.value || autoDeep.value) return ''
  const reason = view.value?.thinking_reason || ''
  return reason
    ? `自动判断本轮保持快速（${reason}）`
    : '自动判断本轮问题较简单，保持快速回答'
})
const reasoningSeconds = computed(() => Number(view.value?.reasoning?.seconds || 0) || 0)
/** 本轮工具调用过程卡片（MCP 等外部调用） */
const toolCalls = computed(() => props.message.toolCalls ?? [])
/** 时间表达未被识别，已按默认最近 7 天兜底 */
const timeUnmatched = computed(
  () => intent.value === 'in_scope' && view.value?.time_matched === false,
)
const dateRangeText = computed(() => {
  const start = view.value?.date_start ?? ''
  const end = view.value?.date_end ?? ''
  if (!start || !end) return ''
  const short = (value: string) => value.slice(5).replace('-', '/')
  return start === end ? short(start) : `${short(start)} ~ ${short(end)}`
})
/** 双击下钻带上完整日期区间，避免模型重新猜时间 */
const drillPeriod = computed(() => {
  const start = view.value?.date_start ?? ''
  const end = view.value?.date_end ?? ''
  return start && end ? `${start} ~ ${end}` : ''
})

/* ---------- 看板下钻携带的分析上下文（M01）：回答顶部显示「本次统计范围」 ---------- */
const CHANNEL_LABELS: Record<string, string> = {
  douyin: '抖音',
  kuaishou: '快手',
  xiaohongshu: '小红书',
}

const carriedContextText = computed(() => {
  const context = props.message.analysisContext
  if (!context) return ''
  const start = context.date_start || ''
  const end = context.date_end || ''
  const parts: string[] = []
  if (start && end) {
    parts.push(start === end ? start : `${start.slice(5).replace('-', '/')} ~ ${end.slice(5).replace('-', '/')}`)
  }
  if (context.channel) parts.push(`渠道 ${CHANNEL_LABELS[context.channel] ?? context.channel}`)
  if (context.plan) parts.push(`计划 ${context.plan}`)
  return parts.join(' · ')
})

function formatDuration(ms: number): string {
  const value = Number(ms) || 0
  return value >= 1000 ? `${(value / 1000).toFixed(2)} s` : `${Math.round(value)} ms`
}

const latencyText = computed(() => {
  const ms = view.value?.latency_ms ?? 0
  if (!ms) return ''
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)} s` : `${Math.round(ms)} ms`
})

const createdText = computed(() => (view.value?.created_at ?? '').replace('T', ' ').slice(0, 19))

const traceTotal = computed(() =>
  trace.value.reduce((sum, step) => sum + (Number(step.duration_ms) || 0), 0),
)

const traceSteps = computed(() =>
  trace.value.map((step, index) => ({
    key: `${step.node}-${index}`,
    node: step.node,
    label: NODE_LABELS[step.node] ?? step.node,
    status: step.status,
    duration: step.duration_ms >= 1 ? formatDuration(step.duration_ms) : '',
    summary: step.summary || '',
  })),
)

/** 完成态优先沿用流式阶段的完整步骤，再用最终 trace 补时长与状态 */
const completedSteps = computed(() => {
  const finals = new Map(traceSteps.value.map((step) => [step.node, step]))
  const used = new Set<string>()
  const merged = progressSteps.value.map((step) => {
    const final = finals.get(step.node)
    if (!final) return { ...step, status: 'success' as const }
    used.add(step.node)
    return { ...final, key: step.key }
  })
  for (const step of traceSteps.value) {
    if (!used.has(step.node)) merged.push(step)
  }
  return merged
})

const traceTotalText = computed(() =>
  traceTotal.value > 0
    ? traceTotal.value >= 1000
      ? `${(traceTotal.value / 1000).toFixed(2)} s`
      : `${Math.round(traceTotal.value)} ms`
    : '',
)

const execMeta = computed(() => {
  const items: { label: string; value: string }[] = []
  if (latencyText.value) items.push({ label: '总耗时', value: latencyText.value })
  if (columns.value.length) items.push({ label: '结果行数', value: `${rows.value.length} 行` })
  if ((view.value?.retry_count ?? 0) > 0) {
    items.push({ label: '重试', value: `${view.value?.retry_count} 次` })
  }
  if (view.value?.model) {
    items.push({
      label: '模型',
      value: view.value.fallback_used
        ? `${view.value.model}（兜底）`
        : view.value.model,
    })
  }
  if (createdText.value) items.push({ label: '生成时间', value: createdText.value })
  return items
})

/* ---------- 数据来源与口径：让结论可复核、可追溯 ---------- */
const TABLE_LABELS: Record<string, string> = {
  ad_stat: '投放主表',
  ad_plan: '计划表',
  ad_creative: '创意表',
  ad_metric_meta: '指标元数据',
}

function tableLabel(name: string): string {
  const clean = String(name || '').trim()
  if (!clean) return ''
  if (TABLE_LABELS[clean]) return `${TABLE_LABELS[clean]} ${clean}`
  if (clean.startsWith('imp_att_')) return `附件临时表 ${clean}`
  if (clean.startsWith('imp_')) return `导入表 ${clean}`
  return clean
}

const sqlText = computed(() => String(view.value?.sql ?? '').trim())
const tablesUsed = computed(() =>
  (view.value?.tables_used ?? []).map(tableLabel).filter(Boolean),
)
const dataLatest = computed(() => String(view.value?.data_latest ?? '').trim())
const rangeNote = computed(() => String(view.value?.range_note ?? '').trim())
const fullDateRange = computed(() => {
  const start = view.value?.date_start ?? ''
  const end = view.value?.date_end ?? ''
  if (!start || !end) return ''
  return start === end ? start : `${start} ~ ${end}`
})
const attachmentSource = computed(() => {
  if (sqlText.value || !attachmentNames.value.length) return ''
  return `附件：${attachmentNames.value.join('、')}`
})
/** 导出的数据说明：与页面上展示的脚注完全同源 */
const sourceNote = computed(() => {
  const parts: string[] = []
  if (dataLatest.value) parts.push(`数据截至 ${dataLatest.value}`)
  if (fullDateRange.value) parts.push(`统计区间 ${fullDateRange.value}`)
  if (tablesUsed.value.length) parts.push(`数据来源 ${tablesUsed.value.join('、')}`)
  if (attachmentSource.value) parts.push(`数据来源 ${attachmentSource.value}`)
  if (rangeNote.value) parts.push(`口径：${rangeNote.value}`)
  if (scopeChip.value) parts.push(`结果范围：${scopeChip.value}`)
  return parts.join('；')
})

/** 结果口径：全量行数还是截断展示，回答底部与导出说明共用 */
const rowCount = computed(() => Number(view.value?.row_count ?? rows.value.length))
const scopeChip = computed(() => {
  if (!columns.value.length && !rows.value.length) return ''
  if (truncated.value) return `截断展示前 ${rows.value.length} 行 / 共 ${rowCount.value} 行`
  return `全量 ${rowCount.value} 行`
})

/** 回答可追溯：列出回答所依据的头部明细行，点击定位到结果表对应行 */
const TRACE_NAME_KEYS = [
  'plan_name', 'creative_title', 'account_name', 'advertiser_name', 'customer_name',
  'title', 'channel', 'plan_id', 'creative_id',
]
const resultGridRef = ref<{ focusRow: (index: number) => void } | null>(null)
const traceEntries = computed(() => {
  // 通用设置：可关闭「数据核对」头部明细行（结果表仍保留，只是不自动列出前几行摘要）
  if (preferences.prefs.show_trace_rows === false) return []
  if (!rows.value.length || !columns.value.length) return []
  const nameKey = TRACE_NAME_KEYS.find((key) => columns.value.includes(key)) || columns.value[0]
  const metricKeys = columnMeta.value
    .filter((meta) => ['currency', 'percent', 'number'].includes(meta.type) && meta.key !== nameKey)
    .slice(0, 2)
    .map((meta) => meta.key)
  return rows.value.slice(0, 5).map((row, index) => {
    const rawName = row[nameKey]
    const label = rawName === null || rawName === undefined || rawName === ''
      ? `第 ${index + 1} 行`
      : String(rawName)
    const metrics = metricKeys.map((key) => {
      const meta = columnMeta.value.find((item) => item.key === key)
      const value = row[key]
      let text = '-'
      if (value !== null && value !== undefined && value !== '') {
        const num = Number(value)
        if (!Number.isNaN(num)) {
          if (meta?.type === 'currency') {
            text = `¥${num.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
          } else if (meta?.type === 'percent') {
            text = `${(num * 100).toFixed(meta.precision ?? 2)}%`
          } else {
            text = num.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
          }
        } else {
          text = String(value)
        }
      }
      return `${meta?.label || key} ${text}`
    })
    return { index, label, metrics }
  })
})

function locateRow(index: number): void {
  resultGridRef.value?.focusRow(index)
}
const hasProvenance = computed(() => Boolean(sourceNote.value))

const exportColumns = computed(() => columnsFromMeta(columns.value, columnMeta.value))
const exportRows = computed(() => rows.value.slice(0, 2000))

async function writeClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // 非安全上下文或权限被拒时走下面的兜底
  }
  try {
    const area = document.createElement('textarea')
    area.value = text
    area.setAttribute('readonly', '')
    area.style.position = 'fixed'
    area.style.top = '-9999px'
    document.body.appendChild(area)
    area.select()
    const ok = document.execCommand('copy')
    area.remove()
    return ok
  } catch {
    return false
  }
}

const chatStore = useChatStore()

/** 工作中已用秒数：pending 期间每秒刷新 */
const elapsed = ref(0)
let elapsedTimer: number | undefined

function syncElapsed(): void {
  const start = props.message.ts
  if (props.message.status !== 'pending' || !start) {
    window.clearInterval(elapsedTimer)
    elapsedTimer = undefined
    return
  }
  elapsed.value = Math.max(0, Math.round((Date.now() - start) / 1000))
  if (!elapsedTimer) {
    elapsedTimer = window.setInterval(() => {
      elapsed.value = Math.max(0, Math.round((Date.now() - start) / 1000))
    }, 1000)
  }
}

watch(() => props.message.status, syncElapsed, { immediate: true })

async function copyReport(): Promise<void> {
  const text = report.value || intentReason.value
  if (!text) return
  const withNote = sourceNote.value
    ? `${text}\n\n——\n数据说明：${sourceNote.value}`
    : text
  const ok = await writeClipboard(withNote)
  if (ok) ElMessage.success(sourceNote.value ? '报告已复制（含数据说明）' : '报告已复制')
  else ElMessage.error('复制失败，请手动复制')
}

function quoteAnswer(): void {
  const answer = (report.value || intentReason.value).trim()
  if (!answer) return
  const question = (props.message.question || '').trim()
  const text = [question ? `用户：${question}` : '', `助手：${answer}`]
    .filter(Boolean)
    .join('\n')
    .slice(0, 1400)
  const label = (question || answer).replace(/\s+/g, ' ').slice(0, 36)
  emit('quote', { id: props.message.id, label, text })
  ElMessage.success('已引用，输入下一句继续追问')
}

/** 反馈随消息持久化；点踩弹出原因分类面板，便于质量看板按原因聚合 */
const feedbackSubmitting = ref(false)
const downDialogVisible = ref(false)
const downPreset = ref('')
const downDetail = ref('')
const DOWN_REASONS = [
  '数字/结论不对',
  '答非所问',
  '太长/太啰嗦',
  '建议太空泛',
  '排版像模板',
  '响应太慢',
  '其他',
]

function openDownDialog(): void {
  if (feedbackSubmitting.value) return
  const current = props.message.feedback ?? null
  if (current === 'down') {
    chatStore.setMessageFeedback(props.message.id, null)
    return
  }
  downPreset.value = ''
  downDetail.value = ''
  downDialogVisible.value = true
}

function closeDownDialog(): void {
  if (feedbackSubmitting.value) return
  downDialogVisible.value = false
}

async function submitDown(useReason: boolean): Promise<void> {
  if (feedbackSubmitting.value) return
  const current = props.message.feedback ?? null
  const oldReason = props.message.feedbackReason
  let reason = ''
  if (useReason) {
    const detail = downDetail.value.trim()
    const preset = downPreset.value
    if (preset && preset !== '其他') {
      reason = detail ? `${preset}：${detail}` : preset
    } else if (detail) {
      reason = preset === '其他' ? `其他：${detail}` : detail
    } else if (preset) {
      reason = preset
    }
    reason = reason.slice(0, 200)
  }
  feedbackSubmitting.value = true
  try {
    chatStore.setMessageFeedback(props.message.id, 'down', reason || undefined)
    const ok = await submitFeedback({
      request_id: requestId.value,
      question: props.message.question || props.message.text,
      report: report.value,
      rating: 'bad',
      reason,
    })
    if (!ok) {
      chatStore.setMessageFeedback(props.message.id, current, oldReason)
      ElMessage.error('反馈提交失败，请稍后重试')
      return
    }
    downDialogVisible.value = false
    ElMessage.success('感谢反馈，会用来改进回答')
  } finally {
    feedbackSubmitting.value = false
  }
}

async function setFeedback(value: 'up' | 'down'): Promise<void> {
  if (feedbackSubmitting.value) return
  const current = props.message.feedback ?? null
  const oldReason = props.message.feedbackReason
  if (value === 'down') {
    openDownDialog()
    return
  }
  if (current === value) {
    chatStore.setMessageFeedback(props.message.id, null)
    return
  }
  feedbackSubmitting.value = true
  try {
    chatStore.setMessageFeedback(props.message.id, 'up')
    const ok = await submitFeedback({
      request_id: requestId.value,
      question: props.message.question || props.message.text,
      report: report.value,
      rating: 'good',
    })
    if (!ok) {
      chatStore.setMessageFeedback(props.message.id, current, oldReason)
      ElMessage.error('反馈提交失败，请稍后重试')
      return
    }
    ElMessage.success('感谢反馈')
  } finally {
    feedbackSubmitting.value = false
  }
}

onBeforeUnmount(() => {
  if (typeof window.speechSynthesis !== 'undefined') window.speechSynthesis.cancel()
  window.clearInterval(elapsedTimer)
})

/** 追问由后端按本轮问句与结果生成，不再固定使用欢迎页示例 */
const followUp = computed(() => view.value?.follow_up ?? '')
const suggestions = computed(() => view.value?.suggestions ?? [])

/** 报告里的“按产品线/按投放目标/按地域人群”等维度，抽成可点击填入输入框的入口 */
const dimensionOptions = computed(() => {
  if (props.message.status === 'pending') return []
  const found: Array<{ label: string; question: string }> = []
  const seen = new Set<string>()
  const base = (props.message.question || '').trim()
  const cleanLabel = (raw: string): string =>
    raw
      .replace(/[*_`]/g, '')
      .replace(/[（(].*?[）)]/g, '')
      .replace(/[：:]\s*$/, '')
      .trim()
  const extractLabel = (line: string): string | null => {
    const bulletBold = line.match(/^\s*[-*]\s+\*\*(按[^*\n]{1,24})\*\*\s*[：:]/)
    if (bulletBold) return bulletBold[1]
    const bulletPlain = line.match(/^\s*[-*]\s+(按[^\n：:]{1,24})\s*[：:]/)
    if (bulletPlain) return bulletPlain[1]
    const boldPlain = line.match(/^\s*\*\*(按[^*\n]{1,24})\*\*\s*[：:]/)
    if (boldPlain) return boldPlain[1]
    const numbered = line.match(
      /^\s*(?:[一二三四五六七八九十]+|\d+)[、.．]\s*(按[^\n：:]{1,24})\s*$/,
    )
    if (numbered) return numbered[1]
    const heading = line.match(/^\s*#{2,6}\s*(.+?)\s*$/)
    if (heading) {
      const text = heading[1]
      const inParens = text.match(/[（(](按[^）)]{1,24})[）)]/)
      if (inParens) return inParens[1]
      const withoutNumber = text.replace(/^(?:[一二三四五六七八九十]+|\d+)[、.．]\s*/, '').trim()
      return /^按/.test(withoutNumber) ? withoutNumber : null
    }
    // 例如“鱼跃品牌账号分类（按投放产品/目标）”
    const inlineParens = line.match(/^[^\n]{0,30}[（(](按[^）)]{1,24})[）)]/)
    if (inlineParens) return inlineParens[1]
    // 普通段落里的“按产品线：……”也算一个可下钻维度
    const plain = line.match(/^\s*(按[^\n：:]{1,24})\s*[：:]/)
    return plain ? plain[1] : null
  }
  for (const line of report.value.split(/\r?\n/)) {
    const raw = extractLabel(line)
    if (!raw) continue
    const label = cleanLabel(raw)
    if (!label) continue
    const stem = label.replace(/(分类|分组|拆解|汇总|统计|对比|分析)$/, '').trim()
    if (!stem || seen.has(stem)) continue
    seen.add(stem)
    const fallback = /(分类|分组|拆解|维度)$/.test(stem) ? stem : `${stem}分类`
    const question =
      base && base.length <= 36 && !/^(重新|再|按)/.test(base)
        ? `${stem}${base}`
        : fallback
    found.push({ label, question })
  }
  return found.length >= 2 ? found.slice(0, 4) : []
})
const showFollowUpPrompt = computed(
  () => !!followUp.value && !report.value.includes(followUp.value),
)
const showFollowUp = computed(
  () =>
    !timeUnmatched.value &&
    !view.value?.action_type &&
    intent.value !== 'unsafe' &&
    (showFollowUpPrompt.value || suggestions.value.length > 0),
)

const intentLabel = computed(() => {
  if (props.message.task) return '定时任务'
  if (view.value?.timed_out) return '处理超时'
  if (intent.value === 'unsafe') return '安全拦截'
  if (view.value?.action_type === 'create_skill') return '技能已保存'
  if (view.value?.action_type === 'create_task') return '定时任务已创建'
  if (view.value?.action_type?.endsWith('_task')) return '定时任务操作'
  if (view.value?.intent_reason?.includes('项目配置')) return '配置指引'
  if (view.value?.general_answer) return '通用回答'
  if (view.value?.clarify_question) return '待补充'
  if (view.value?.invalid_question) return '待确认'
  if (intent.value === 'out_of_scope') return '超出范围'
  return '投放数据查询'
})
const intentTitle = computed(
  () => view.value?.intent_title || '问题超出投放分析范围',
)

const pad2 = (value: number) => String(value).padStart(2, '0')

/** 回复时间：任务报告优先用运行时间，普通回答用消息创建时间 */
const replyTime = computed(() => {
  let timestamp = Number(props.message.ts) || 0
  if (props.message.task && props.message.taskRunAt) {
    const runAt = Date.parse(props.message.taskRunAt)
    if (!Number.isNaN(runAt)) timestamp = runAt
  }
  if (!timestamp) return null
  const date = new Date(timestamp)
  const now = new Date()
  const time = `${pad2(date.getHours())}:${pad2(date.getMinutes())}`
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate()
  const label = sameDay
    ? time
    : date.getFullYear() === now.getFullYear()
      ? `${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${time}`
      : `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${time}`
  return {
    label,
    iso: date.toISOString(),
    title: `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${time}`,
  }
})

</script>

<template>
  <article class="answer-card" :class="{ pending: message.status === 'pending', failed: message.status === 'error' }">
    <template v-if="message.status === 'pending'">
      <ThinkingProcess
        :steps="progressSteps"
        pending
        :elapsed="elapsed"
        :stoppable="!message.task"
        @stop="emit('stop')"
      />
      <div v-if="message.reconnecting" class="reconnect-state" role="status">
        <span class="reconnect-dot" />
        连接中断，正在自动重连<template v-if="message.reconnectAttempt">（第 {{ message.reconnectAttempt }} 次）</template>…
      </div>

      <!-- 流式阶段：思考区默认收起，只保留标题与当前摘要，正文边到边渲染 -->
      <ReasoningBlock
        v-if="thinkingText"
        :text="thinkingText"
        :live="thinkingLive"
        :duration-ms="message.thinkingMs ?? 0"
        :seconds="reasoningSeconds"
      />
      <ToolCallList v-if="toolCalls.length" :calls="toolCalls" />
      <StreamMarkdown
        v-if="message.streamText"
        :markdown="message.streamText"
        streaming
      />
    </template>

    <template v-else-if="message.status === 'error'">
      <div class="callout danger">
        <strong>分析失败</strong>
        <p>{{ message.error || '请求失败，请稍后重试' }}</p>
      </div>
      <div class="answer-actions">
        <el-button size="small" @click="emit('retry')">重试</el-button>
      </div>
    </template>

    <template v-else>
      <div class="answer-head">
        <span class="status-dot" :class="intent" />
        <span class="head-meta">{{ intentLabel }}</span>
        <span
          v-if="message.task"
          class="range-chip task-chip"
          :title="message.task.question"
        >{{ message.task.code }} {{ message.task.name }}</span>
        <span
          v-if="dateRangeText"
          class="range-chip"
          :title="`实际统计区间 ${view?.date_start} ~ ${view?.date_end}`"
        >{{ dateRangeText }}</span>
        <span
          v-if="carriedContextText"
          class="range-chip carry-chip"
          title="看板下钻时携带的统计范围：本会话后续问题继续按同一范围统计"
        >本次统计范围 {{ carriedContextText }}</span>
        <span
          v-if="view?.mcp_server"
          class="range-chip mcp-chip"
          :title="`通过 MCP 外部工具 ${view.mcp_server} / ${view.mcp_tool} 取数`"
        >外部工具 · {{ view.mcp_server }}</span>
        <span
          v-if="skillLabel"
          class="skill-chip"
          :title="skillMetaTip || '技能：取数/分析套路，gen_sql 阶段注入指引'"
        >技能 · {{ skillLabel }}</span>
        <span
          v-if="skillInfo?.auto || view?.skill_meta?.auto"
          class="skill-chip auto"
          :title="skillMetaTip"
        >自动学习</span>
        <time
          v-if="replyTime"
          class="answer-time"
          :datetime="replyTime.iso"
          :title="`回复时间 ${replyTime.title}`"
        >{{ replyTime.label }}</time>
      </div>

      <ThinkingProcess
        v-if="completedSteps.length"
        :steps="completedSteps"
        :total-text="traceTotalText"
      />

      <div v-if="fallbackNotice" class="fallback-notice">
        <el-icon><SwitchButton /></el-icon>
        <span>{{ fallbackNotice }}</span>
      </div>

      <div v-if="correctionLearnedNotice" class="web-notice ok">
        <el-icon><CircleCheck /></el-icon>
        <span>{{ correctionLearnedNotice }}</span>
      </div>

      <div v-else-if="correctionAppliedNotice" class="web-notice ok" :title="correctionAppliedTip">
        <el-icon><CircleCheck /></el-icon>
        <span>{{ correctionAppliedNotice }}</span>
      </div>

      <div v-if="knowledgeNotice" class="web-notice ok" :title="knowledgeNoticeTip">
        <el-icon><Reading /></el-icon>
        <span>知识 · {{ knowledgeNotice }}</span>
      </div>

      <div v-if="playbookNotice" class="web-notice" :class="(view?.playbook?.failed ?? 0) > 0 ? 'warn' : 'ok'">
        <el-icon><List /></el-icon>
        <span>{{ playbookNotice }}</span>
      </div>

      <div v-if="webNotice" class="web-notice" :class="webNoticeTone">
        <el-icon><Search /></el-icon>
        <span>{{ webNotice }}</span>
        <a
          v-if="webSourceUrl"
          class="web-notice-link"
          :href="webSourceUrl"
          target="_blank"
          rel="noopener noreferrer"
        >
          查看来源
        </a>
      </div>

      <div v-if="linkNotice" class="web-notice" :class="linkNoticeTone">
        <el-icon><Link /></el-icon>
        <span>{{ linkNotice }}</span>
        <a
          v-if="linkSourceUrl"
          class="web-notice-link"
          :href="linkSourceUrl"
          target="_blank"
          rel="noopener noreferrer"
        >
          查看来源
        </a>
      </div>

      <div v-if="autoFastNote" class="auto-mode-note">
        <span>{{ autoFastNote }}</span>
      </div>

      <div v-if="thinkingText" class="reasoning-wrap">
        <ReasoningBlock
          :text="thinkingText"
          :duration-ms="message.thinkingMs ?? 0"
          :seconds="reasoningSeconds"
        />
      </div>

      <ToolCallList v-if="toolCalls.length" :calls="toolCalls" />

      <template v-if="intent === 'unsafe'">
        <div class="callout danger">
          <strong>该请求已被安全策略拦截</strong>
          <p>{{ validateMsg || '检测到危险操作，已拦截且未执行。' }}</p>
        </div>
      </template>

      <template v-else-if="intent === 'out_of_scope'">
        <StreamMarkdown v-if="view?.general_answer && report" :markdown="report" />
        <div v-else class="callout warning">
          <strong>{{ intentTitle }}</strong>
          <p>{{ intentReason }}</p>
        </div>
      </template>

      <template v-else>
        <div v-if="timeUnmatched" class="callout time-note">
          <strong>未识别到明确时间范围，已按默认「最近 7 天」统计</strong>
          <div class="time-suggest">
            <span class="muted">换个时间再问：</span>
            <el-tag
              v-for="item in TIME_SUGGESTS"
              :key="item.label"
              size="small"
              effect="plain"
              class="suggest-tag"
              @click="emit('ask', item.question)"
            >
              {{ item.label }}
            </el-tag>
          </div>
        </div>

        <div v-if="dataWarning" class="callout time-note">
          <strong>数据新鲜度提醒</strong>
          <p>{{ dataWarning }}</p>
        </div>

        <!-- 仅在真正生成过 SQL 且未通过时提示；附件问答与能力边界说明由报告本身解释 -->
        <div v-if="!sqlValid && view?.sql" class="callout danger">
          <strong>{{ validateMsg || 'SQL 校验未通过' }}</strong>
        </div>

        <div v-if="attachmentNames.length && !view?.sql" class="callout file-note">
          <strong>基于 {{ attachmentNames.length }} 个附件回答</strong>
          <p class="file-note-list">
            <span v-for="name in attachmentNames" :key="name" class="file-chip">{{ name }}</span>
          </p>
        </div>

        <StreamMarkdown v-if="liveReport" :markdown="liveReport" />

        <div class="answer-extras">
        <div v-if="dimensionOptions.length" class="dimension-actions">
          <span class="dimension-hint">点维度填入输入框</span>
          <button
            v-for="item in dimensionOptions"
            :key="item.label"
            type="button"
            class="dimension-chip"
            :title="`填入：${item.question}`"
            @click="emit('drill', item.question)"
          >
            {{ item.label }}
          </button>
        </div>

        <PeriodChanges v-if="periodChanges.length" :items="periodChanges" />

        <!-- 零异常不再渲染占位区块：正文已如实说明，避免每条回答都挂一个空的「异常提醒」 -->
        <AnomalyList
          v-if="anomalies.length"
          :anomalies="anomalies"
          @drill="emit('drill', $event)"
        />

        <p v-if="truncated" class="truncated-note">
          结果已截断，仅展示前 {{ rows.length }} 行。
        </p>

        <div v-if="traceEntries.length" class="trace-rows">
          <div class="trace-rows-head">
            <span class="trace-rows-title">数据核对</span>
            <span class="trace-rows-hint">回答依据的明细行，点击定位到表格</span>
          </div>
          <div class="trace-rows-list">
            <button
              v-for="item in traceEntries"
              :key="item.index"
              type="button"
              class="trace-row-chip"
              :title="`定位到第 ${item.index + 1} 行`"
              @click="locateRow(item.index)"
            >
              <span class="trace-row-name">{{ item.label }}</span>
              <span v-if="item.metrics.length" class="trace-row-metrics">{{ item.metrics.join(' · ') }}</span>
            </button>
          </div>
        </div>

        <ResultGrid
          ref="resultGridRef"
          v-if="columns.length || rows.length"
          :columns="columns"
          :column-meta="columnMeta"
          :rows="rows"
          :filename="filename"
          :period="drillPeriod"
          :title="exportTitle"
          :question="message.question || message.text"
          :report="report"
          :date-start="view?.date_start"
          :date-end="view?.date_end"
          :source-note="sourceNote"
          @drill="emit('drill', $event)"
        />

        <div v-if="execMeta.length" class="exec-meta">
          <span v-for="item in execMeta" :key="item.label">{{ item.label }} {{ item.value }}</span>
        </div>

        <div v-if="hasProvenance" class="answer-provenance">
          <div class="provenance-head">
            <span class="provenance-title">数据说明</span>
            <span v-if="dataLatest" class="provenance-chip" :class="{ warn: Boolean(dataWarning) }">
              数据截至 {{ dataLatest }}
            </span>
            <span v-if="fullDateRange" class="provenance-chip">
              统计区间 {{ fullDateRange }}
            </span>
            <span v-if="tablesUsed.length" class="provenance-chip" :title="tablesUsed.join('、')">
              数据来源 {{ tablesUsed.join('、') }}
            </span>
            <span v-if="attachmentSource" class="provenance-chip" :title="attachmentSource">
              {{ attachmentSource }}
            </span>
            <span v-if="scopeChip" class="provenance-chip" :class="{ warn: truncated }">
              {{ scopeChip }}
            </span>
          </div>
          <p v-if="rangeNote" class="provenance-note">口径说明：{{ rangeNote }}</p>
        </div>
        </div>
      </template>

      <div v-if="showFollowUp" class="follow-up">
        <p v-if="showFollowUpPrompt" class="follow-up-question">{{ followUp }}</p>
        <div v-if="suggestions.length" class="suggest">
          <span class="muted">试试这样问：</span>
          <span v-for="(item, index) in suggestions" :key="item.id || item.question" class="suggest-entry">
            <el-tag
              size="small"
              effect="plain"
              class="suggest-tag"
              :title="`点击填入输入框：${item.question}`"
              @click="onSuggestionClick(item, index)"
            >
              {{ item.label }}
            </el-tag>
            <span
              class="suggest-actions"
              :class="{ 'has-active': hasRevisitChoice(item, index) }"
              role="group"
              :aria-label="`建议「${item.label}」的动作`"
            >
              <button
                type="button"
                class="suggest-act adopt"
                title="采纳这条建议：记录采纳人与时间，可在建议明细里回访核对"
                @click.stop="onSuggestionAction(item, index, 'adopted')"
              >采纳</button>
              <button
                type="button"
                class="suggest-act track"
                :class="{ active: revisitChoice[suggestionKey(item, index)] === 3 }"
                title="按最近 3 天填入输入框，并设为 3 天回访任务"
                @click.stop="onSuggestionTime(item, index, 3)"
              >3天</button>
              <button
                type="button"
                class="suggest-act track"
                :class="{ active: revisitChoice[suggestionKey(item, index)] === 7 }"
                title="按最近 7 天填入输入框，并设为 7 天回访任务"
                @click.stop="onSuggestionTime(item, index, 7)"
              >7天</button>
              <button
                type="button"
                class="suggest-act ignore"
                title="忽略这条建议：不再跟踪"
                @click.stop="onSuggestionAction(item, index, 'ignored')"
              >忽略</button>
            </span>
          </span>
        </div>
      </div>

      <div class="answer-toolbar">
        <el-tooltip content="复制报告（含数据说明）" placement="top" :show-after="0" :hide-after="0" :enterable="false">
          <el-button text class="tool-btn" aria-label="复制报告" @click="copyReport">
            <el-icon :size="15"><CopyDocument /></el-icon>
          </el-button>
        </el-tooltip>
        <ExportMenu
          v-if="!columns.length && !rows.length && report"
          class="toolbar-export"
          :columns="exportColumns"
          :rows="exportRows"
          :filename="filename"
          :title="exportTitle"
          :question="message.question || message.text"
          :report="report"
          :date-start="view?.date_start"
          :date-end="view?.date_end"
          :source-note="sourceNote"
        />
        <el-tooltip content="重新生成" placement="top" :show-after="0" :hide-after="0" :enterable="false">
          <el-button text class="tool-btn" aria-label="重新生成" @click="emit('retry')">
            <el-icon :size="15"><RefreshRight /></el-icon>
          </el-button>
        </el-tooltip>
        <el-tooltip
          v-if="!message.task"
          content="指出错误并记为纠错规则，下次自动规避"
          placement="top"
          :show-after="0"
          :hide-after="0"
          :enterable="false"
        >
          <el-button text class="tool-btn" aria-label="纠正这条回答" @click="openCorrectionDialog">
            <el-icon :size="15"><EditPen /></el-icon>
          </el-button>
        </el-tooltip>
        <el-tooltip content="引用这条问答继续追问" placement="top" :show-after="0" :hide-after="0" :enterable="false">
          <el-button text class="tool-btn" aria-label="引用这条问答" @click="quoteAnswer">
            <el-icon :size="15"><ChatLineSquare /></el-icon>
          </el-button>
        </el-tooltip>
        <el-tooltip content="有用" placement="top" :show-after="0" :hide-after="0" :enterable="false">
          <el-button text class="tool-btn" :class="{ active: message.feedback === 'up' }" aria-label="回答有用" @click="setFeedback('up')">
            <svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor" aria-hidden="true">
              <path d="M1 21h4V9H1v12zm22-11c0-1.1-.9-2-2-2h-6.31l.95-4.57.03-.32c0-.41-.17-.79-.44-1.06L14.17 1 7.59 7.59C7.22 7.95 7 8.45 7 9v10c0 1.1.9 2 2 2h9c.83 0 1.54-.5 1.84-1.22l3.02-7.05c.09-.23.14-.47.14-.73v-2z" />
            </svg>
          </el-button>
        </el-tooltip>
        <el-tooltip
          :content="message.feedback === 'down' && message.feedbackReason ? `已记录：${message.feedbackReason}` : '没用'"
          placement="top"
          :show-after="0"
          :hide-after="0"
          :enterable="false"
        >
          <el-button text class="tool-btn" :class="{ active: message.feedback === 'down' }" aria-label="回答没用" @click="setFeedback('down')">
            <svg class="thumb-down" viewBox="0 0 24 24" width="15" height="15" fill="currentColor" aria-hidden="true">
              <path d="M1 21h4V9H1v12zm22-11c0-1.1-.9-2-2-2h-6.31l.95-4.57.03-.32c0-.41-.17-.79-.44-1.06L14.17 1 7.59 7.59C7.22 7.95 7 8.45 7 9v10c0 1.1.9 2 2 2h9c.83 0 1.54-.5 1.84-1.22l3.02-7.05c.09-.23.14-.47.14-.73v-2z" />
            </svg>
          </el-button>
        </el-tooltip>
      </div>

      <div v-if="requestId" class="trace-footer">
        <el-tooltip
          :content="`追踪码 ${requestId}（点击复制，用于定位问题）`"
          placement="top"
          :show-after="0"
          :hide-after="0"
          :enterable="false"
        >
          <button type="button" class="trace-code" @click="copyRequestId">
            追踪码 {{ shortRequestId }}
          </button>
        </el-tooltip>
      </div>
    </template>

    <div v-if="requestId && message.status === 'error'" class="trace-footer">
      <el-tooltip
        :content="`追踪码 ${requestId}（点击复制，用于定位问题）`"
        placement="top"
        :show-after="0"
        :hide-after="0"
        :enterable="false"
      >
        <button type="button" class="trace-code" @click="copyRequestId">
          追踪码 {{ shortRequestId }}
        </button>
      </el-tooltip>
    </div>

    <el-dialog
      v-model="downDialogVisible"
      title="哪里不满意？"
      width="460px"
      append-to-body
      :close-on-click-modal="!feedbackSubmitting"
      :close-on-press-escape="!feedbackSubmitting"
      :show-close="!feedbackSubmitting"
      class="down-reason-dialog"
    >
      <p class="down-reason-tip">选一个最接近的原因（可选），会帮我们定位问题；补充说明效果更好。</p>
      <div class="down-reason-grid">
        <button
          v-for="item in DOWN_REASONS"
          :key="item"
          type="button"
          class="down-reason-chip"
          :class="{ active: downPreset === item }"
          @click="downPreset = downPreset === item ? '' : item"
        >
          {{ item }}
        </button>
      </div>
      <el-input
        v-model="downDetail"
        type="textarea"
        :rows="3"
        maxlength="120"
        show-word-limit
        resize="none"
        placeholder="还想补充什么？（选填，例如：数字对不上、漏了某个计划）"
      />
      <template #footer>
        <el-button text :disabled="feedbackSubmitting" @click="closeDownDialog">取消</el-button>
        <el-button :loading="feedbackSubmitting" @click="submitDown(false)">不填原因直接提交</el-button>
        <el-button type="primary" :loading="feedbackSubmitting" @click="submitDown(true)">
          提交反馈
        </el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="correctionDialogOpen"
      title="纠正这条回答"
      width="min(560px, 92vw)"
      append-to-body
      :close-on-click-modal="!correctionSaving"
      :close-on-press-escape="!correctionSaving"
      :show-close="!correctionSaving"
      class="correction-quick-dialog"
    >
      <p class="correction-quick-tip">
        保存后会作为纠错规则在后续回答/执行时按节点注入，可在「设置 → AI 与数据 → 数据管理 → 纠错规则」中随时修改或停用。
      </p>
      <el-form label-position="top" class="correction-quick-form">
        <el-form-item label="适用场景 / 触发条件">
          <el-input
            v-model="correctionForm.trigger"
            maxlength="120"
            show-word-limit
            placeholder="什么场景下要避免这个错误，例如：询问最近几天数据时"
          />
        </el-form-item>
        <el-form-item label="作用节点">
          <el-select v-model="correctionForm.target_node" class="correction-quick-select">
            <el-option
              v-for="node in correctionNodes"
              :key="node.value"
              :label="node.label"
              :value="node.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item v-if="correctionCanGlobal" label="生效范围">
          <el-select v-model="correctionForm.scope" class="correction-quick-select">
            <el-option label="仅自己使用" value="user" />
            <el-option label="全局生效（所有用户）" value="global" />
          </el-select>
        </el-form-item>
        <el-form-item label="优先级（0-100，越高越优先）">
          <el-input-number
            v-model="correctionForm.priority"
            :min="0"
            :max="100"
            :step="5"
            controls-position="right"
          />
        </el-form-item>
        <el-form-item label="错误做法（可选）">
          <el-input
            v-model="correctionForm.wrong_behavior"
            type="textarea"
            :rows="2"
            maxlength="200"
            show-word-limit
            placeholder="这条回答哪里做错了，例如：点击 3 天后仍按 7 天口径统计"
          />
        </el-form-item>
        <el-form-item label="正确做法" required>
          <el-input
            v-model="correctionForm.correct_behavior"
            type="textarea"
            :rows="3"
            maxlength="300"
            show-word-limit
            placeholder="以后遇到类似问题应该怎么做，例如：先按输入框选中的天数同步口径，再生成查询"
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button text :disabled="correctionSaving" @click="correctionDialogOpen = false">
          取消
        </el-button>
        <el-button type="primary" :loading="correctionSaving" @click="submitCorrection">
          保存并生效
        </el-button>
      </template>
    </el-dialog>
  </article>
</template>

<style scoped>
.correction-quick-tip {
  margin: 0 0 14px;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}
.correction-quick-form :deep(.el-form-item) {
  margin-bottom: 12px;
}
.correction-quick-select {
  width: 100%;
}
.down-reason-tip {
  margin: 0 0 12px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--el-text-color-secondary);
}
.down-reason-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}
.down-reason-chip {
  padding: 6px 12px;
  border: 1px solid var(--el-border-color);
  border-radius: 999px;
  background: var(--el-fill-color-blank);
  color: var(--el-text-color-regular);
  font-size: 13px;
  line-height: 1.4;
  cursor: pointer;
  transition: all 0.18s ease;
}
.down-reason-chip:hover {
  border-color: var(--el-color-primary-light-5);
  color: var(--el-color-primary);
}
.down-reason-chip.active {
  border-color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
  font-weight: 500;
}

.suggest-entry {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin: 2px 4px 2px 0;
}

.suggest-actions {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  opacity: 0;
  transition: opacity 0.15s ease;
}

.suggest-entry:hover .suggest-actions,
.suggest-actions.has-active {
  opacity: 1;
}

.suggest-act {
  padding: 1px 7px;
  border: 1px solid var(--border, rgba(127, 127, 127, 0.25));
  border-radius: 999px;
  background: transparent;
  color: var(--muted, #6b7280);
  font-size: 11px;
  line-height: 1.5;
  cursor: pointer;
  transition: all 0.15s ease;
}

.suggest-act:hover {
  border-color: var(--el-color-primary, #409eff);
  color: var(--el-color-primary, #409eff);
}

.suggest-act.track.active {
  border-color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
  font-weight: 500;
}

.suggest-act.ignore:hover {
  border-color: var(--el-color-danger, #f56c6c);
  color: var(--el-color-danger, #f56c6c);
}

.trace-rows {
  margin-top: 10px;
  padding: 10px 12px;
  border: 1px solid var(--border, rgba(127, 127, 127, 0.22));
  border-radius: 12px;
  background: var(--panel, transparent);
}
.trace-rows-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 8px;
}
.trace-rows-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--muted, #6b7280);
}
.trace-rows-hint {
  font-size: 11px;
  color: var(--muted, #6b7280);
}
.trace-rows-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.trace-row-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  padding: 4px 10px;
  border: 1px solid var(--border, rgba(127, 127, 127, 0.25));
  border-radius: 999px;
  background: transparent;
  color: inherit;
  font-size: 12px;
  line-height: 1.45;
  cursor: pointer;
  transition: border-color 0.16s ease, background 0.16s ease, transform 0.16s ease;
}
.trace-row-chip:hover {
  border-color: var(--el-color-primary, #409eff);
  background: var(--el-color-primary-light-9, rgba(64, 158, 255, 0.08));
  transform: translateY(-1px);
}
.trace-row-name {
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 180px;
}
.trace-row-metrics {
  color: var(--muted, #6b7280);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
</style>
