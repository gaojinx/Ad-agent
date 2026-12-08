<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'

import { ArrowDown, Connection, CopyDocument, Loading, RefreshRight, VideoPlay } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import { FALLBACK_EXAMPLES } from '@/constants/examples'
import type { ChatMessage } from '@/stores/chat'

import AnomalyList from './AnomalyList.vue'
import ReportMarkdown from './ReportMarkdown.vue'
import ResultGrid from './ResultGrid.vue'
import SqlBlock from './SqlBlock.vue'
import TraceTimeline from './TraceTimeline.vue'

const props = defineProps<{ message: ChatMessage }>()
const emit = defineEmits<{ (event: 'retry'): void; (event: 'ask', question: string): void }>()

const PIPELINE_STEPS = [
  '意图判定',
  '元信息检索',
  'SQL 生成',
  '安全校验',
  '只读执行',
  '结果校验',
  '日报生成',
]

const NODE_LABELS: Record<string, string> = {
  intent: '意图判定',
  retrieve_meta: '元信息检索',
  gen_sql: 'SQL 生成',
  validate_sql: '安全校验',
  execute_sql: '只读执行',
  check_result: '结果校验',
  gen_report: '日报生成',
  trace_log: '追踪记录',
  reject: '安全拦截',
}

/** SSE 已返回的节点进度；为空时回退到占位动画 */
const progressSteps = computed(() =>
  (props.message.progress ?? []).map((event) => ({
    node: event.node,
    label: NODE_LABELS[event.node] ?? event.node,
    failed: event.status === 'failed',
    duration: Math.round(event.duration_ms ?? 0),
  })),
)

const view = computed(() => props.message.response)
const intent = computed(() => view.value?.intent ?? 'in_scope')
const intentReason = computed(() => view.value?.intent_reason ?? '我目前只处理短视频投放数据的取数与诊断。')
const validateMsg = computed(() => view.value?.validate_msg ?? '')
const latencyMs = computed(() => view.value?.latency_ms ?? 0)
const retryCount = computed(() => view.value?.retry_count ?? 0)
const requestId = computed(() => view.value?.request_id ?? '')
const sql = computed(() => view.value?.sql ?? '')
const sqlValid = computed(() => view.value?.sql_valid ?? false)
const report = computed(() => view.value?.report ?? '')
const rows = computed(() => view.value?.rows ?? [])
const columns = computed(() => view.value?.columns ?? [])
const columnMeta = computed(() => view.value?.column_meta ?? [])
const anomalies = computed(() => view.value?.anomalies ?? [])
const trace = computed(() => view.value?.trace ?? [])
const rowCount = computed(() => view.value?.row_count ?? rows.value.length)
const truncated = computed(() => view.value?.truncated ?? false)
const filename = computed(() => `ad-agent-${requestId.value || 'query'}`)

async function copyRequestId(): Promise<void> {
  if (!requestId.value) return
  try {
    await navigator.clipboard.writeText(requestId.value)
    ElMessage.success('追踪码已复制')
  } catch {
    ElMessage.error('复制失败，请手动复制')
  }
}

const speaking = ref(false)
const feedback = ref<'up' | 'down' | null>(null)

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

function setFeedback(value: 'up' | 'down'): void {
  feedback.value = feedback.value === value ? null : value
  if (feedback.value) ElMessage.success('感谢反馈')
}

onBeforeUnmount(() => {
  if (typeof window.speechSynthesis !== 'undefined') window.speechSynthesis.cancel()
})

const suggestions = FALLBACK_EXAMPLES.slice(0, 3)

const showSql = ref(false)
const showTrace = ref(false)

const intentLabel = computed(() => {
  if (intent.value === 'unsafe') return '安全拦截'
  if (intent.value === 'out_of_scope') return '超出范围'
  return '投放数据查询'
})
</script>

<template>
  <article class="answer-card" :class="{ pending: message.status === 'pending', failed: message.status === 'error' }">
    <template v-if="message.status === 'pending'">
      <div class="pending-head">
        <el-icon class="is-loading"><Loading /></el-icon>
        <span>Agent 正在分析问题…</span>
      </div>
      <ul class="pipeline">
        <template v-if="progressSteps.length">
          <li
            v-for="step in progressSteps"
            :key="step.node"
            :class="step.failed ? 'failed' : 'done'"
          >
            {{ step.label }}<span v-if="step.duration"> · {{ step.duration }}ms</span>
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
        <span class="head-meta">
          {{ intentLabel }} · {{ latencyMs }} ms<template v-if="retryCount > 0"> · 自动重试 {{ retryCount }} 次</template>
        </span>
      </div>

      <template v-if="intent === 'unsafe'">
        <div class="callout danger">
          <strong>查询已被安全策略拦截</strong>
          <p>{{ validateMsg || '检测到危险 SQL 操作，已拦截且未执行。' }}</p>
        </div>
        <SqlBlock v-if="sql" :sql="sql" invalid class="blocked-sql" />
        <p class="muted scope-note">安全策略：仅允许单条 SELECT；表白名单 ad_plan / ad_creative / ad_stat / ad_metric_meta。</p>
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
        <div v-if="!sqlValid" class="callout danger">
          <strong>{{ validateMsg || 'SQL 校验未通过' }}</strong>
        </div>

        <ReportMarkdown v-if="report" :markdown="report" />

        <AnomalyList :anomalies="anomalies" />

        <ResultGrid :columns="columns" :column-meta="columnMeta" :rows="rows" :filename="filename" />

        <div v-if="sql || trace.length" class="detail-links">
          <button v-if="sql" class="detail-link" :class="{ open: showSql }" type="button" @click="showSql = !showSql">
            <span>SQL 与执行信息</span>
            <el-icon :size="13"><ArrowDown /></el-icon>
          </button>
          <button v-if="trace.length" class="detail-link" :class="{ open: showTrace }" type="button" @click="showTrace = !showTrace">
            <span>执行过程（{{ trace.length }} 步）</span>
            <el-icon :size="13"><ArrowDown /></el-icon>
          </button>
        </div>
        <div v-if="sql && showSql" class="detail-panel">
          <SqlBlock :sql="sql" :invalid="!sqlValid" />
          <div class="exec-meta">
            <span>结果行数：{{ rowCount }}</span>
            <span v-if="truncated">结果已按 LIMIT 截断</span>
            <span>自动重试：{{ retryCount }} 次</span>
            <span>请求 ID：{{ requestId }}</span>
          </div>
        </div>
        <div v-if="trace.length && showTrace" class="detail-panel">
          <TraceTimeline :steps="trace" />
        </div>

        <div class="answer-toolbar">
          <el-tooltip content="复制报告" placement="top" :show-after="150" :hide-after="0">
            <el-button text class="tool-btn" @click="copyReport">
              <el-icon :size="15"><CopyDocument /></el-icon>
            </el-button>
          </el-tooltip>
          <el-tooltip content="重新生成" placement="top" :show-after="150" :hide-after="0">
            <el-button text class="tool-btn" @click="emit('retry')">
              <el-icon :size="15"><RefreshRight /></el-icon>
            </el-button>
          </el-tooltip>
          <el-tooltip
            v-if="requestId"
            :content="`追踪码 ${requestId}（点击复制）`"
            placement="top"
            :show-after="150"
            :hide-after="0"
          >
            <el-button text class="tool-btn" @click="copyRequestId">
              <el-icon :size="15"><Connection /></el-icon>
            </el-button>
          </el-tooltip>
          <el-tooltip :content="speaking ? '停止朗读' : '朗读报告'" placement="top" :show-after="150" :hide-after="0">
            <el-button text class="tool-btn" @click="toggleSpeak">
              <el-icon v-if="speaking" :size="15" class="is-loading"><Loading /></el-icon>
              <el-icon v-else :size="15"><VideoPlay /></el-icon>
            </el-button>
          </el-tooltip>
          <el-tooltip content="有用" placement="top" :show-after="150" :hide-after="0">
            <el-button text class="tool-btn" :class="{ active: feedback === 'up' }" @click="setFeedback('up')">
              <svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor" aria-hidden="true">
                <path d="M1 21h4V9H1v12zm22-11c0-1.1-.9-2-2-2h-6.31l.95-4.57.03-.32c0-.41-.17-.79-.44-1.06L14.17 1 7.59 7.59C7.22 7.95 7 8.45 7 9v10c0 1.1.9 2 2 2h9c.83 0 1.54-.5 1.84-1.22l3.02-7.05c.09-.23.14-.47.14-.73v-2z" />
              </svg>
            </el-button>
          </el-tooltip>
          <el-tooltip content="没用" placement="top" :show-after="150" :hide-after="0">
            <el-button text class="tool-btn" :class="{ active: feedback === 'down' }" @click="setFeedback('down')">
              <svg class="thumb-down" viewBox="0 0 24 24" width="15" height="15" fill="currentColor" aria-hidden="true">
                <path d="M1 21h4V9H1v12zm22-11c0-1.1-.9-2-2-2h-6.31l.95-4.57.03-.32c0-.41-.17-.79-.44-1.06L14.17 1 7.59 7.59C7.22 7.95 7 8.45 7 9v10c0 1.1.9 2 2 2h9c.83 0 1.54-.5 1.84-1.22l3.02-7.05c.09-.23.14-.47.14-.73v-2z" />
              </svg>
            </el-button>
          </el-tooltip>
        </div>
      </template>
    </template>
  </article>
</template>
