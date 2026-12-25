<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onMounted, ref, shallowRef, watch } from 'vue'

import type {
  ColDef,
  GridApi,
  GridReadyEvent,
  CellDoubleClickedEvent,
  ValueFormatterParams,
} from 'ag-grid-community'
import { AgGridVue } from 'ag-grid-vue3'
import 'ag-grid-community/styles/ag-grid.css'
import 'ag-grid-community/styles/ag-theme-quartz.css'
import type { EChartsCoreOption } from 'echarts/core'

import type { ColumnMeta } from '@/api/types'
import ExportMenu from '@/components/common/ExportMenu.vue'
import { useCapsuleIndicator } from '@/composables/useCapsuleIndicator'
import { usePreferencesStore } from '@/stores/preferences'
import { AG_GRID_LOCALE_CN } from '@/constants/agGridLocale'
import { cellLabel, displayLabel } from '@/constants/fieldLabels'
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
  sourceNote?: string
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
      headerName: displayLabel(key, meta?.label),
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

/* 通用设置：表格每页行数与密度（舒适 / 紧凑）按账号保存，问数结果表统一跟随 */
const preferences = usePreferencesStore()
const pageSize = computed(() => {
  const saved = Number(preferences.prefs.table_page_size)
  return [20, 50, 100].includes(saved) ? saved : 50
})
const compact = computed(() => preferences.prefs.table_density === 'compact')
const rowHeight = computed(() => (compact.value ? 32 : 41))
const headerHeight = computed(() => (compact.value ? 40 : 48))

const pagination = computed(() => props.rows.length > pageSize.value)

/* ---------- 表格高度策略：1~5 行贴合数据（无滚动条），超过 5 行固定 5 行高、内部滚动 ---------- */
const MAX_TABLE_ROWS = 5

/** 1~5 行：高度精确贴合内容；列多出现横向滚动条时按需补足，避免挤压行高冒出纵向滚动条 */
const autoFitRows = computed(() => props.rows.length > 0 && props.rows.length <= MAX_TABLE_ROWS)

const gridEl = ref<HTMLElement | null>(null)
const hScrollPad = ref(0)

/** 渲染后测量横向滚动条实际占用高度（未出现则为 0），补进舞台高度 */
function syncHScrollPad(): void {
  requestAnimationFrame(() => {
    const scroller = gridEl.value?.querySelector('.ag-body-horizontal-scroll-viewport')
    const shown =
      scroller && scroller.scrollWidth > scroller.clientWidth + 1
        ? Math.ceil(scroller.getBoundingClientRect().height) + 2
        : 0
    hScrollPad.value = shown
  })
}

/** 行数或列变化后重测（新结果先按 0 占位，渲染完成再校正） */
watch([() => props.columns, () => props.rows, compact, pageSize], () => {
  hScrollPad.value = 0
})

/** 超过 5 行：固定显示 5 行高度（表头 48 + 5×41 + 滚动条与边框余量） */
const tableScrollHeight = computed(
  () => headerHeight.value + MAX_TABLE_ROWS * rowHeight.value + 16,
)

/** 1~5 行的贴合高度：表头 + 行高 + 边框与内框余量 6 + 横向滚动条占用 */
const tableFitHeight = computed(
  () =>
    headerHeight.value +
    Math.min(props.rows.length, MAX_TABLE_ROWS) * rowHeight.value +
    6 +
    hScrollPad.value,
)
const chartHeight = computed(
  () => Math.min(520, Math.max(280, headerHeight.value + props.rows.length * rowHeight.value + 4)),
)

/** 图表 / 表格切换瞬间两种模式并存，先按较高者撑住舞台，避免交叉淡入时挤压变形 */
const swapping = ref(false)
const stageStyle = computed(() => {
  if (swapping.value) {
    return { height: `${Math.max(chartHeight.value, tableFitHeight.value)}px` }
  }
  if (viewMode.value === 'chart') return { height: `${chartHeight.value}px` }
  if (autoFitRows.value) return { height: `${tableFitHeight.value}px` }
  return { height: `${tableScrollHeight.value}px` }
})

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
const DATE_KEYS = ['date', 'stat_date', 'day', 'dt']

function hasValue(value: unknown): boolean {
  return value !== null && value !== undefined && String(value).trim() !== ''
}

function isMetricKey(key: string): boolean {
  const meta = metaMap.value.get(key)
  return Boolean(meta && METRIC_TYPES.includes(meta.type))
}

function isDateKey(key: string, value: unknown): boolean {
  if (DATE_KEYS.includes(key.toLowerCase())) return true
  if (metaMap.value.get(key)?.type === 'date') return true
  return /^\d{4}[-/]\d{1,2}[-/]\d{1,2}/.test(String(value ?? '').trim())
}

/** 把该行的指标列拼成「消耗 ¥xxx、线索数 xxx」形式，供追问携带上下文 */
function rowMetrics(row: Record<string, unknown>, excludeKey = ''): string {
  const parts: string[] = []
  for (const key of props.columns) {
    if (key === excludeKey || DRILL_KEYS.includes(key) || isDateKey(key, row[key])) continue
    const meta = metaMap.value.get(key)
    if (!meta || !METRIC_TYPES.includes(meta.type)) continue
    const value = row[key]
    if (!hasValue(value)) continue
    parts.push(`${displayLabel(key, meta.label)} ${formatCell(value, meta)}`)
    if (parts.length >= 6) break
  }
  return parts.join('、')
}

function drillQuestion(row: Record<string, unknown>, columnId?: string): string | null {
  const range = props.period?.trim()
  // 1. 计划 / 渠道 / 创意行：双击哪一列就以哪一列为对象，点在指标列上则退回该行的主体对象
  const drillKey =
    (columnId && DRILL_KEYS.includes(columnId) && hasValue(row[columnId]) ? columnId : '') ||
    DRILL_KEYS.find((key) => hasValue(row[key])) ||
    ''
  if (drillKey) {
    const name = drillKey === 'channel' ? cellLabel(String(row[drillKey])) : String(row[drillKey])
    const label = DRILL_LABELS[drillKey] ?? '对象'
    const metrics = rowMetrics(row)
    // 点在渠道 / 创意上时，把所属计划一并带上，避免指标被误读成渠道汇总
    const planName = row.plan_name ? String(row.plan_name) : ''
    const extra = drillKey !== 'plan_name' && drillKey !== 'plan_id' && planName ? `、计划「${planName}」` : ''
    const subject = `${label}「${name}」${extra}${metrics ? `（${metrics}）` : ''}`
    return range
      ? `基于 ${range} 的数据，${subject}的每日消耗和线索成本趋势，并分析原因`
      : `近 7 天${subject}的每日消耗和线索成本趋势，并分析原因`
  }

  // 2. 无计划 / 渠道 / 创意的结果表（如按日趋势）：以双击的维度单元格或该行首个文本维度为准
  const clickedDim = columnId && !isMetricKey(columnId) && hasValue(row[columnId]) ? columnId : ''
  const dimensionKey =
    clickedDim || props.columns.find((key) => !isMetricKey(key) && hasValue(row[key])) || ''
  if (dimensionKey) {
    const metrics = rowMetrics(row)
    const metricNote = metrics ? `（${metrics}）` : ''
    if (isDateKey(dimensionKey, row[dimensionKey])) {
      const day = String(row[dimensionKey]).trim()
      return `基于 ${day} 的数据${metricNote}，按计划、渠道、创意拆解消耗和线索成本，找出主要贡献和异常并分析原因`
    }
    const name = dimensionKey === 'channel' ? cellLabel(String(row[dimensionKey])) : String(row[dimensionKey])
    const label = displayLabel(dimensionKey, metaMap.value.get(dimensionKey)?.label)
    const subject = `${label}「${name}」${metricNote}`
    return range
      ? `基于 ${range} 的数据，${subject}的每日消耗和线索成本趋势，并分析原因`
      : `近 7 天${subject}的每日消耗和线索成本趋势，并分析原因`
  }

  // 3. 纯汇总指标行（整行没有维度）：围绕双击的指标提问
  const metricKey =
    (columnId && isMetricKey(columnId) && hasValue(row[columnId]) ? columnId : '') ||
    props.columns.find((key) => isMetricKey(key) && hasValue(row[key])) ||
    ''
  if (!metricKey) return null
  const label = displayLabel(metricKey, metaMap.value.get(metricKey)?.label)
  const value = formatCell(row[metricKey], metaMap.value.get(metricKey))
  const others = rowMetrics(row, metricKey)
  const scope = range ? `${range} 的数据` : '当前结果'
  return `基于 ${scope}，${label}为 ${value}${others ? `（${others}）` : ''}，按计划、渠道、创意拆解并分析原因`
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

/* 表格 / 图表切换：与全站胶囊横条切换同款滑块设计 */
const viewCapsuleEl = ref<HTMLElement | null>(null)
const {
  indicator: viewIndicator,
  pulse: viewPulse,
  measure: measureViewIndicator,
  pulseIndicator: pulseViewIndicator,
  observe: observeViewCapsule,
} = useCapsuleIndicator(viewCapsuleEl, '.grid-view-btn.active')

function setViewMode(mode: ViewMode): void {
  if (viewMode.value === mode) return
  viewMode.value = mode
  nextTick(() => {
    measureViewIndicator()
    pulseViewIndicator()
  })
}

watch(chartable, (canChart) => {
  nextTick(() => {
    if (canChart) {
      measureViewIndicator()
      observeViewCapsule()
    }
  })
})

onMounted(() => {
  nextTick(() => {
    measureViewIndicator()
    observeViewCapsule()
    document.fonts?.ready.then(() => measureViewIndicator()).catch(() => {})
  })
})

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
    label: displayLabel(key, metaMap.value.get(key)?.label),
  })),
)

const chartOption = computed<EChartsCoreOption | null>(() => {
  if (!chartable.value || !activeChartMetric.value || !dimensionColumn.value) return null
  const meta = metaMap.value.get(activeChartMetric.value)
  const metricLabel = displayLabel(activeChartMetric.value, meta?.label)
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

/** 回答可追溯：定位到指定结果行（自动切回表格、翻到所在页并闪烁高亮） */
function focusRow(index: number): void {
  const api = gridApi.value
  if (!api || index < 0 || index >= props.rows.length) return
  if (viewMode.value !== 'table') viewMode.value = 'table'
  const target = Math.floor(index)
  const currentPageSize = Number(api.paginationGetPageSize?.() || pageSize.value)
  if (pagination.value && currentPageSize > 0) {
    api.paginationGoToPage?.(Math.floor(target / currentPageSize))
  }
  window.setTimeout(() => {
    try {
      api.ensureIndexVisible(target, 'middle')
      let node = api.getDisplayedRowAtIndex?.(target)
      if (!node) {
        api.forEachNode((item) => {
          if (item.rowIndex === target) node = item
        })
      }
      if (node) api.flashCells({ rowNodes: [node] })
    } catch {
      // 定位失败不影响查看，只忽略高亮
    }
    gridEl.value?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }, 80)
}

defineExpose({ focusRow })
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
            :source-note="sourceNote"
          />
        </span>
        <div
          v-if="chartable"
          ref="viewCapsuleEl"
          class="grid-view-capsule"
          role="tablist"
          aria-label="结果视图"
          @mouseenter="prefetchChart"
        >
          <span
            class="grid-view-indicator"
            :class="{ ready: viewIndicator.ready, moving: viewPulse }"
            aria-hidden="true"
            :style="{
              width: `${viewIndicator.width}px`,
              height: `${viewIndicator.height}px`,
              transform: `translate(${viewIndicator.left}px, ${viewIndicator.top}px)`,
            }"
          ></span>
          <button
            type="button"
            role="tab"
            class="grid-view-btn"
            :class="{ active: viewMode === 'table' }"
            :aria-selected="viewMode === 'table'"
            @click="setViewMode('table')"
          >
            <span class="grid-view-label">表格</span>
          </button>
          <button
            type="button"
            role="tab"
            class="grid-view-btn"
            :class="{ active: viewMode === 'chart' }"
            :aria-selected="viewMode === 'chart'"
            @click="setViewMode('chart')"
          >
            <span class="grid-view-label">图表</span>
          </button>
        </div>
      </div>
    </div>

    <el-empty v-if="!rows.length" description="未查询到数据，可能是时间范围或状态过滤过窄" />

    <div
      v-if="rows.length"
      class="view-stage"
      :class="{ 'is-chart': viewMode === 'chart', swapping: swapping }"
      :style="stageStyle"
    >
      <Transition
        name="view-swap"
        @before-enter="swapping = true"
        @after-enter="swapping = false"
        @after-leave="swapping = false"
        @leave-cancelled="swapping = false"
      >
        <div v-if="viewMode === 'chart' && chartOption" key="chart" class="view-pane">
          <EChart :option="chartOption" height="100%" />
        </div>

        <div v-else ref="gridEl" key="table" class="ag-theme-quartz grid-box view-pane" :class="{ compact }">
          <AgGridVue
            :column-defs="columnDefs"
            :row-data="rows"
            :default-col-def="defaultColDef"
            :locale-text="localeText"
            :pagination="pagination"
            :pagination-page-size="pageSize"
            :row-height="rowHeight"
            :header-height="headerHeight"
            :suppress-cell-focus="true"
            :suppress-movable-columns="true"
            :suppress-drag-leave-hides-columns="true"
            :animate-rows="true"
            @grid-ready="onGridReady"
            @first-data-rendered="syncHScrollPad"
            @displayed-columns-changed="syncHScrollPad"
            @grid-size-changed="syncHScrollPad"
            @cell-double-clicked="onCellDoubleClicked"
          />
        </div>
      </Transition>
    </div>
    <p
      v-if="rows.length"
      class="drill-hint"
      :class="{ 'is-placeholder': viewMode !== 'table' }"
    >
      双击单元格生成追问
    </p>
  </section>
</template>

<style scoped>
.grid-box.compact {
  --ag-font-size: 12px;
}

.grid-tools {
  display: flex;
  align-items: center;
  gap: 8px;
}

/* 表格 / 图表切换：与全站胶囊横条切换同款滑块设计 */
.grid-view-capsule {
  position: relative;
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: color-mix(in srgb, var(--muted) 8%, transparent);
}

.grid-view-indicator {
  position: absolute;
  top: 0;
  left: 0;
  z-index: 0;
  border-radius: 999px;
  background: var(--brand-soft);
  box-shadow:
    0 1px 5px color-mix(in srgb, var(--brand) 20%, transparent),
    inset 0 0 0 1px color-mix(in srgb, var(--brand) 16%, transparent);
  pointer-events: none;
  opacity: 0;
  will-change: transform, width;
  transform-origin: center;
  transition: none;
}

.grid-view-indicator.ready {
  opacity: 1;
  transition:
    transform 0.42s cubic-bezier(0.3, 1.45, 0.45, 1),
    width 0.36s cubic-bezier(0.3, 1.45, 0.45, 1),
    opacity 0.16s ease;
}

.grid-view-indicator.ready.moving {
  animation: grid-view-indicator-stretch 0.42s cubic-bezier(0.3, 1.2, 0.4, 1);
}

@keyframes grid-view-indicator-stretch {
  0% {
    scale: 0.94 1;
  }
  38% {
    scale: 1.08 1.06;
  }
  72% {
    scale: 1.02 1;
  }
  100% {
    scale: 1 1;
  }
}

.grid-view-btn {
  position: relative;
  z-index: 1;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 4px 11px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  line-height: 1.25;
  white-space: nowrap;
  cursor: pointer;
  transition: color 0.22s ease;
}

.grid-view-btn:hover {
  color: var(--text);
}

.grid-view-btn.active {
  color: var(--brand);
}

.grid-view-label {
  display: inline-block;
  transform-origin: center;
}

.grid-view-btn.active .grid-view-label {
  animation: grid-view-label-pop 0.38s cubic-bezier(0.34, 1.56, 0.64, 1);
}

@keyframes grid-view-label-pop {
  0% {
    transform: scale(0.86);
    opacity: 0.45;
  }
  58% {
    transform: scale(1.1);
    opacity: 1;
  }
  100% {
    transform: scale(1);
    opacity: 1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .grid-view-indicator.ready {
    transition: opacity 0.12s ease;
  }

  .grid-view-indicator.ready.moving,
  .grid-view-btn.active .grid-view-label {
    animation: none;
  }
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

/* 平时静态布局：autoFit 表格高度贴合内容；固定高度舞台内填满 */
.view-stage:not(.swapping) > .view-pane {
  height: 100%;
}

/* 切换瞬间新旧视图叠放交叉淡入淡出，不出现空白帧 */
.view-stage.swapping > * {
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
