<script setup lang="ts">
import type { Anomaly } from '@/api/types'

defineProps<{ anomalies: Anomaly[] }>()
const emit = defineEmits<{ (event: 'ask', question: string): void }>()

const CHANNEL_LABELS: Record<string, string> = {
  douyin: '抖音',
  kuaishou: '快手',
  xiaohongshu: '小红书',
}

function objectLabel(value: string): string {
  return CHANNEL_LABELS[value] ?? value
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

/** 点击异常项生成一个追查问题：阈值异常看走势，口径异常核对明细 */
function followupQuestion(item: Anomaly): string {
  const label = item.metric_label || item.metric
  const object = objectLabel(item.object)
  if (item.kind === 'consistency') {
    return `近 7 天「${object}」的${label}明细，帮我核对一下口径`
  }
  return `近 7 天「${object}」的${label}走势怎么样`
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
        title="点击追查该对象的走势"
        @click="emit('ask', followupQuestion(item))"
        @keydown.enter.prevent="emit('ask', followupQuestion(item))"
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
  </section>
</template>
