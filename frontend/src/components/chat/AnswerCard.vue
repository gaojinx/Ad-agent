<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import { CopyDocument, Loading, RefreshRight, VideoPlay } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import { FALLBACK_EXAMPLES } from '@/constants/examples'
import type { ChatMessage } from '@/stores/chat'

import AnomalyList from './AnomalyList.vue'
import ReportMarkdown from './ReportMarkdown.vue'
import ResultGrid from './ResultGrid.vue'

const props = defineProps<{ message: ChatMessage }>()
const emit = defineEmits<{ (event: 'retry'): void; (event: 'ask', question: string): void }>()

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
  trace_log: '整理结果',
  reject: '已拦截',
}

/** SSE 已返回的节点进度；为空时回退到占位动画 */
const progressSteps = computed(() =>
  (props.message.progress ?? []).map((event) => ({
    node: event.node,
    label: NODE_LABELS[event.node] ?? event.node,
    failed: event.status === 'failed',
  })),
)

const SKILL_LABELS: Record<string, string> = {
  anomaly_diagnosis: '异常诊断',
  channel_compare: '渠道对比',
  daily_report: '日报汇报',
}

const view = computed(() => props.message.response)
const skillLabel = computed(() => SKILL_LABELS[view.value?.skill ?? ''] ?? '')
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
const filename = computed(() => `ad-agent-${requestId.value || 'query'}`)

const speaking = ref(false)
const feedback = ref<'up' | 'down' | null>(null)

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

function setFeedback(value: 'up' | 'down'): void {
  feedback.value = feedback.value === value ? null : value
  if (feedback.value) ElMessage.success('感谢反馈')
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
        </div>
      </div>
      <ul class="pipeline">
        <template v-if="progressSteps.length">
          <li
            v-for="step in progressSteps"
            :key="step.node"
            :class="step.failed ? 'failed' : 'done'"
          >
            {{ step.label }}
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
        <span v-if="skillLabel" class="skill-chip">技能 · {{ skillLabel }}</span>
      </div>

      <template v-if="intent === 'unsafe'">
        <div class="callout danger">
          <strong>该请求已被安全策略拦截</strong>
          <p>{{ validateMsg || '检测到危险操作，已拦截且未执行。' }}</p>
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
        <div v-if="!sqlValid" class="callout danger">
          <strong>{{ validateMsg || 'SQL 校验未通过' }}</strong>
        </div>

        <ReportMarkdown v-if="report" :markdown="report" />

        <AnomalyList :anomalies="anomalies" />

        <ResultGrid :columns="columns" :column-meta="columnMeta" :rows="rows" :filename="filename" />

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
