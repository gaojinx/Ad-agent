import type {
  AuthConfig,
  AuthUser,
  AuthUserCreatePayload,
  AuthUserUpdatePayload,
  CaptchaResponse,
  LoginPayload,
  LoginResponse,
} from './types'
import { http } from './http'

type RawObject = Record<string, unknown>

/** 后端是否启用了账号体系；失败时按“未启用”处理，避免把用户挡在登录页外 */
export async function getAuthConfig(): Promise<AuthConfig> {
  const { data } = await http.get<RawObject>('/auth/config', { timeout: 10_000 })
  return {
    auth_enabled: Boolean(data.auth_enabled),
    captcha_ttl_sec: Number(data.captcha_ttl_sec ?? 180),
    token_ttl_hours: Number(data.token_ttl_hours ?? 12),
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
  const role = raw.role === 'admin' ? 'admin' : 'user'
  return {
    id: String(raw.id ?? ''),
    username: String(raw.username ?? ''),
    role,
    status: raw.status === 'disabled' ? 'disabled' : 'active',
    created_at: String(raw.created_at ?? ''),
    last_login_at: String(raw.last_login_at ?? ''),
  }
}

export async function login(payload: LoginPayload): Promise<LoginResponse> {
  const { data } = await http.post<RawObject>('/auth/login', payload, { timeout: 20_000 })
  return {
    token: String(data.token ?? ''),
    user: normalizeUser((data.user ?? {}) as RawObject),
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

export async function getMe(): Promise<AuthUser> {
  const { data } = await http.get<RawObject>('/auth/me', { timeout: 10_000 })
  return normalizeUser((data.user ?? {}) as RawObject)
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
