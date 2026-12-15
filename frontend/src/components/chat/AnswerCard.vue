<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import { ChatLineSquare, CopyDocument, RefreshRight, Search, SwitchButton } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { submitFeedback } from '@/api/chat'
import { useChatStore } from '@/stores/chat'
import { useSkillsStore } from '@/stores/skills'
import type { ChatMessage } from '@/stores/chat'
import { suggestFilename } from '@/utils/exportFile'

import AnomalyList from './AnomalyList.vue'
import PeriodChanges from './PeriodChanges.vue'
import ReasoningBlock from './ReasoningBlock.vue'
import ResultGrid from './ResultGrid.vue'
import StreamMarkdown from './StreamMarkdown.vue'
import ThinkingProcess from './ThinkingProcess.vue'
import ToolCallList from './ToolCallList.vue'

const props = defineProps<{ message: ChatMessage }>()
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
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success('报告已复制')
  } catch {
    ElMessage.error('复制失败，请手动复制')
  }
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

/** 反馈随消息持久化；点踩时可选填原因，便于后续优化问题模板 */
async function setFeedback(value: 'up' | 'down'): Promise<void> {
  const current = props.message.feedback ?? null
  if (current === value) {
    chatStore.setMessageFeedback(props.message.id, null)
    return
  }
  if (value === 'down') {
    let reason = ''
    try {
      const { value: input } = await ElMessageBox.prompt(
        '哪里不满意？补充一句，方便我们下次答得更准（选填）',
        '反馈原因',
        {
          confirmButtonText: '提交',
          cancelButtonText: '取消',
          inputPlaceholder: '选填，直接提交也可以',
        },
      )
      reason = input?.trim() ?? ''
    } catch {
      return // 取消弹窗视为放弃本次反馈
    }
    chatStore.setMessageFeedback(props.message.id, 'down', reason || undefined)
    submitFeedback({
      request_id: requestId.value,
      question: props.message.question || props.message.text,
      report: report.value,
      rating: 'bad',
      reason,
    })
    ElMessage.success('感谢反馈，会用来改进回答')
    return
  }
  chatStore.setMessageFeedback(props.message.id, 'up')
  submitFeedback({
    request_id: requestId.value,
    question: props.message.question || props.message.text,
    report: report.value,
    rating: 'good',
  })
  ElMessage.success('感谢反馈')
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

      <!-- 流式阶段：思考实时展开，正文边到边渲染 -->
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
          v-if="view?.mcp_server"
          class="range-chip mcp-chip"
          :title="`通过 MCP 外部工具 ${view.mcp_server} / ${view.mcp_tool} 取数`"
        >外部工具 · {{ view.mcp_server }}</span>
        <span v-if="skillLabel" class="skill-chip">技能 · {{ skillLabel }}</span>
        <span v-if="skillInfo?.auto" class="skill-chip auto">自动学习</span>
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

      <div v-if="webNotice" class="web-notice" :class="webNoticeTone">
        <el-icon><Search /></el-icon>
        <span>{{ webNotice }}</span>
        <a
          v-if="view?.web_lookup?.ok && view?.web_lookup?.urls?.length"
          class="web-notice-link"
          :href="view.web_lookup.urls[0]"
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

        <AnomalyList
          v-if="anomalies.length || (sqlValid && view?.sql)"
          :anomalies="anomalies"
          @drill="emit('drill', $event)"
        />

        <p v-if="truncated" class="truncated-note">
          结果已按最大行数截断，仅展示前 {{ rows.length }} 行；完整数据请缩小时间范围或加过滤条件。
        </p>

        <ResultGrid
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
          @drill="emit('drill', $event)"
        />

        <div v-if="execMeta.length" class="exec-meta">
          <span v-for="item in execMeta" :key="item.label">{{ item.label }} {{ item.value }}</span>
        </div>
        </div>
      </template>

      <div v-if="showFollowUp" class="follow-up">
        <p v-if="showFollowUpPrompt" class="follow-up-question">{{ followUp }}</p>
        <div v-if="suggestions.length" class="suggest">
          <span class="muted">试试这样问：</span>
          <el-tag
            v-for="item in suggestions"
            :key="item.question"
            size="small"
            effect="plain"
            class="suggest-tag"
            @click="emit('ask', item.question)"
          >
            {{ item.label }}
          </el-tag>
        </div>
      </div>

      <div class="answer-toolbar">
        <el-tooltip content="复制报告" placement="top" :show-after="150" :hide-after="0">
          <el-button text class="tool-btn" aria-label="复制报告" @click="copyReport">
            <el-icon :size="15"><CopyDocument /></el-icon>
          </el-button>
        </el-tooltip>
        <el-tooltip content="重新生成" placement="top" :show-after="150" :hide-after="0">
          <el-button text class="tool-btn" aria-label="重新生成" @click="emit('retry')">
            <el-icon :size="15"><RefreshRight /></el-icon>
          </el-button>
        </el-tooltip>
        <el-tooltip content="引用这条问答继续追问" placement="top" :show-after="150" :hide-after="0">
          <el-button text class="tool-btn" aria-label="引用这条问答" @click="quoteAnswer">
            <el-icon :size="15"><ChatLineSquare /></el-icon>
          </el-button>
        </el-tooltip>
        <el-tooltip content="有用" placement="top" :show-after="150" :hide-after="0">
          <el-button text class="tool-btn" :class="{ active: message.feedback === 'up' }" aria-label="回答有用" @click="setFeedback('up')">
            <svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor" aria-hidden="true">
              <path d="M1 21h4V9H1v12zm22-11c0-1.1-.9-2-2-2h-6.31l.95-4.57.03-.32c0-.41-.17-.79-.44-1.06L14.17 1 7.59 7.59C7.22 7.95 7 8.45 7 9v10c0 1.1.9 2 2 2h9c.83 0 1.54-.5 1.84-1.22l3.02-7.05c.09-.23.14-.47.14-.73v-2z" />
            </svg>
          </el-button>
        </el-tooltip>
        <el-tooltip
          :content="message.feedback === 'down' && message.feedbackReason ? `已记录：${message.feedbackReason}` : '没用'"
          placement="top"
          :show-after="150"
          :hide-after="0"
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
          :show-after="150"
          :hide-after="0"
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
        :show-after="150"
        :hide-after="0"
      >
        <button type="button" class="trace-code" @click="copyRequestId">
          追踪码 {{ shortRequestId }}
        </button>
      </el-tooltip>
    </div>
  </article>
</template>
