/** 下载一段文本文件（对话导出 Markdown / 纯文本 / JSON 等） */
export function downloadText(
  filename: string,
  content: string,
  mime = 'text/markdown;charset=utf-8',
  ext = 'md',
): void {
  const blob = new Blob([content], { type: mime })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `${filename}.${ext}`
  link.style.display = 'none'
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
