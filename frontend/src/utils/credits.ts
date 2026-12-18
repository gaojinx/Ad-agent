import type { AuthRole } from '@/api/types'

/** 角色中文名：三种身份，权限从高到低 */
export const ROLE_LABELS: Record<AuthRole, string> = {
  super_admin: '超级管理员',
  admin: '管理员',
  user: '普通用户',
}

export const ROLE_OPTIONS: Array<{ value: AuthRole; label: string; desc: string }> = [
  { value: 'user', label: '普通用户', desc: '只能使用自己的对话与数据，消耗个人积分' },
  { value: 'admin', label: '管理员', desc: '可进入系统设置、数据与团队管理，消耗个人积分' },
  { value: 'super_admin', label: '超级管理员', desc: '拥有全部权限，可管理用户并分配积分，使用 AI 不受积分限制' },
]

/** 积分展示：最多两位小数并去掉多余的 0（100.00 → 100，9.50 → 9.5） */
export function formatCredits(value: number | null | undefined): string {
  const num = Number(value ?? 0)
  if (!Number.isFinite(num)) return '0'
  const rounded = Math.round(num * 100) / 100
  return rounded.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
}

export function formatTokens(tokens: number | null | undefined): string {
  const num = Math.max(0, Math.round(Number(tokens ?? 0)))
  if (num >= 100_000_000) return `${(num / 100_000_000).toFixed(2)} 亿`
  if (num >= 10_000) return `${(num / 10_000).toFixed(num >= 1_000_000 ? 0 : 1)} 万`
  return num.toLocaleString('zh-CN')
}

/** 积分余额变化事件：顶栏胶囊监听它即时刷新 */
export const CREDITS_UPDATED_EVENT = 'ad-agent:credits-updated'

export function notifyCreditsUpdated(detail: { credits?: number; balance_tokens?: number } = {}): void {
  if (typeof window === 'undefined') return
  window.dispatchEvent(new CustomEvent(CREDITS_UPDATED_EVENT, { detail }))
}