/**
 * 建议追问的时间范围改写工具。
 *
 * 回答卡片的建议动作里提供「3天 / 7天」快捷选项：
 * 点击后把建议问法里的时间表达替换成「最近 N 天」再填入输入框，
 * 这样先点 3 天、再改点 7 天时会直接覆盖成 7 天，而不是保留第一次点击的内容。
 */

// 时间表达按「长到短」排列，避免日期区间被单个日期先截断
const TIME_SPAN_RE = new RegExp(
  [
    '\\d{4}-\\d{2}-\\d{2}\\s*(?:到|至|~|～|-)\\s*\\d{4}-\\d{2}-\\d{2}',
    '(?:最近|近)\\s*\\d+\\s*天',
    '最近\\s*(?:一周|1\\s*周|一个月|30\\s*天)',
    '今天|昨天|前天|上周|本周|这周|本月|上月|上个月|今年',
    '\\d{4}-\\d{2}-\\d{2}',
  ].join('|'),
  'g',
)

/** 把问法中的时间范围改写为「最近 N 天」；问法里没有时间表达时补在最前面。 */
export function withTimeRange(question: string, days: number): string {
  const raw = (question || '').trim()
  const phrase = `最近 ${days} 天`
  if (!raw) return phrase
  TIME_SPAN_RE.lastIndex = 0
  if (TIME_SPAN_RE.test(raw)) {
    TIME_SPAN_RE.lastIndex = 0
    return raw.replace(TIME_SPAN_RE, phrase)
  }
  return `${phrase} ${raw}`
}