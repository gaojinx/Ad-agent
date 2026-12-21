import { http } from './http'

/** 通知条目；与 stores/chat.ts 的 NoticeItem 结构一致 */
export interface NoticeRecord {
  id: string
  ts: number
  type: 'anomaly' | 'error' | 'skill' | 'digest'
  title: string
  detail: string
  read: boolean
}

export interface NoticeCreatePayload {
  id?: string
  type: NoticeRecord['type']
  title: string
  detail?: string
  ts?: number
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

export async function removeNoticeRemote(id: string): Promise<void> {
  await http.delete(`/notices/${encodeURIComponent(id)}`, { timeout: 10_000 })
}

export async function clearNoticesRemote(): Promise<number> {
  const { data } = await http.delete<{ removed?: number }>('/notices', { timeout: 10_000 })
  return Number(data.removed ?? 0)
}