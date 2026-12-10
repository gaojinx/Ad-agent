<script setup lang="ts">
import { computed, defineAsyncComponent, ref, shallowRef, watch } from 'vue'

import type {
  ColDef,
  GridApi,
  GridReadyEvent,
  CellDoubleClickedEvent,
  ValueFormatterParams,
} from 'ag-grid-community'
import { AgGridVue } from 'ag-grid-vue3'
import type { EChartsCoreOption } from 'echarts/core'

import type { ColumnMeta } from '@/api/types'
import ExportMenu from '@/components/common/ExportMenu.vue'
import { AG_GRID_LOCALE_CN } from '@/constants/agGridLocale'
import { cellLabel, fieldLabel } from '@/constants/fieldLabels'
import { columnsFromMeta } from '@/utils/exportFile'

/** ECharts 体积较大，仅在切到图表视图时加载 */
const EChart = defineAsyncComponent(() => import('@/components/charts/EChart.vue'))

/** 悬停切换按钮时预取图表 chunk，避免第一次切图表时白屏后再弹出 */
function prefetchChart(): void {
  void import('@/components/charts/EChart.vue')
}

const props = defineProps<{
  columns: string[]
  columnMeta: ColumnMeta[]
  rows: Record<string, unknown>[]
  filename: string
  /** 本次结果的时间区间，双击追问时带上，避免模型重新猜时间 */
  period?: string
  /** 导出文件头与结论 */
  title?: string
  question?: string
  report?: string
  dateStart?: string
  dateEnd?: string
}>()
const emit = defineEmits<{ (event: 'drill', question: string): void }>()

const exportColumns = computed(() => columnsFromMeta(props.columns, props.columnMeta))

const gridApi = shallowRef<GridApi>()

/** 导出当前视图顺序：保留用户排序与列筛选，而不是原始行序 */
function displayedRows(): Record<string, unknown>[] {
  const api = gridApi.value
  if (!api) return props.rows
  const rows: Record<string, unknown>[] = []
  api.forEachNodeAfterFilterAndSort((node) => {
    if (node.data) rows.push(node.data as Record<string, unknown>)
  })
  return rows
}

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
  return cellLabel(String(value))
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
      // 列宽由 flex 自适应，禁止手动拖拽，避免拖窄后右侧留白或列被拖出隐藏
      resizable: false,
      sortable: true,
      filter: true,
      cellClass: numeric ? 'num-cell' : undefined,
      valueFormatter: (params: ValueFormatterParams) => formatCell(params.value, meta),
    }
  }),
)

const defaultColDef: ColDef = { sortable: true, resizable: false, minWidth: 110 }

const localeText = AG_GRID_LOCALE_CN

const pagination = computed(() => props.rows.length > 50)

/** 表格高度按行数自适应：表头 48 + 每行 42，并预留 4px 边框余量；超过 520 后内部滚动 */
const gridHeight = computed(() => Math.min(520, Math.max(94, 52 + props.rows.length * 42)))

function onGridReady(event: GridReadyEvent): void {
  gridApi.value = event.api
}

/* ---------- 双击下钻：按双击的列 + 该行数据生成追问 ---------- */
const DRILL_KEYS = ['plan_name', 'creative_title', 'title', 'channel', 'plan_id', 'creative_id']
const DRILL_LABELS: Record<string, string> = {
  plan_name: '计划',
  plan_id: '计划',
  channel: '渠道',
  creative_title: '创意',
  creative_id: '创意',
  title: '创意',
}
const METRIC_TYPES = ['currency', 'percent', 'number']

/** 把该行的指标列拼成「消耗 ¥xxx、线索数 xxx」形式，供追问携带上下文 */
function rowMetrics(row: Record<string, unknown>): string {
  const parts: string[] = []
  for (const key of props.columns) {
    if (DRILL_KEYS.includes(key)) continue
    const meta = metaMap.value.get(key)
    if (!meta || !METRIC_TYPES.includes(meta.type)) continue
    const value = row[key]
    if (value === null || value === undefined || value === '') continue
    parts.push(`${meta.label ?? fieldLabel(key)} ${formatCell(value, meta)}`)
    if (parts.length >= 6) break
  }
  return parts.join('、')
}

function drillQuestion(row: Record<string, unknown>, columnId?: string): string | null {
  // 双击的是哪一列就以哪一列为对象；点在指标列上则退回该行的主体对象
  const key = DRILL_KEYS.find((item) => item === columnId) ?? DRILL_KEYS.find((item) => {
    const value = row[item]
    return value !== null && value !== undefined && value !== ''
  })
  if (!key) return null
  const raw = row[key]
  if (raw === null || raw === undefined || raw === '') return null
  const name = key === 'channel' ? cellLabel(String(raw)) : String(raw)
  const label = DRILL_LABELS[key] ?? '对象'
  const range = props.period?.trim()
  const metrics = rowMetrics(row)
  // 点在渠道 / 创意上时，把所属计划一并带上，避免指标被误读成渠道汇总
  const planName = row.plan_name ? String(row.plan_name) : ''
  const extra = key !== 'plan_name' && key !== 'plan_id' && planName ? `、计划「${planName}」` : ''
  const subject = `${label}「${name}」${extra}${metrics ? `（${metrics}）` : ''}`
  return range
    ? `基于 ${range} 的数据，${subject}的每日消耗和线索成本趋势，并分析原因`
    : `近 7 天${subject}的每日消耗和线索成本趋势，并分析原因`
}

function onCellDoubleClicked(event: CellDoubleClickedEvent): void {
  const data = event.data as Record<string, unknown> | undefined
  if (!data) return
  const question = drillQuestion(data, event.column?.getColId())
  if (question) emit('drill', question)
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

const chartMetric = ref(numericColumns.value[0] ?? '')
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
        <!-- 占位保持宽度：切到图表时出现指标下拉，不把右侧开关挤走 -->
        <span class="chart-select-slot">
          <el-select
            v-if="viewMode === 'chart' && chartMetricOptions.length > 1"
            v-model="chartMetric"
            size="small"
            class="chart-metric-select"
          >
            <el-option v-for="item in chartMetricOptions" :key="item.value" :value="item.value" :label="item.label" />
          </el-select>
        </span>
        <span
          v-if="rows.length"
          class="csv-btn"
          :class="{ 'is-placeholder': viewMode !== 'table' }"
        >
          <ExportMenu
            :columns="exportColumns"
            :rows="rows"
            :row-provider="displayedRows"
            :filename="filename"
            :title="title"
            :question="question"
            :report="report"
            :date-start="dateStart"
            :date-end="dateEnd"
          />
        </span>
        <el-radio-group v-if="chartable" v-model="viewMode" size="small" @mouseenter="prefetchChart">
          <el-radio-button value="table">表格</el-radio-button>
          <el-radio-button value="chart">图表</el-radio-button>
        </el-radio-group>
      </div>
    </div>

    <el-empty v-if="!rows.length" description="未查询到数据，可能是时间范围或状态过滤过窄" />

    <div
      v-if="rows.length"
      class="view-stage"
      :class="{ 'is-chart': viewMode === 'chart' }"
      :style="{ height: `${gridHeight}px` }"
    >
      <Transition name="view-swap">
        <div v-if="viewMode === 'chart' && chartOption" key="chart" class="view-pane">
          <EChart :option="chartOption" height="100%" />
        </div>

        <div v-else key="table" class="ag-theme-quartz grid-box view-pane">
          <AgGridVue
            :column-defs="columnDefs"
            :row-data="rows"
            :default-col-def="defaultColDef"
            :locale-text="localeText"
            :pagination="pagination"
            :pagination-page-size="50"
            :suppress-cell-focus="true"
            :suppress-movable-columns="true"
            :suppress-drag-leave-hides-columns="true"
            :animate-rows="true"
            @grid-ready="onGridReady"
            @cell-double-clicked="onCellDoubleClicked"
          />
        </div>
      </Transition>
    </div>
    <p
      v-if="rows.length && dimensionColumn"
      class="drill-hint"
      :class="{ 'is-placeholder': viewMode !== 'table' }"
    >
      双击单元格，按该行数据生成追问并填入输入框
    </p>
  </section>
</template>

<style scoped>
.grid-tools {
  display: flex;
  align-items: center;
  gap: 8px;
}

/* 表格 / 图表共用同一高度容器：切换时区块不上下弹，只做淡入位移动画 */
.view-stage {
  position: relative;
  width: 100%;
}

/* 图表需要最小可读高度，表格则完全按行数收缩 */
.view-stage.is-chart {
  min-height: 280px;
}

/* 新旧视图叠放交叉淡入淡出，切换过程中不出现空白帧 */
.view-stage > * {
  position: absolute;
  inset: 0;
}

.view-pane {
  width: 100%;
  height: 100%;
}

.view-swap-enter-active,
.view-swap-leave-active {
  transition: opacity 0.14s ease, transform 0.14s ease;
}

.view-swap-enter-from {
  opacity: 0;
  transform: translateY(6px);
}

.view-swap-leave-to {
  opacity: 0;
  transform: translateY(-6px);
}

/* 固定占位，表格 / 图表切换时工具栏不左右弹动 */
.chart-select-slot {
  display: block;
  width: 130px;
}

.chart-metric-select {
  width: 130px;
}

.csv-btn.is-placeholder {
  visibility: hidden;
  pointer-events: none;
}

.drill-hint {
  margin: 6px 2px 0;
  font-size: 12px;
  color: var(--muted);
}

/* 图表模式下保留提示位高度，避免切回表格时整块内容上下弹动 */
.drill-hint.is-placeholder {
  visibility: hidden;
}
</style>
