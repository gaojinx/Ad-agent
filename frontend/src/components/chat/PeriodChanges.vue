<script setup lang="ts">
import { computed } from 'vue'

import type { PeriodChange } from '@/api/types'
import { fieldLabel } from '@/constants/fieldLabels'

const props = defineProps<{ items: PeriodChange[] }>()

/** 指标单位与"涨为好"的业务语义，缺失时按数量处理 */
const METRIC_META: Record<string, { unit: 'currency' | 'percent' | 'number'; goodWhen: 'up' | 'down' }> = {
  cost: { unit: 'currency', goodWhen: 'down' },
  revenue: { unit: 'currency', goodWhen: 'up' },
  cpl: { unit: 'currency', goodWhen: 'down' },
  cpm: { unit: 'currency', goodWhen: 'down' },
  leads: { unit: 'number', goodWhen: 'up' },
  click: { unit: 'number', goodWhen: 'up' },
  impression: { unit: 'number', goodWhen: 'up' },
  conversion: { unit: 'number', goodWhen: 'up' },
  ctr: { unit: 'percent', goodWhen: 'up' },
  cvr: { unit: 'percent', goodWhen: 'up' },
  roi: { unit: 'number', goodWhen: 'up' },
}

const rows = computed(() =>
  props.items.slice(0, 8).map((item) => {
    const meta = METRIC_META[item.metric] ?? { unit: 'number' as const, goodWhen: 'up' as const }
    const rising = item.change >= 0
    return {
      key: `${item.metric}-${item.object}`,
      object: item.object,
      metric: item.metric_name || item.metric_label || fieldLabel(item.metric),
      current: formatValue(item.current, item.unit, meta.unit),
      previous: formatValue(item.previous, item.unit, meta.unit),
      change: `${rising ? '+' : '−'}${Math.abs(item.change * 100).toFixed(1)}%`,
      tone: (meta.goodWhen === 'up') === rising ? 'good' : 'bad',
      rising,
    }
  }),
)

function formatValue(value: number, unit: string | undefined, fallback: 'currency' | 'percent' | 'number'): string {
  if (unit === '%') return `${(value * 100).toFixed(2)}%`
  if (fallback === 'currency') {
    return `¥${value.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
  }
  if (fallback === 'percent') return `${(value * 100).toFixed(2)}%`
  if (fallback === 'number' && Number.isInteger(value)) return value.toLocaleString('zh-CN')
  return value.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}
</script>

<template>
  <section class="period-block">
    <div class="section-title">
      环比变化
      <el-tag size="small" effect="plain">对比上一个等长周期</el-tag>
    </div>

    <div class="period-list">
      <div v-for="row in rows" :key="row.key" class="period-item">
        <span class="period-object" :title="row.object">{{ row.object }}</span>
        <span class="period-metric">{{ row.metric }}</span>
        <span class="period-values">
          <strong>{{ row.current }}</strong>
          <span class="muted">上期 {{ row.previous }}</span>
        </span>
        <span class="period-change" :class="row.tone">
          <span class="period-arrow">{{ row.rising ? '▲' : '▼' }}</span>
          {{ row.change }}
        </span>
      </div>
    </div>

    <p v-if="items.length > rows.length" class="period-more muted">
      另有 {{ items.length - rows.length }} 项变化未展示，详见上方报告
    </p>
  </section>
</template>

<style scoped>
.period-block {
  margin-top: 18px;
}

.period-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.period-item {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 9px 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--app-bg);
  font-size: 13px;
}

.period-object {
  font-weight: 600;
  max-width: 220px;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.period-metric {
  color: var(--muted);
}

.period-values {
  display: inline-flex;
  align-items: baseline;
  gap: 8px;
  margin-left: auto;
  font-variant-numeric: tabular-nums;
}

.period-values .muted {
  font-size: 12px;
}

.period-change {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  min-width: 74px;
  justify-content: flex-end;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.period-change.good {
  color: var(--success);
}

.period-change.bad {
  color: var(--danger);
}

.period-arrow {
  font-size: 10px;
}

.period-more {
  margin: 8px 2px 0;
  font-size: 12px;
}
</style>
