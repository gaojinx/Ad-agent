import { http } from './http'

/** 自动化项（M06）：定时任务 / 简报 / 目标风险 / 指标巡检 统一结构 */
export interface AutomationItem {
  key: string
  name: string
  category: 'task' | 'digest' | 'alert' | string
  enabled: boolean
  schedule: string
  last_run_at: string
  last_status: 'ok' | 'failed' | 'idle' | string
  last_summary: string
  manage_route: string
  run_url: string
  task_id?: string
  rule_count?: number
  enabled_rule_count?: number
  templates?: AutomationTemplate[]
}

export interface AutomationTemplate {
  key: string
  name: string
  category: string
  question: string
  frequency: string
  time: string
  weekday?: number
  description: string
}

export interface AutomationGroup {
  key: string
  label: string
  items: AutomationItem[]
}

export interface AutomationOverview {
  ok: boolean
  items: AutomationItem[]
  groups: AutomationGroup[]
  templates: AutomationTemplate[]
}

export async function getAutomationOverview(): Promise<AutomationOverview> {
  const { data } = await http.get<AutomationOverview>('/automation/overview', { timeout: 15_000 })
  return {
    ok: data.ok !== false,
    items: Array.isArray(data.items) ? data.items : [],
    groups: Array.isArray(data.groups) ? data.groups : [],
    templates: Array.isArray(data.templates) ? data.templates : [],
  }
}

export async function runAutomationNow(key: string): Promise<{ ok: boolean; reason?: string }> {
  const { data } = await http.post<{ ok?: boolean; reason?: string }>('/automation/run', { key }, {
    timeout: 180_000,
  })
  return { ok: data.ok !== false, reason: data.reason ? String(data.reason) : undefined }
}