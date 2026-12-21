<script setup lang="ts">
import { ref } from 'vue'

import { ElMessage } from 'element-plus'

import ExportDropdown from '@/components/common/ExportDropdown.vue'
import {
  EXPORT_LABELS,
  exportTable,
  type ExportColumn,
  type ExportFormat,
} from '@/utils/exportFile'

const EXPORT_OPTIONS: { value: ExportFormat; label: string; divided?: boolean }[] = [
  { value: 'xlsx', label: 'Excel 表格（.xlsx）' },
  { value: 'csv', label: 'CSV（.csv）' },
  { value: 'json', label: 'JSON（.json）' },
  { value: 'docx', label: 'Word 文档（.docx）', divided: true },
  { value: 'pdf', label: 'PDF（.pdf）' },
]

const props = withDefaults(
  defineProps<{
    columns: ExportColumn[]
    rows: Record<string, unknown>[]
    /** 可选：导出时按当前排序/筛选取行，缺省用 rows */
    rowProvider?: () => Record<string, unknown>[]
    filename: string
    title?: string
    question?: string
    report?: string
    dateStart?: string
    dateEnd?: string
    sourceNote?: string
    size?: 'small' | 'default' | 'large'
  }>(),
  { title: '投放数据', question: '', report: '', dateStart: '', dateEnd: '', sourceNote: '', size: 'small' },
)

const exporting = ref(false)

async function onCommand(command: string | number | object): Promise<void> {
  const format = String(command) as ExportFormat
  const rows = props.rowProvider?.() ?? props.rows
  if (!rows.length && !props.report.trim()) {
    ElMessage.warning('当前没有可导出的数据或报告')
    return
  }
  if (exporting.value) return
  exporting.value = true
  try {
    await exportTable({
      format,
      filename: props.filename,
      title: props.title,
      question: props.question,
      report: props.report,
      dateStart: props.dateStart,
      dateEnd: props.dateEnd,
      sourceNote: props.sourceNote,
      columns: props.columns,
      rows,
    })
    ElMessage.success(`已导出 ${EXPORT_LABELS[format]}`)
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '导出失败，请稍后重试')
  } finally {
    exporting.value = false
  }
}
</script>

<template>
  <span v-if="!rows.length && !report" class="export-empty" title="当前没有可导出的数据或报告">
    暂无可导出内容
  </span>
  <ExportDropdown
    v-else
    :options="EXPORT_OPTIONS"
    :loading="exporting"
    :disabled="exporting"
    :size="size"
    @command="onCommand"
  />
</template>

<style scoped>
.export-empty {
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
}
</style>
