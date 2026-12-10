/**
 * ECharts tooltip 统一显示在鼠标上方。
 * position 回调的 point 是鼠标坐标，size.contentSize 是提示框尺寸。
 */
export function tooltipAboveCursor(
  point: number[],
  _params?: unknown,
  _dom?: unknown,
  _rect?: unknown,
  size?: { contentSize?: number[] },
): number[] {
  const [x, y] = point
  const width = size?.contentSize?.[0] ?? 0
  const height = size?.contentSize?.[1] ?? 0
  return [x - width / 2, y - height - 16]
}
