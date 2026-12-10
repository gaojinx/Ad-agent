<script setup lang="ts">
import type { TraceStep } from '@/api/types'

defineProps<{ steps: TraceStep[] }>()

const NODE_LABELS: Record<string, string> = {
  understand: '问题理解',
  clarify: '请求澄清',
  intent: '意图判定',
  retrieve_meta: '元信息检索',
  gen_sql: 'SQL 生成',
  validate_sql: 'SQL 校验',
  execute_sql: '只读执行',
  check_result: '结果校验',
  gen_report: '报告生成',
  trace_log: '链路落盘',
  reject: '安全拦截',
}

function nodeLabel(node: string): string {
  return NODE_LABELS[node] ?? node
}

function timelineType(step: TraceStep): 'success' | 'danger' | 'info' {
  if (step.status === 'success') return 'success'
  if (step.status === 'failed') return 'danger'
  return 'info'
}

function statusMeta(step: TraceStep): { label: string; type: 'success' | 'danger' | 'info' } {
  if (step.status === 'failed') return { label: '失败', type: 'danger' }
  if (step.status === 'skipped') return { label: '跳过', type: 'info' }
  return { label: '成功', type: 'success' }
}

function durationText(ms: number): string {
  const value = Number(ms) || 0
  return value >= 1000 ? `${(value / 1000).toFixed(2)} s` : `${Math.round(value)} ms`
}
</script>

<template>
  <el-timeline class="trace-timeline">
    <el-timeline-item
      v-for="(step, index) in steps"
      :key="`${step.node}-${index}`"
      :timestamp="durationText(step.duration_ms)"
      placement="top"
      :type="timelineType(step)"
    >
      <div class="trace-row">
        <span class="trace-node">{{ nodeLabel(step.node) }}</span>
        <el-tag size="small" effect="plain">{{ step.node }}</el-tag>
        <el-tag size="small" :type="statusMeta(step).type" effect="light">
          {{ statusMeta(step).label }}
        </el-tag>
        <span v-if="step.tokens" class="muted trace-tokens">
          tokens {{ step.tokens.prompt ?? 0 }} / {{ step.tokens.completion ?? 0 }}
        </span>
      </div>
      <p v-if="step.summary" class="trace-summary">{{ step.summary }}</p>
    </el-timeline-item>
  </el-timeline>
</template>
