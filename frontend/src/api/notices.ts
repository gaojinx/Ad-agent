import { http } from './http'

/** 通知动作（M06）：立即处理 / 稍后提醒 / 忽略 */
export interface NoticeAction {
  key: string
  label: string
}

/** 通知条目；与 stores/chat.ts 的 NoticeItem 结构一致 */
export interface NoticeRecord {
  id: string
  ts: number
  type: 'anomaly' | 'error' | 'skill' | 'digest'
  title: string
  detail: string
  read: boolean
  /** 对应对象类型（task / creative / digest / target / metric_alert / data / suggestion） */
  entity_type?: string
  /** 对应对象 ID */
  entity_id?: string
  /** 点击后跳转的前端路由（M06） */
  route?: string
  /** 支持的动作（缺省为 立即处理 / 稍后提醒 / 忽略） */
  actions?: NoticeAction[]
  /** 稍后提醒截止时间（ISO 时间），到期前不计未读 */
  snooze_until?: string
  /** 已忽略 */
  dismissed?: boolean
}

export interface NoticeCreatePayload {
  id?: string
  type: NoticeRecord['type']
  title: string
  detail?: string
  ts?: number
  entity_type?: string
  entity_id?: string
  route?: string
  actions?: NoticeAction[]
}

function normalizeActions(raw: unknown): NoticeAction[] {
  if (!Array.isArray(raw)) return []
  return raw
    .map((item) => {
      if (!item || typeof item !== 'object') return null
      const record = item as Record<string, unknown>
      const key = String(record.key ?? '').trim()
      const label = String(record.label ?? '').trim()
      return key ? { key, label: label || key } : null
    })
    .filter((item): item is NoticeAction => item !== null)
}

function normalize(raw: Record<string, unknown>): NoticeRecord {
  const type =
    raw.type === 'anomaly' || raw.type === 'skill' || raw.type === 'digest'
      ? raw.type
      : 'error'
  return {
    id: String(raw.id ?? ''),
    ts: Number(raw.ts ?? 0),
    type,
    title: String(raw.title ?? ''),
    detail: String(raw.detail ?? ''),
    read: Boolean(raw.read),
    entity_type: String(raw.entity_type ?? ''),
    entity_id: String(raw.entity_id ?? ''),
    route: String(raw.route ?? ''),
    actions: normalizeActions(raw.actions),
    snooze_until: String(raw.snooze_until ?? ''),
    dismissed: Boolean(raw.dismissed),
  }
}

/** 通知列表（后端按账号持久化） */
export async function getNotices(limit = 50): Promise<NoticeRecord[]> {
  const { data } = await http.get<{ items?: Record<string, unknown>[] }>('/notices', {
    params: { limit },
    timeout: 10_000,
  })
  const items = Array.isArray(data.items) ? data.items : []
  return items.map(normalize)
}

export async function createNotice(payload: NoticeCreatePayload): Promise<NoticeRecord> {
  const { data } = await http.post<{ item?: Record<string, unknown> }>('/notices', payload, {
    timeout: 10_000,
  })
  return normalize(data.item ?? {})
}

export async function markNoticesReadRemote(): Promise<number> {
  const { data } = await http.post<{ updated?: number }>('/notices/read', undefined, {
    timeout: 10_000,
  })
  return Number(data.updated ?? 0)
}

export async function markNoticeReadRemote(id: string): Promise<void> {
  await http.patch(`/notices/${encodeURIComponent(id)}`, undefined, { timeout: 10_000 })
}

/** 通知动作（M06）：snooze=稍后提醒（minutes 分钟后重现）/ dismiss=忽略 / handle=已处理 */
export async function actNoticeRemote(
  id: string,
  action: 'snooze' | 'dismiss' | 'handle',
  minutes = 60,
): Promise<{ ok: boolean; snooze_until?: string }> {
  const { data } = await http.post<Record<string, unknown>>(
    `/notices/${encodeURIComponent(id)}/action`,
    { action, minutes },
    { timeout: 10_000 },
  )
  return { ok: Boolean(data.ok), snooze_until: data.snooze_until ? String(data.snooze_until) : undefined }
}

export async function removeNoticeRemote(id: string): Promise<void> {
  await http.delete(`/notices/${encodeURIComponent(id)}`, { timeout: 10_000 })
}

export async function clearNoticesRemote(): Promise<number> {
  const { data } = await http.delete<{ removed?: number }>('/notices', { timeout: 10_000 })
  return Number(data.removed ?? 0)
}