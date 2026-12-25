/** 通用设置：默认首页的可选页面与路径映射（仅保留所有登录用户都能访问的页面） */
export type LandingPageKey = 'chat' | 'dashboard' | 'tasks' | 'automation' | 'skills'

export const LANDING_PAGES: Array<{ value: LandingPageKey; label: string; path: string; hint: string }> = [
  { value: 'chat', label: '智能问数', path: '/chat', hint: '打开对话与问数首页' },
  { value: 'dashboard', label: '数据看板', path: '/dashboard', hint: '打开 KPI、趋势与预算建议看板' },
  { value: 'tasks', label: '定时任务', path: '/tasks', hint: '打开定时任务列表' },
  { value: 'automation', label: '自动化与告警', path: '/automation', hint: '打开定时任务、简报与告警统一入口' },
  { value: 'skills', label: '技能', path: '/skills', hint: '打开技能注册表与已学技能' },
]

export function landingPath(value: unknown): string {
  const option = LANDING_PAGES.find((item) => item.value === value)
  return option?.path || '/chat'
}
