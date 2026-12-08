<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import { ArrowDown, CopyDocument, Loading, RefreshRight, VideoPlay } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { FALLBACK_EXAMPLES } from '@/constants/examples'
import { useChatStore } from '@/stores/chat'
import { useSkillsStore } from '@/stores/skills'
import type { ChatMessage } from '@/stores/chat'

import AnomalyList from './AnomalyList.vue'
import PeriodChanges from './PeriodChanges.vue'
import ReportMarkdown from './ReportMarkdown.vue'
import ResultGrid from './ResultGrid.vue'
import SqlBlock from './SqlBlock.vue'
import TraceTimeline from './TraceTimeline.vue'

const props = defineProps<{ message: ChatMessage }>()
const emit = defineEmits<{
  (event: 'retry'): void
  (event: 'ask', question: string): void
  (event: 'stop'): void
}>()

const PIPELINE_STEPS = [
  '理解问题',
  '查找数据',
  '生成查询',
  '安全检查',
  '读取数据',
  '核对结果',
  '生成结论',
]

const NODE_LABELS: Record<string, string> = {
  intent: '理解问题',
  retrieve_meta: '查找数据',
  gen_sql: '生成查询',
  validate_sql: '安全检查',
  execute_sql: '读取数据',
  check_result: '核对结果',
  gen_report: '生成结论',
  answer_attachment: '解读附件',
  trace_log: '整理结果',
  reject: '已拦截',
}

/** SSE 已返回的节点进度；为空时回退到占位动画 */
const progressSteps = computed(() =>
  (props.message.progress ?? []).map((event, index) => ({
    id: `${event.node}-${index}`,
    node: event.node,
    label: NODE_LABELS[event.node] ?? event.node,
    failed: event.status === 'failed',
    duration: event.duration_ms > 0 ? `${Math.round(event.duration_ms)} ms` : '',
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
const requestId = computed(() => view.value?.request_id ?? '')
const sqlValid = computed(() => view.value?.sql_valid ?? false)
const report = computed(() => view.value?.report ?? '')
const rows = computed(() => view.value?.rows ?? [])
const columns = computed(() => view.value?.columns ?? [])
const columnMeta = computed(() => view.value?.column_meta ?? [])
const anomalies = computed(() => view.value?.anomalies ?? [])
const periodChanges = computed(() => view.value?.period_changes ?? [])
const trace = computed(() => view.value?.trace ?? [])
const filename = computed(() => `ad-agent-${requestId.value || 'query'}`)
const attachmentNames = computed(() => view.value?.attachments ?? [])
const truncated = computed(() => view.value?.truncated ?? false)
/** 时间表达未被识别，已按默认最近 7 天兜底 */
const timeUnmatched = computed(
  () => intent.value === 'in_scope' && view.value?.time_matched === false,
)
const dateRangeText = computed(() => {
  const start = view.value?.date_start ?? ''
  const end = view.value?.date_end ?? ''
  if (!start || !end) return ''
  const short = (value: string) => value.slice(5).replace('-', '/')
  return `${short(start)} ~ ${short(end)}`
})

/** 折叠面板：SQL 与执行链路默认收起，保持答案可读性 */
const showSql = ref(false)
const showTrace = ref(false)

const latencyText = computed(() => {
  const ms = view.value?.latency_ms ?? 0
  if (!ms) return ''
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)} s` : `${Math.round(ms)} ms`
})

const createdText = computed(() => (view.value?.created_at ?? '').replace('T', ' ').slice(0, 19))

const traceTotal = computed(() =>
  trace.value.reduce((sum, step) => sum + (Number(step.duration_ms) || 0), 0),
)

const execMeta = computed(() => {
  const items: { label: string; value: string }[] = []
  if (latencyText.value) items.push({ label: '总耗时', value: latencyText.value })
  if (columns.value.length) items.push({ label: '结果行数', value: `${rows.value.length} 行` })
  if ((view.value?.retry_count ?? 0) > 0) {
    items.push({ label: '重试', value: `${view.value?.retry_count} 次` })
  }
  if (view.value?.model) items.push({ label: '模型', value: view.value.model })
  if (createdText.value) items.push({ label: '生成时间', value: createdText.value })
  return items
})

const speaking = ref(false)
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

function toggleSpeak(): void {
  if (typeof window.speechSynthesis === 'undefined') {
    ElMessage.warning('当前浏览器不支持语音朗读')
    return
  }
  if (speaking.value) {
    window.speechSynthesis.cancel()
    speaking.value = false
    return
  }
  const text = (report.value || intentReason.value).replace(/[#|`>*_-]/g, '').slice(0, 600)
  if (!text) return
  const utterance = new SpeechSynthesisUtterance(text)
  utterance.lang = 'zh-CN'
  utterance.onend = () => {
    speaking.value = false
  }
  utterance.onerror = () => {
    speaking.value = false
  }
  window.speechSynthesis.speak(utterance)
  speaking.value = true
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
        '哪里不满意？（选填，如：数据不对 / 答非所问 / SQL 有误）',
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
    ElMessage.success('感谢反馈，会用来改进回答')
    return
  }
  chatStore.setMessageFeedback(props.message.id, 'up')
  ElMessage.success('感谢反馈')
}

onBeforeUnmount(() => {
  if (typeof window.speechSynthesis !== 'undefined') window.speechSynthesis.cancel()
  window.clearInterval(elapsedTimer)
})

const suggestions = FALLBACK_EXAMPLES.slice(0, 3)

const intentLabel = computed(() => {
  if (intent.value === 'unsafe') return '安全拦截'
  if (intent.value === 'out_of_scope') return '超出范围'
  return '投放数据查询'
})
</script>

<template>
  <article class="answer-card" :class="{ pending: message.status === 'pending', failed: message.status === 'error' }">
    <template v-if="message.status === 'pending'">
      <div class="thinking-state">
        <div class="thinking-row idle">
          <svg class="brain-icon" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M12 5a3 3 0 1 0-5.997.125 4 4 0 0 0-2.526 5.77 4 4 0 0 0 .556 6.588A4 4 0 1 0 12 18Z" />
            <path d="M12 5a3 3 0 1 1 5.997.125 4 4 0 0 1 2.526 5.77 4 4 0 0 1-.556 6.588A4 4 0 1 1 12 18Z" />
            <path d="M12 5v13" />
          </svg>
          <span>正在思考</span>
        </div>
        <div class="thinking-row working">
          <svg class="working-spinner" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" aria-hidden="true">
            <circle cx="12" cy="12" r="9" stroke-dasharray="40 20" />
          </svg>
          <span>工作中 {{ elapsed }} 秒</span>
          <el-button link size="small" class="stop-btn" @click="emit('stop')">停止</el-button>
        </div>
      </div>
      <ul class="pipeline">
        <template v-if="progressSteps.length">
          <li
            v-for="step in progressSteps"
            :key="step.id"
            :class="step.failed ? 'failed' : 'done'"
          >
            {{ step.label }}
            <span v-if="step.duration" class="pipeline-ms">{{ step.duration }}</span>
          </li>
          <li class="running">处理中…</li>
        </template>
        <template v-else>
          <li v-for="(step, index) in PIPELINE_STEPS" :key="step" :style="{ animationDelay: `${index * 120}ms` }">
            {{ step }}
          </li>
        </template>
      </ul>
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
          v-if="dateRangeText"
          class="range-chip"
          :title="`实际统计区间 ${view?.date_start} ~ ${view?.date_end}`"
        >{{ dateRangeText }}</span>
        <span v-if="skillLabel" class="skill-chip">技能 · {{ skillLabel }}</span>
        <span v-if="skillInfo?.auto" class="skill-chip auto">自动学习</span>
      </div>

      <template v-if="intent === 'unsafe'">
        <div class="callout danger">
          <strong>该请求已被安全策略拦截</strong>
          <p>{{ validateMsg || '检测到危险操作，已拦截且未执行。' }}</p>
        </div>
        <div v-if="view?.sql" class="blocked-sql">
          <SqlBlock :sql="view.sql" invalid />
        </div>
      </template>

      <template v-else-if="intent === 'out_of_scope'">
        <div class="callout warning">
          <strong>问题超出投放分析范围</strong>
          <p>{{ intentReason }}</p>
        </div>
        <div class="suggest">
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

        <ReportMarkdown v-if="report" :markdown="report" />

        <PeriodChanges v-if="periodChanges.length" :items="periodChanges" />

        <AnomalyList :anomalies="anomalies" @ask="emit('ask', $event)" />

        <p v-if="truncated" class="truncated-note">
          结果已按最大行数截断，仅展示前 {{ rows.length }} 行；完整数据请缩小时间范围或加过滤条件。
        </p>

        <ResultGrid
          v-if="columns.length || rows.length"
          :columns="columns"
          :column-meta="columnMeta"
          :rows="rows"
          :filename="filename"
          @ask="emit('ask', $event)"
        />

        <div v-if="(view?.sql && sqlValid) || trace.length" class="detail-links">
          <button
            v-if="view?.sql && sqlValid"
            type="button"
            class="detail-link"
            :class="{ open: showSql }"
            @click="showSql = !showSql"
          >
            <el-icon :size="13"><ArrowDown /></el-icon>
            查看 SQL
          </button>
          <div v-if="showSql && view?.sql" class="detail-panel">
            <SqlBlock :sql="view.sql" />
          </div>

          <button
            v-if="trace.length"
            type="button"
            class="detail-link"
            :class="{ open: showTrace }"
            @click="showTrace = !showTrace"
          >
            <el-icon :size="13"><ArrowDown /></el-icon>
            执行链路 · {{ trace.length }} 步 · {{ (traceTotal / 1000).toFixed(2) }} s
          </button>
          <div v-if="showTrace" class="detail-panel">
            <TraceTimeline :steps="trace" />
          </div>
        </div>

        <div v-if="execMeta.length" class="exec-meta">
          <span v-for="item in execMeta" :key="item.label">{{ item.label }} {{ item.value }}</span>
        </div>
      </template>

      <template v-if="intent !== 'in_scope' && trace.length">
        <div class="detail-links">
          <button
            type="button"
            class="detail-link"
            :class="{ open: showTrace }"
            @click="showTrace = !showTrace"
          >
            <el-icon :size="13"><ArrowDown /></el-icon>
            执行链路 · {{ trace.length }} 步
          </button>
          <div v-if="showTrace" class="detail-panel">
            <TraceTimeline :steps="trace" />
          </div>
        </div>
      </template>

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
        <el-tooltip :content="speaking ? '停止朗读' : '朗读报告'" placement="top" :show-after="150" :hide-after="0">
          <el-button text class="tool-btn" aria-label="朗读报告" @click="toggleSpeak">
            <el-icon v-if="speaking" :size="15" class="is-loading"><Loading /></el-icon>
            <el-icon v-else :size="15"><VideoPlay /></el-icon>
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
    </template>
  </article>
</template>
