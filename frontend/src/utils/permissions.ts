/**
 * 前后端共用的角色能力表（M05）。
 *
 * 页面动作不再各自判断角色，统一从这里取「当前账号能不能做这件事」，
 * 与后端接口鉴权（app/core/api_auth.py）保持同一口径：
 * - targetManage  → POST/PUT/DELETE /targets            （require_settings_token）
 * - digestManage  → PUT /reports/digest/*               （require_settings_token）
 * - knowledgeManage→ 知识库写库接口（require_admin，见下）
 * - skillTrash    → GET/POST/DELETE /skills/trash*       （require_settings_token）
 * - taskScript    → 任务脚本通道                          （require_super_admin）
 * - seeAllTasks   → 查看全部账号任务                        （管理员及以上）
 * - taskManage    → 立即执行定时任务 / 自动化与告警页写操作  （require_settings_token）
 *
 * 单机模式（未启用账号体系）本机即管理员，全部能力开放。
 */

export type Capability =
  | 'targetManage'
  | 'digestManage'
  | 'knowledgeManage'
  | 'skillTrash'
  | 'taskScript'
  | 'seeAllTasks'
  | 'taskManage'

/** 无权限时按钮禁用原因（tooltip / 提示文案统一从这里取，避免各页自造说法） */
export const CAPABILITY_LABELS: Record<Capability, string> = {
  targetManage: '管理投放目标',
  digestManage: '配置定时简报',
  knowledgeManage: '写入知识库',
  skillTrash: '管理技能回收站',
  taskScript: '任务脚本通道',
  seeAllTasks: '查看全部账号任务',
  taskManage: '管理自动化与告警',
}

const CAPABILITY_REASONS: Record<Capability, string> = {
  targetManage: '投放目标由管理员维护，当前账号只读',
  digestManage: '简报订阅与发送由管理员配置，当前账号只读',
  knowledgeManage: '知识库由管理员维护，普通用户不能覆盖全局知识',
  skillTrash: '技能回收站仅管理员可见',
  taskScript: '任务脚本会在服务端执行 Python，仅超级管理员可用',
  seeAllTasks: '仅管理员可查看全部账号任务',
  taskManage: '立即执行与自动化配置由管理员操作',
}

export function capabilityReason(capability: Capability): string {
  return CAPABILITY_REASONS[capability]
}

/** auth store 的最小形态：避免循环依赖，只要求用到字段存在 */
export interface AuthLike {
  authEnabled: boolean
  isAdmin: boolean
  isSuperAdmin: boolean
}

export function can(auth: AuthLike, capability: Capability): boolean {
  // 单机模式：本机即管理员，能力全开（后端此时各接口也只拦本机外访问）
  if (!auth.authEnabled) return true
  if (capability === 'taskScript') return auth.isSuperAdmin
  // 其余能力（目标/简报/知识库/技能回收站/看全部任务/自动化管理）均为管理员及以上
  return auth.isAdmin
}

/** 同时给出「是否可做」与「不可做时的原因」，按钮禁用态文案一次取全 */
export function canWithReason(
  auth: AuthLike,
  capability: Capability,
): { ok: boolean; reason: string } {
  return { ok: can(auth, capability), reason: capabilityReason(capability) }
}