<script setup lang="ts">
import { computed, shallowRef } from 'vue'

import type { ColDef, GridApi, GridReadyEvent, ValueFormatterParams } from 'ag-grid-community'
import { AgGridVue } from 'ag-grid-vue3'
import { ElMessage } from 'element-plus'

import type { ColumnMeta } from '@/api/types'
import { AG_GRID_LOCALE_CN } from '@/constants/agGridLocale'
import { fieldLabel } from '@/constants/fieldLabels'

const props = defineProps<{
  columns: string[]
  columnMeta: ColumnMeta[]
  rows: Record<string, unknown>[]
  filename: string
}>()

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
</script>

<template>
  <section class="result-grid">
    <div class="grid-toolbar">
      <span class="grid-count">查询结果 · 共 {{ rows.length }} 行</span>
      <el-button v-if="rows.length" size="small" @click="exportCsv">导出 CSV</el-button>
    </div>

    <el-empty v-if="!rows.length" description="未查询到数据，可能是时间范围或状态过滤过窄" />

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
      />
    </div>
  </section>
</template>
