<script setup lang="ts">
import { ref } from 'vue'

import { ArrowDown } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import {
  EXPORT_LABELS,
  exportTable,
  type ExportColumn,
  type ExportFormat,
} from '@/utils/exportFile'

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
  <el-dropdown v-else trigger="click" :disabled="exporting" @command="onCommand">
    <el-button :size="size" :loading="exporting" :disabled="exporting">
      导出
      <el-icon class="el-icon--right"><ArrowDown /></el-icon>
    </el-button>
    <template #dropdown>
      <el-dropdown-menu>
        <el-dropdown-item command="xlsx">Excel 表格（.xlsx）</el-dropdown-item>
        <el-dropdown-item command="csv">CSV（.csv）</el-dropdown-item>
        <el-dropdown-item divided command="docx">Word 文档（.docx）</el-dropdown-item>
        <el-dropdown-item command="pdf">PDF（.pdf）</el-dropdown-item>
      </el-dropdown-menu>
    </template>
  </el-dropdown>
</template>

<style scoped>
.export-empty {
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
}
</style>
