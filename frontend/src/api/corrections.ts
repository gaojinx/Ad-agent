import { http } from './http'
import type {
  CorrectionNodeOption,
  CorrectionRuleItem,
  CorrectionRuleListResponse,
  CorrectionRulePayload,
} from './types'

type RawObject = Record<string, unknown>

export const CORRECTION_NODE_FALLBACK: CorrectionNodeOption[] = [
  { value: 'all', label: '全部节点' },
  { value: 'understand', label: '问题理解' },
  { value: 'gen_sql', label: '取数生成' },
  { value: 'gen_report', label: '报告回答' },
  { value: 'general_answer', label: '通用问答' },
  { value: 'config_answer', label: '配置指引' },
]

function normalizeCorrection(item: RawObject): CorrectionRuleItem {
  return {
    id: String(item.id ?? ''),
    user_id: String(item.user_id ?? ''),
    scope: String(item.scope ?? 'user'),
    trigger: String(item.trigger ?? ''),
    wrong_behavior: String(item.wrong_behavior ?? ''),
    correct_behavior: String(item.correct_behavior ?? ''),
    examples: String(item.examples ?? ''),
    target_node: String(item.target_node ?? 'all'),
    target_node_label: String(item.target_node_label ?? item.target_node ?? '全部节点'),
    enabled: Boolean(item.enabled ?? true),
    priority: Number(item.priority ?? 50),
    hit_count: Number(item.hit_count ?? 0),
    source: String(item.source ?? 'auto'),
    source_session_id: String(item.source_session_id ?? ''),
    source_request_id: String(item.source_request_id ?? ''),
    created_at: String(item.created_at ?? ''),
    updated_at: String(item.updated_at ?? ''),
    last_used_at: item.last_used_at ? String(item.last_used_at) : null,
    editable: Boolean(item.editable ?? true),
  }
}

export async function listCorrectionRules(): Promise<CorrectionRuleListResponse> {
  const { data } = await http.get<RawObject>('/corrections')
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  const nodes = Array.isArray(data.nodes) ? (data.nodes as RawObject[]) : []
  return {
    items: items.map(normalizeCorrection),
    count: Number(data.count ?? items.length),
    user_id: String(data.user_id ?? ''),
    can_manage_global: Boolean(data.can_manage_global),
    nodes: nodes.map((node) => ({
      value: String(node.value ?? 'all'),
      label: String(node.label ?? node.value ?? '全部节点'),
    })) as CorrectionNodeOption[],
  }
}

export async function createCorrectionRule(
  payload: CorrectionRulePayload,
): Promise<CorrectionRuleItem> {
  const { data } = await http.post<RawObject>('/corrections', payload)
  return normalizeCorrection(data)
}

export async function updateCorrectionRule(
  id: string,
  payload: CorrectionRulePayload,
): Promise<CorrectionRuleItem> {
  const { data } = await http.patch<RawObject>(`/corrections/${encodeURIComponent(id)}`, payload)
  return normalizeCorrection(data)
}

export async function deleteCorrectionRule(id: string): Promise<void> {
  await http.delete(`/corrections/${encodeURIComponent(id)}`)
}