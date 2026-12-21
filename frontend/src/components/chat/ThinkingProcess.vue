<script setup lang="ts">
import { computed, ref, watch } from 'vue'

export interface ThinkingStepView {
  key: string
  label: string
  status: 'success' | 'failed' | 'skipped' | 'running'
  duration?: string
  summary?: string
}

const props = withDefaults(
  defineProps<{
    steps: ThinkingStepView[]
    pending?: boolean
    elapsed?: number
    totalText?: string
    stoppable?: boolean
  }>(),
  { pending: false, elapsed: 0, totalText: '', stoppable: false },
)

const emit = defineEmits<{
  (event: 'stop'): void
}>()

const expanded = ref(false)

/** pending 时最后一步仍在进行；没有 SSE 事件时先展示一个占位步骤 */
const viewSteps = computed<ThinkingStepView[]>(() => {
  if (!props.pending) return props.steps
  if (!props.steps.length) {
    return [{ key: 'bootstrap', label: '理解问题', status: 'running' }]
  }
  const last = props.steps.length - 1
  return props.steps.map((step, index) =>
    index === last && step.status !== 'failed' ? { ...step, status: 'running' } : step,
  )
})

const current = computed(() => viewSteps.value[viewSteps.value.length - 1])
const canExpand = computed(() => props.pending || viewSteps.value.length > 1)
const hasFailure = computed(() => viewSteps.value.some((step) => step.status === 'failed'))

/** pending 时显示正在执行的具体动作，而不是“第 N 步” */
const PENDING_ACTIONS: Record<string, string> = {
  understand: '理解问题',
  clarify: '请求澄清',
  intent: '判断意图',
  retrieve_meta: '查找数据',
  gen_sql: '生成查询',
  validate_sql: '检查查询安全',
  execute_sql: '读取数据',
  check_result: '核对结果',
  gen_report: '生成结论',
  answer_attachment: '解读附件',
  vision_recheck: '重新识别画面',
  general_answer: '组织回答',
  config_answer: '读取项目配置',
  mcp_answer: '调用外部工具',
  action: '执行操作',
  trace_log: '整理结果',
  reject: '处理请求',
}
const currentAction = computed(() => {
  const step = current.value
  if (!step) return '理解问题'
  if (step.status === 'failed') return step.label || '处理失败'
  return PENDING_ACTIONS[step.key.split('-')[0]] ?? step.label ?? '理解问题'
})
const progressText = computed(() =>
  props.pending ? `正在${currentAction.value}` : `${props.steps.length} 步`,
)
const metaText = computed(() =>
  !props.pending && props.totalText ? `${progressText.value} · ${props.totalText}` : progressText.value,
)
const title = computed(() => (props.pending ? '正在思考' : '已完成思考'))

watch(hasFailure, (failed) => {
  if (failed) expanded.value = true
})

function toggle(): void {
  if (!canExpand.value) return
  expanded.value = !expanded.value
}

function statusLabel(status: ThinkingStepView['status']): string {
  if (status === 'failed') return '失败'
  if (status === 'skipped') return '跳过'
  if (status === 'running') return '处理中'
  return '完成'
}

/** 后端 summary 有时是 attachment / llm 这类内部标记，展开时不直接暴露 */
function visibleSummary(summary?: string): string {
  const text = (summary || '').trim()
  if (!text) return ''
  if (/^[a-z][a-z0-9_]{0,24}$/i.test(text)) return ''
  return text
}
</script>

<template>
  <section
    class="thinking-process"
    :class="{ pending, expanded, failed: hasFailure }"
    :aria-label="pending ? 'AI 思考过程' : 'AI 思考过程，已完成'"
  >
    <div
      class="thinking-process-head"
      :class="{ clickable: canExpand }"
      role="button"
      :tabindex="canExpand ? 0 : -1"
      :aria-expanded="canExpand ? expanded : undefined"
      @click="toggle"
      @keydown.enter.prevent="toggle"
      @keydown.space.prevent="toggle"
    >
      <span class="thinking-glyph" aria-hidden="true">
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
          <path d="M12 5a3 3 0 1 0-5.997.125 4 4 0 0 0-2.526 5.77 4 4 0 0 0 .556 6.588A4 4 0 1 0 12 18Z" />
          <path d="M12 5a3 3 0 1 1 5.997.125 4 4 0 0 1 2.526 5.77 4 4 0 0 1-.556 6.588A4 4 0 1 1 12 18Z" />
          <path d="M12 5v13" />
        </svg>
      </span>

      <span class="thinking-title">{{ title }}</span>
      <span v-if="pending" class="thinking-dots" aria-hidden="true"><i /><i /><i /></span>
      <span class="thinking-meta">{{ metaText }}</span>
      <span class="thinking-spacer" />
      <span v-if="pending" class="thinking-elapsed">{{ elapsed }}s</span>
      <button
        v-if="pending && stoppable"
        type="button"
        class="thinking-stop"
        @click.stop="emit('stop')"
      >
        停止
      </button>
      <span v-if="canExpand" class="thinking-toggle">
        {{ expanded ? '收起过程' : '展开全部过程' }}
        <svg class="thinking-chevron" viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
          <path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </span>
    </div>

    <TransitionGroup v-if="expanded" name="thought-step" tag="div" class="thinking-steps">
      <div
        v-for="(step, index) in viewSteps"
        :key="step.key"
        class="thinking-step"
        :class="step.status"
        :style="{ animationDelay: `${index * 38}ms` }"
      >
        <span class="thinking-step-rail" aria-hidden="true">
          <span class="thinking-step-mark">
            <svg v-if="step.status === 'success'" viewBox="0 0 16 16" width="11" height="11">
              <path d="M3.2 8.3l3.1 3.1 6.5-6.6" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
            <svg v-else-if="step.status === 'failed'" viewBox="0 0 16 16" width="10" height="10">
              <path d="M4.2 4.2l7.6 7.6M11.8 4.2l-7.6 7.6" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" />
            </svg>
            <span v-else-if="step.status === 'skipped'" class="thinking-step-skip">–</span>
            <span v-else class="thinking-step-spinner" />
          </span>
          <span v-if="index < viewSteps.length - 1" class="thinking-step-line" />
        </span>

        <div class="thinking-step-body">
          <div class="thinking-step-row">
            <span class="thinking-step-label">{{ step.label }}</span>
            <span class="thinking-step-state">{{ statusLabel(step.status) }}</span>
            <span v-if="step.duration" class="thinking-step-duration">{{ step.duration }}</span>
          </div>
          <p v-if="visibleSummary(step.summary)" class="thinking-step-summary">{{ visibleSummary(step.summary) }}</p>
        </div>
      </div>
    </TransitionGroup>
  </section>
</template>
