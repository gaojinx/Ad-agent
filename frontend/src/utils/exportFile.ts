import { http } from '@/api/http'
import type { ColumnMeta } from '@/api/types'
import { displayLabel } from '@/constants/fieldLabels'

export type ExportFormat = 'xlsx' | 'csv' | 'json' | 'docx' | 'pdf'

export interface ExportColumn {
  key: string
  label: string
  type?: string
  precision?: number
}

export interface ExportTableOptions {
  format: ExportFormat
  filename: string
  title?: string
  question?: string
  report?: string
  dateStart?: string
  dateEnd?: string
  /** 数据来源与口径说明，写入导出文件的元信息 */
  sourceNote?: string
  columns: ExportColumn[]
  rows: Record<string, unknown>[]
}

export const EXPORT_LABELS: Record<ExportFormat, string> = {
  xlsx: 'Excel 表格',
  csv: 'CSV',
  json: 'JSON',
  docx: 'Word 文档',
  pdf: 'PDF',
}

/** 把接口返回的 column_meta 转成导出列定义；缺元信息时用字段名兜底 */
export function columnsFromMeta(columns: string[], columnMeta: ColumnMeta[]): ExportColumn[] {
  const metaMap = new Map(columnMeta.map((item) => [item.key, item]))
  return columns.map((key) => {
    const meta = metaMap.get(key)
    return {
      key,
      label: displayLabel(key, meta?.label),
      type: meta?.type ?? 'string',
      precision: meta?.precision,
    }
  })
}

const FILENAME_SUFFIXES = ['是多少', '有多少', '怎么样', '什么情况', '呢', '吗', '么']

/** 按问句/统计区间生成贴合内容的导出文件名（与后端 derive_filename 口径一致） */
export function suggestFilename(
  question: string | undefined,
  dateStart?: string,
  dateEnd?: string,
  columns?: ExportColumn[],
): string {
  let text = String(question ?? '').replace(/\s+/g, ' ').trim()
  text = text.replace(/[？?。！!，,、；;~～]+$/g, '')
  for (const suffix of FILENAME_SUFFIXES) {
    if (text.endsWith(suffix) && text.length > suffix.length + 1) {
      text = text.slice(0, -suffix.length)
      break
    }
  }
  text = text.slice(0, 30).trim()
  if (!text) {
    const labels: string[] = []
    for (const item of columns ?? []) {
      if (item.label && !labels.includes(item.label)) labels.push(item.label)
    }
    text = labels.slice(0, 3).join('_').slice(0, 30)
  }
  if (!text) text = '投放数据'

  const start = String(dateStart ?? '').slice(0, 10).replace(/-/g, '')
  const end = String(dateEnd ?? '').slice(0, 10).replace(/-/g, '')
  if (start && end && start !== end) return `${text}_${start}-${end}`
  if (start || end) return `${text}_${start || end}`
  return text
}

function resolveFilename(disposition: string | undefined, fallback: string): string {
  if (disposition) {
    const encoded = /filename\*=UTF-8''([^;]+)/i.exec(disposition)
    if (encoded?.[1]) {
      try {
        return decodeURIComponent(encoded[1].trim())
      } catch {
        /* 编码异常时退回 fallback */
      }
    }
    const plain = /filename="?([^";]+)"?/i.exec(disposition)
    if (plain?.[1]) return plain[1].trim()
  }
  return fallback
}

/** 调后端生成文件并触发浏览器下载 */
export async function exportTable(options: ExportTableOptions): Promise<void> {
  const response = await http.post(
    '/export',
    {
      format: options.format,
      filename: options.filename,
      title: options.title ?? '投放数据',
      question: options.question ?? '',
      report: options.report ?? '',
      date_start: options.dateStart ?? '',
      date_end: options.dateEnd ?? '',
      source_note: options.sourceNote ?? '',
      columns: options.columns,
      rows: options.rows,
    },
    { responseType: 'blob', timeout: 60_000 },
  )

  const raw = response.data as Blob | ArrayBuffer
  const blob = raw instanceof Blob ? raw : new Blob([raw])
  const disposition = String(response.headers['content-disposition'] ?? '')
  const filename = resolveFilename(
    disposition,
    `${options.filename}.${options.format}`,
  )

  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
