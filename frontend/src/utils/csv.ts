/** 下载一段文本文件（对话导出 Markdown 等） */
export function downloadText(
  filename: string,
  content: string,
  mime = 'text/markdown;charset=utf-8',
): void {
  const blob = new Blob([content], { type: mime })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `${filename}.md`
  link.click()
  URL.revokeObjectURL(url)
}
