<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'

import type {
  ColDef,
  GridApi,
  GridReadyEvent,
  RowDoubleClickedEvent,
  ValueFormatterParams,
} from 'ag-grid-community'
import { AgGridVue } from 'ag-grid-vue3'
import type { EChartsCoreOption } from 'echarts/core'
import { ElMessage } from 'element-plus'

import type { ColumnMeta } from '@/api/types'
import { AG_GRID_LOCALE_CN } from '@/constants/agGridLocale'
import { cellLabel, fieldLabel } from '@/constants/fieldLabels'
import EChart from '@/components/charts/EChart.vue'

const props = defineProps<{
  columns: string[]
  columnMeta: ColumnMeta[]
  rows: Record<string, unknown>[]
  filename: string
}>()
const emit = defineEmits<{ (event: 'ask', question: string): void }>()

const gridApi = shallowRef<GridApi>()

const metaMap = computed(() => new Map(props.columnMeta.map((meta) => [meta.key, meta])))

function formatCell(value: unknown, meta?: ColumnMeta): string {
  if (value === null || value === undefined || value === '') return '-'
  if (meta?.type === 'currency') {
    const num = Number(value)
    if (Number.isNaN(num)) return String(value)
    return `¥${num.toLocaleString('zh-CN', {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    })}`
  }
  if (meta?.type === 'percent') {
    const num = Number(value)
    if (Number.isNaN(num)) return String(value)
    return `${(num * 100).toFixed(meta.precision ?? 2)}%`
  }
  if (meta?.type === 'number') {
    const num = Number(value)
    if (Number.isNaN(num)) return String(value)
    return num.toLocaleString('zh-CN', {
      minimumFractionDigits: meta.precision ?? 0,
      maximumFractionDigits: meta.precision ?? 2,
    })
  }
  return String(value)
}

const columnDefs = computed<ColDef[]>(() =>
  props.columns.map((key) => {
    const meta = metaMap.value.get(key)
    const numeric = meta?.type === 'currency' || meta?.type === 'percent' || meta?.type === 'number'
    return {
      field: key,
      headerName: meta?.label ?? fieldLabel(key),
      minWidth: 120,
      flex: 1,
      resizable: true,
      sortable: true,
      filter: true,
      cellClass: numeric ? 'num-cell' : undefined,
      headerClass: numeric ? 'num-cell' : undefined,
      valueFormatter: (params: ValueFormatterParams) => formatCell(params.value, meta),
    }
  }),
)

const defaultColDef: ColDef = { sortable: true, resizable: true, minWidth: 110 }

const localeText = AG_GRID_LOCALE_CN

const pagination = computed(() => props.rows.length > 50)

const gridHeight = computed(() => Math.min(520, Math.max(220, 48 + props.rows.length * 42)))

function onGridReady(event: GridReadyEvent): void {
  gridApi.value = event.api
}

function exportCsv(): void {
  gridApi.value?.exportDataAsCsv({ fileName: `${props.filename}.csv` })
  ElMessage.success('已导出 CSV')
}

/* ---------- 双击下钻：按行内对象生成追问 ---------- */
const DRILL_KEYS = ['plan_name', 'creative_title', 'title', 'channel', 'plan_id', 'creative_id']

function drillQuestion(row: Record<string, unknown>): string | null {
  for (const key of DRILL_KEYS) {
    const value = row[key]
    if (value === null || value === undefined || value === '') continue
    const name = key === 'channel' ? cellLabel(String(value)) : String(value)
    if (!name) continue
    if (key === 'channel') return `近 7 天${name}渠道的每日消耗和线索成本趋势`
    if (key === 'creative_title' || key === 'title' || key === 'creative_id') {
      return `近 7 天创意「${name}」的每日消耗和线索成本`
    }
    return `近 7 天计划「${name}」的每日消耗和线索成本趋势`
  }
  return null
}

function onRowDoubleClicked(event: RowDoubleClickedEvent): void {
  const data = event.data as Record<string, unknown> | undefined
  if (!data) return
  const question = drillQuestion(data)
  if (question) emit('ask', question)
}

/* ---------- 表格 / 图表切换：单维度 + 数值列且行数适中时可用 ---------- */
type ViewMode = 'table' | 'chart'
const viewMode = ref<ViewMode>('table')

const numericColumns = computed(() =>
  props.columns.filter((key) => {
    const type = metaMap.value.get(key)?.type
    return type === 'currency' || type === 'percent' || type === 'number'
  }),
)

const dimensionColumn = computed(() => {
  for (const key of props.columns) {
    const meta = metaMap.value.get(key)
    if (meta) {
      if (meta.type === 'string' || meta.type === 'date') return key
      continue
    }
    // 无元信息时按首行值类型判断
    const first = props.rows[0]?.[key]
    if (typeof first === 'string') return key
  }
  return ''
})

const chartable = computed(
  () =>
    !!dimensionColumn.value &&
    numericColumns.value.length > 0 &&
    props.rows.length >= 2 &&
    props.rows.length <= 30,
)

const chartMetric = ref('')
const activeChartMetric = computed(() => {
  if (chartMetric.value && numericColumns.value.includes(chartMetric.value)) {
    return chartMetric.value
  }
  return numericColumns.value[0] ?? ''
})

watch([() => props.columns, () => props.rows], () => {
  chartMetric.value = numericColumns.value[0] ?? ''
  if (!chartable.value) viewMode.value = 'table'
})

const chartMetricOptions = computed(() =>
  numericColumns.value.map((key) => ({
    value: key,
    label: metaMap.value.get(key)?.label ?? fieldLabel(key),
  })),
)

const chartOption = computed<EChartsCoreOption | null>(() => {
  if (!chartable.value || !activeChartMetric.value || !dimensionColumn.value) return null
  const meta = metaMap.value.get(activeChartMetric.value)
  const metricLabel = meta?.label ?? fieldLabel(activeChartMetric.value)
  const horizontal = props.rows.length > 8
  const points = props.rows.map((row) => {
    const raw = row[dimensionColumn.value]
    const dim = dimensionColumn.value === 'channel' ? cellLabel(String(raw ?? '')) : String(raw ?? '')
    return {
      name: dim.length > 10 ? `${dim.slice(0, 10)}…` : dim,
      value: Number(row[activeChartMetric.value] ?? 0) || 0,
    }
  })
  const drawPoints = horizontal ? [...points].reverse() : points
  return {
    grid: { left: 8, right: 18, top: 24, bottom: 4, containLabel: true },
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      formatter: (params: unknown) => {
        const item = (params as { name?: string; value?: number }[])[0]
        if (!item) return ''
        return `${item.name}<br/>${metricLabel}：${formatCell(item.value ?? 0, meta)}`
      },
    },
    xAxis: horizontal
      ? { type: 'value' }
      : {
          type: 'category',
          data: points.map((point) => point.name),
          axisLabel: { interval: 0, rotate: points.length > 6 ? 30 : 0, fontSize: 11 },
        },
    yAxis: horizontal
      ? {
          type: 'category',
          data: drawPoints.map((point) => point.name),
          axisLabel: { fontSize: 11, width: 110, overflow: 'truncate' },
        }
      : { type: 'value' },
    series: [
      {
        type: 'bar',
        data: drawPoints.map((point) => point.value),
        barWidth: horizontal ? 12 : 18,
        itemStyle: { color: '#4493f8', borderRadius: horizontal ? [0, 6, 6, 0] : [6, 6, 0, 0] },
      },
    ],
  }
})
</script>

<template>
  <section class="result-grid">
    <div class="grid-toolbar">
      <span class="grid-count">查询结果 · 共 {{ rows.length }} 行</span>
      <div class="grid-tools">
        <el-select
          v-if="viewMode === 'chart' && chartMetricOptions.length > 1"
          v-model="chartMetric"
          size="small"
          class="chart-metric-select"
        >
          <el-option v-for="item in chartMetricOptions" :key="item.value" :value="item.value" :label="item.label" />
        </el-select>
        <el-radio-group v-if="chartable" v-model="viewMode" size="small">
          <el-radio-button value="table">表格</el-radio-button>
          <el-radio-button value="chart">图表</el-radio-button>
        </el-radio-group>
        <el-button v-if="rows.length && viewMode === 'table'" size="small" @click="exportCsv">导出 CSV</el-button>
      </div>
    </div>

    <el-empty v-if="!rows.length" description="未查询到数据，可能是时间范围或状态过滤过窄" />

    <EChart
      v-else-if="viewMode === 'chart' && chartOption"
      :option="chartOption"
      height="300px"
    />

    <div v-else class="ag-theme-quartz grid-box" :style="{ height: `${gridHeight}px` }">
      <AgGridVue
        :column-defs="columnDefs"
        :row-data="rows"
        :default-col-def="defaultColDef"
        :locale-text="localeText"
        :pagination="pagination"
        :pagination-page-size="50"
        :suppress-cell-focus="true"
        :animate-rows="true"
        @grid-ready="onGridReady"
        @row-double-clicked="onRowDoubleClicked"
      />
    </div>
    <p v-if="rows.length && viewMode === 'table' && dimensionColumn" class="drill-hint">
      双击行可对该计划 / 渠道 / 创意继续追问
    </p>
  </section>
</template>

<style scoped>
.grid-tools {
  display: flex;
  align-items: center;
  gap: 8px;
}

.chart-metric-select {
  width: 130px;
}

.drill-hint {
  margin: 6px 2px 0;
  font-size: 12px;
  color: var(--muted);
}
</style>
