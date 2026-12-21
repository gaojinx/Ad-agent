<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import type { Anomaly } from '@/api/types'

const props = defineProps<{ anomalies: Anomaly[] }>()
const emit = defineEmits<{ (event: 'drill', question: string): void }>()

/** 列表最多露出 10 条；超出的靠框内滚动，避免上百条异常把回答撑得极长 */
const VISIBLE_LIMIT = 10
const listRef = ref<HTMLElement | null>(null)
/** null 表示不限制（10 条以内按内容自然铺开） */
const limitHeight = ref<number | null>(null)

function syncLimitHeight(): void {
  const element = listRef.value
  if (!element) return
  const items = Array.from(element.querySelectorAll<HTMLElement>('.anomaly-item'))
  if (items.length <= VISIBLE_LIMIT) {
    limitHeight.value = null
    return
  }
  // 用第 1 条到第 10 条的实测高度做上限，长名称换行时也能刚好露出 10 条
  const first = items[0].getBoundingClientRect()
  const last = items[VISIBLE_LIMIT - 1].getBoundingClientRect()
  limitHeight.value = Math.ceil(last.bottom - first.top)
}

let observer: ResizeObserver | null = null

onMounted(() => {
  void nextTick(syncLimitHeight)
  const element = listRef.value
  if (element && typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(() => syncLimitHeight())
    observer.observe(element)
  }
})

onBeforeUnmount(() => {
  observer?.disconnect()
  observer = null
})

watch(
  () => props.anomalies.length,
  () => void nextTick(syncLimitHeight),
)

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
  // CTR/CVR/ROI 等“低于阈值”类异常不能一律写“超过阈值”
  const lower = item.threshold_op === 'lt' || (!item.threshold_op && item.level === 'low')
  const relation = lower ? '低于' : '超过'
  return `「${object}」的${label}为 ${value}，${relation}阈值 ${threshold}${tail}，请分析原因，并给出具体的修复建议和投放决策`
}
</script>

<template>
  <section class="anomaly-block">
    <div class="section-title">
      异常提醒
      <el-tag v-if="anomalies.length" type="danger" size="small" effect="light">{{ anomalies.length }}</el-tag>
    </div>

    <p v-if="!anomalies.length" class="muted">未发现指标异常</p>

    <div
      v-else
      ref="listRef"
      class="anomaly-list"
      :class="{ scrollable: limitHeight !== null }"
      :style="limitHeight !== null ? { maxHeight: `${limitHeight}px` } : undefined"
    >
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

    <p v-if="anomalies.length" class="anomaly-hint muted">点击异常项生成追问</p>
  </section>
</template>

<style scoped>
.anomaly-hint {
  margin: 6px 0 0;
  font-size: 12px;
}

/* 超出 10 条时由脚本按实测高度限制，超出部分在框内滚动 */
.anomaly-list.scrollable {
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-right: 10px;
}

/* 滚动条：上下箭头 + 胶囊滑块（不用 scrollbar-width，否则自定义样式会失效） */
.anomaly-list.scrollable::-webkit-scrollbar {
  width: 12px;
}

.anomaly-list.scrollable::-webkit-scrollbar-track {
  background: transparent;
}

.anomaly-list.scrollable::-webkit-scrollbar-thumb {
  border: 3px solid transparent;
  border-radius: 999px;
  background: color-mix(in srgb, var(--muted) 60%, transparent);
  background-clip: padding-box;
}

.anomaly-list.scrollable::-webkit-scrollbar-thumb:hover {
  background: color-mix(in srgb, var(--muted) 85%, transparent);
  background-clip: padding-box;
}

.anomaly-list.scrollable::-webkit-scrollbar-button:single-button {
  display: block;
  height: 13px;
  background-color: transparent;
  background-repeat: no-repeat;
  background-position: center;
  background-size: 9px 6px;
}

.anomaly-list.scrollable::-webkit-scrollbar-button:single-button:vertical:decrement {
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='9' height='6' viewBox='0 0 9 6'%3E%3Cpath d='M4.5 0.5 9 6H0z' fill='%238b949e'/%3E%3C/svg%3E");
}

.anomaly-list.scrollable::-webkit-scrollbar-button:single-button:vertical:increment {
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='9' height='6' viewBox='0 0 9 6'%3E%3Cpath d='M0 0h9L4.5 5.5z' fill='%238b949e'/%3E%3C/svg%3E");
}

.anomaly-list.scrollable::-webkit-scrollbar-button:single-button:vertical:decrement:hover,
.anomaly-list.scrollable::-webkit-scrollbar-button:single-button:vertical:increment:hover {
  background-color: color-mix(in srgb, var(--muted) 16%, transparent);
}
</style>
