<script setup lang="ts">
import type { Anomaly } from '@/api/types'

defineProps<{ anomalies: Anomaly[] }>()
const emit = defineEmits<{ (event: 'drill', question: string): void }>()

const CHANNEL_LABELS: Record<string, string> = {
  douyin: '抖音',
  kuaishou: '快手',
  xiaohongshu: '小红书',
}

function objectLabel(value: string): string {
  return CHANNEL_LABELS[value] ?? value
}

/** 后端未带 unit 时按指标名兜底，避免追问里出现没有单位的金额 */
const CURRENCY_METRICS = new Set(['cost', 'cpl', 'cpa', 'cpc', 'cpm', 'spend', 'revenue', 'gmv', 'amount'])

function resolveUnit(item: Anomaly): string | undefined {
  if (item.unit) return item.unit
  return CURRENCY_METRICS.has(item.metric) ? '元' : undefined
}

function formatValue(value: number, unit?: string): string {
  const rounded = Number(value).toLocaleString('zh-CN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
  if (!unit) return rounded
  // 百分比指标在库里存小数（0.008），展示时换算成 0.80%
  if (unit === '%') return `${(Number(value) * 100).toFixed(2)}%`
  return `${rounded}${unit}`
}

/** 点击异常项生成追问：异常更关心成因、修复建议与后续决策 */
function followupQuestion(item: Anomaly): string {
  const label = item.metric_label || item.metric
  const object = objectLabel(item.object)
  const unit = resolveUnit(item)
  const value = formatValue(item.value, unit)
  const threshold = formatValue(item.threshold, unit)
  const facts: string[] = []
  if (item.ratio) facts.push(`${item.ratio.toFixed(1)}x`)
  if (item.date) facts.push(item.date)
  const tail = facts.length ? `（${facts.join('，')}）` : ''
  if (item.kind === 'consistency') {
    return `「${object}」的${label}口径异常：${value} / 阈值 ${threshold}${tail}，请核对口径差异，并给出修复建议和后续处理决策`
  }
  return `「${object}」的${label}为 ${value}，超过阈值 ${threshold}${tail}，请分析原因，并给出具体的修复建议和投放决策`
}
</script>

<template>
  <section class="anomaly-block">
    <div class="section-title">
      异常提醒
      <el-tag v-if="anomalies.length" type="danger" size="small" effect="light">{{ anomalies.length }}</el-tag>
    </div>

    <p v-if="!anomalies.length" class="muted">未发现指标异常</p>

    <div v-else class="anomaly-list">
      <div
        v-for="(item, index) in anomalies"
        :key="`${item.metric}-${item.object}-${index}`"
        class="anomaly-item"
        role="button"
        tabindex="0"
        title="点击生成异常追问（填入输入框，可修改后发送）"
        @click="emit('drill', followupQuestion(item))"
        @keydown.enter.prevent="emit('drill', followupQuestion(item))"
      >
        <el-tag
          v-if="item.kind === 'consistency'"
          type="info"
          size="small"
          effect="dark"
        >
          口径
        </el-tag>
        <el-tag v-else :type="item.level === 'high' ? 'danger' : 'warning'" size="small" effect="dark">
          {{ item.level === 'high' ? '高' : '低' }}
        </el-tag>
        <span class="anomaly-object">{{ objectLabel(item.object) }}</span>
        <span class="anomaly-metric">{{ item.metric_label || item.metric }}</span>
        <span class="anomaly-value">
          {{ formatValue(item.value, item.unit) }}
          <span class="muted">/ 阈值 {{ formatValue(item.threshold, item.unit) }}</span>
        </span>
        <span v-if="item.ratio" class="anomaly-ratio">{{ item.ratio.toFixed(1) }}x</span>
        <span v-if="item.date" class="muted anomaly-date">{{ item.date }}</span>
      </div>
    </div>

    <p v-if="anomalies.length" class="anomaly-hint muted">点击异常项生成追问问修复建议，可修改后发送</p>
  </section>
</template>

<style scoped>
.anomaly-hint {
  margin: 6px 0 0;
  font-size: 12px;
}
</style>
