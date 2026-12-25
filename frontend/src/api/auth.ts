import type {
  AuthConfig,
  AuthUser,
  AuthUserCreatePayload,
  AuthUserUpdatePayload,
  AuthRole,
  CaptchaResponse,
  CreditLogItem,
  CreditMeResponse,
  CreditMonthlySummary,
  LoginPayload,
  LoginResponse,
  MfaSetupResponse,
  OrgItem,
  RegisterPayload,
} from './types'
import { http } from './http'

type RawObject = Record<string, unknown>

const ROLES: AuthRole[] = ['super_admin', 'admin', 'user']

function normalizeRole(value: unknown): AuthRole {
  const role = String(value ?? '')
  // 旧数据只有 admin 一种管理员：按原管理员处理，避免被误降为普通用户
  return (ROLES as string[]).includes(role) ? (role as AuthRole) : 'user'
}

/** 后端是否启用了账号体系；失败时按“未启用”处理，避免把用户挡在登录页外 */
export async function getAuthConfig(): Promise<AuthConfig> {
  const { data } = await http.get<RawObject>('/auth/config', { timeout: 10_000 })
  return {
    auth_enabled: Boolean(data.auth_enabled),
    captcha_ttl_sec: Number(data.captcha_ttl_sec ?? 180),
    token_ttl_hours: Number(data.token_ttl_hours ?? 12),
    register_enabled: data.register_enabled === undefined ? true : Boolean(data.register_enabled),
    register_bonus_credits: Number(data.register_bonus_credits ?? 10),
    register_invite_required: Boolean(data.register_invite_required),
    tokens_per_credit: Number(data.tokens_per_credit ?? 10_000),
    password_min_length: Number(data.password_min_length ?? 6),
    password_require_complexity: Boolean(data.password_require_complexity),
    deploy_id: String(data.deploy_id ?? ''),
  }
}

export async function getCaptcha(): Promise<CaptchaResponse> {
  const { data } = await http.get<RawObject>('/auth/captcha', { timeout: 10_000 })
  return {
    captcha_id: String(data.captcha_id ?? ''),
    svg: String(data.svg ?? ''),
    expires_in: Number(data.expires_in ?? 180),
  }
}

function normalizeUser(raw: RawObject): AuthUser {
  return {
    id: String(raw.id ?? ''),
    username: String(raw.username ?? ''),
    role: normalizeRole(raw.role),
    status: raw.status === 'disabled' ? 'disabled' : 'active',
    created_at: String(raw.created_at ?? ''),
    last_login_at: String(raw.last_login_at ?? ''),
    credits: Number(raw.credits ?? 0),
    credit_tokens: Number(raw.credit_tokens ?? 0),
    credits_exempt: Boolean(raw.credits_exempt),
    total_used_credits: Number(raw.total_used_credits ?? 0),
    must_change_password: Boolean(raw.must_change_password),
    org_id: String(raw.org_id ?? 'default'),
    mfa_enabled: Boolean(raw.mfa_enabled),
  }
}

export async function login(payload: LoginPayload): Promise<LoginResponse> {
  const { data } = await http.post<RawObject>('/auth/login', payload, { timeout: 20_000 })
  return {
    token: String(data.token ?? ''),
    user: normalizeUser((data.user ?? {}) as RawObject),
    first_login: Boolean(data.first_login),
  }
}

/** 自助注册：默认普通用户，赠送注册积分，注册成功即视为已登录 */
export async function register(payload: RegisterPayload): Promise<LoginResponse> {
  const { data } = await http.post<RawObject>('/auth/register', payload, { timeout: 20_000 })
  return {
    token: String(data.token ?? ''),
    user: normalizeUser((data.user ?? {}) as RawObject),
    first_login: data.first_login === undefined ? true : Boolean(data.first_login),
  }
}

/** 把请求头里的旧令牌换成 HttpOnly Cookie，之后前端不再保存令牌 */
export async function promoteSession(): Promise<boolean> {
  const { data } = await http.post<RawObject>('/auth/session', undefined, { timeout: 10_000 })
  return Boolean(data.cookie)
}

export async function logout(): Promise<void> {
  await http.post('/auth/logout', undefined, { timeout: 8_000 })
}

/** 退出全部设备：后端提升令牌版本，其他设备/标签页的登录态立即失效 */
export async function logoutAll(): Promise<void> {
  await http.post('/auth/logout-all', undefined, { timeout: 8_000 })
}

export async function getMe(options?: { cookieOnly?: boolean }): Promise<AuthUser> {
  const config = options?.cookieOnly
    ? { timeout: 10_000, skipAuthHeader: true, skipAuthExpired: true }
    : { timeout: 10_000 }
  const { data } = await http.get<RawObject>('/auth/me', config)
  return normalizeUser((data.user ?? {}) as RawObject)
}

/** 本人修改密码：成功后旧登录态全部失效，需要重新登录 */
export async function changePassword(oldPassword: string, newPassword: string): Promise<void> {
  await http.post('/auth/password', { old_password: oldPassword, new_password: newPassword })
}

/** 当前账号积分余额 + 最近流水 */
export async function getMyCredits(limit = 20): Promise<CreditMeResponse> {
  const { data } = await http.get<RawObject>('/auth/credits/me', { params: { limit } })
  const balance = (data.balance ?? {}) as RawObject
  const logs = Array.isArray(data.logs) ? (data.logs as RawObject[]) : []
  return {
    balance: {
      user_id: String(balance.user_id ?? ''),
      tokens_per_credit: Number(balance.tokens_per_credit ?? 10_000),
      balance_tokens: Number(balance.balance_tokens ?? 0),
      credits: Number(balance.credits ?? 0),
      total_granted_credits: Number(balance.total_granted_credits ?? 0),
      total_used_credits: Number(balance.total_used_credits ?? 0),
      exempt: Boolean(balance.exempt),
      unlimited: Boolean(balance.unlimited),
      low_balance: Boolean(balance.low_balance),
      low_balance_threshold_credits: Number(balance.low_balance_threshold_credits ?? 0),
    },
    logs: logs.map(normalizeCreditLog),
    monthly: data.monthly ? normalizeMonthlySummary(data.monthly as RawObject) : undefined,
  }
}

function normalizeMonthlySummary(raw: RawObject): CreditMonthlySummary {
  const byModel = Array.isArray(raw.by_model) ? (raw.by_model as RawObject[]) : []
  const byUser = Array.isArray(raw.by_user) ? (raw.by_user as RawObject[]) : []
  return {
    month: String(raw.month ?? ''),
    user_id: String(raw.user_id ?? ''),
    spent_tokens: Number(raw.spent_tokens ?? 0),
    spent_credits: Number(raw.spent_credits ?? 0),
    prompt_tokens: Number(raw.prompt_tokens ?? 0),
    completion_tokens: Number(raw.completion_tokens ?? 0),
    calls: Number(raw.calls ?? 0),
    by_model: byModel.map((item) => ({
      model: String(item.model ?? ''),
      count: Number(item.count ?? 0),
      spent_tokens: Number(item.spent_tokens ?? 0),
      spent_credits: Number(item.spent_credits ?? 0),
      prompt_tokens: Number(item.prompt_tokens ?? 0),
      completion_tokens: Number(item.completion_tokens ?? 0),
      avg_weight: Number(item.avg_weight ?? 0),
    })),
    by_user: byUser.map((item) => ({
      user_id: String(item.user_id ?? ''),
      username: String(item.username ?? ''),
      count: Number(item.count ?? 0),
      spent_tokens: Number(item.spent_tokens ?? 0),
      spent_credits: Number(item.spent_credits ?? 0),
      prompt_tokens: Number(item.prompt_tokens ?? 0),
      completion_tokens: Number(item.completion_tokens ?? 0),
    })),
  }
}

/** 月度积分用量报表（按模型拆分）；超管查全站，普通账号只返回本人数据 */
export async function getCreditSummary(month = '', userId = ''): Promise<CreditMonthlySummary> {
  const params: RawObject = {}
  if (month) params.month = month
  if (userId) params.user_id = userId
  const { data } = await http.get<RawObject>('/auth/credits/summary', { params })
  return normalizeMonthlySummary(data)
}

function normalizeCreditLog(raw: RawObject): CreditLogItem {
  const kind = String(raw.kind ?? 'grant')
  return {
    id: String(raw.id ?? ''),
    user_id: String(raw.user_id ?? ''),
    user_name: String(raw.user_name ?? ''),
    kind: (kind === 'register' || kind === 'deduct' ? kind : 'grant') as CreditLogItem['kind'],
    delta_tokens: Number(raw.delta_tokens ?? 0),
    delta_credits: Number(raw.delta_credits ?? 0),
    balance_after: Number(raw.balance_after ?? 0),
    balance_after_credits: Number(raw.balance_after_credits ?? 0),
    operator_id: String(raw.operator_id ?? ''),
    operator_name: String(raw.operator_name ?? ''),
    note: String(raw.note ?? ''),
    request_id: String(raw.request_id ?? ''),
    created_at: String(raw.created_at ?? ''),
    model: String(raw.model ?? ''),
    prompt_tokens: Number(raw.prompt_tokens ?? 0),
    completion_tokens: Number(raw.completion_tokens ?? 0),
    weight: Number(raw.weight ?? 0),
  }
}

export async function listUsers(): Promise<AuthUser[]> {
  const { data } = await http.get<RawObject>('/auth/users')
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return items.map(normalizeUser)
}

export async function createUser(payload: AuthUserCreatePayload): Promise<AuthUser> {
  const { data } = await http.post<RawObject>('/auth/users', payload)
  return normalizeUser((data.user ?? {}) as RawObject)
}

export async function updateUser(
  userId: string,
  payload: AuthUserUpdatePayload,
): Promise<AuthUser> {
  const { data } = await http.patch<RawObject>(`/auth/users/${encodeURIComponent(userId)}`, payload)
  return normalizeUser((data.user ?? {}) as RawObject)
}

export async function deleteUser(userId: string): Promise<void> {
  await http.delete(`/auth/users/${encodeURIComponent(userId)}`)
}

/** 超级管理员分配（正数）或扣回（负数）积分 */
export async function grantCredits(
  userId: string,
  credits: number,
  note = '',
): Promise<AuthUser> {
  const { data } = await http.post<RawObject>(
    `/auth/users/${encodeURIComponent(userId)}/credits`,
    { credits, note },
  )
  return normalizeUser((data.user ?? {}) as RawObject)
}

/** 积分流水：超级管理员可查任意用户（userId 留空为全部），普通用户只能查自己 */
export async function getCreditLogs(userId = '', limit = 50): Promise<CreditLogItem[]> {
  const { data } = await http.get<RawObject>('/auth/credits/logs', {
    params: { user_id: userId, limit },
  })
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return items.map(normalizeCreditLog)
}
/** 组织列表（多租户基础）：登录用户可读 */
export async function getOrgs(): Promise<OrgItem[]> {
  const { data } = await http.get<RawObject>('/auth/orgs')
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return items.map((item) => ({
    id: String(item.id ?? ''),
    name: String(item.name ?? ''),
    created_at: String(item.created_at ?? ''),
    user_count: Number(item.user_count ?? 0),
  }))
}

/** 新建组织（仅超级管理员） */
export async function createOrg(name: string): Promise<OrgItem[]> {
  const { data } = await http.post<RawObject>('/auth/orgs', { name })
  const items = Array.isArray(data.items) ? (data.items as RawObject[]) : []
  return items.map((item) => ({
    id: String(item.id ?? ''),
    name: String(item.name ?? ''),
    created_at: String(item.created_at ?? ''),
    user_count: Number(item.user_count ?? 0),
  }))
}

/** 生成 TOTP 二次验证密钥（尚未启用，需用动态验证码确认） */
export async function mfaSetup(): Promise<MfaSetupResponse> {
  const { data } = await http.post<RawObject>('/auth/mfa/setup')
  return {
    secret: String(data.secret ?? ''),
    otpauth_uri: String(data.otpauth_uri ?? ''),
    manual_entry_key: String(data.manual_entry_key ?? ''),
  }
}

export async function mfaEnable(code: string): Promise<AuthUser> {
  const { data } = await http.post<RawObject>('/auth/mfa/enable', { code })
  return normalizeUser((data.user ?? {}) as RawObject)
}

export async function mfaDisable(code: string): Promise<AuthUser> {
  const { data } = await http.post<RawObject>('/auth/mfa/disable', { code })
  return normalizeUser((data.user ?? {}) as RawObject)
}

function normalizeOrgs(items: unknown): OrgItem[] {
  const list = Array.isArray(items) ? (items as RawObject[]) : []
  return list.map((item) => ({
    id: String(item.id ?? ''),
    name: String(item.name ?? ''),
    created_at: String(item.created_at ?? ''),
    user_count: Number(item.user_count ?? 0),
  }))
}

/** 重命名组织（仅超级管理员，默认组织不可改名） */
export async function renameOrg(orgId: string, name: string): Promise<OrgItem[]> {
  const { data } = await http.patch<RawObject>(`/auth/orgs/${encodeURIComponent(orgId)}`, { name })
  return normalizeOrgs(data.items)
}

/** 删除空组织（仅超级管理员） */
export async function deleteOrg(orgId: string): Promise<OrgItem[]> {
  const { data } = await http.delete<RawObject>(`/auth/orgs/${encodeURIComponent(orgId)}`)
  return normalizeOrgs(data.items)
}

/** 超级管理员重置某账号的二次验证 */
export async function resetUserMfa(userId: string): Promise<AuthUser> {
  const { data } = await http.post<RawObject>(
    `/auth/users/${encodeURIComponent(userId)}/mfa/reset`,
  )
  return normalizeUser((data.user ?? {}) as RawObject)
}
