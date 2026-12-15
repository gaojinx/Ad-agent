import axios from 'axios'

export class ApiError extends Error {
  readonly code: string
  readonly status?: number

  constructor(message: string, code: string, status?: number) {
    super(message)
    this.name = 'ApiError'
    this.code = code
    this.status = status
  }
}

export const http = axios.create({
  baseURL: import.meta.env.VITE_API_BASE ?? '/api',
  timeout: 30_000,
  // 登录态优先走 HttpOnly Cookie，跨域部署时也要带上
  withCredentials: true,
})

const SETTINGS_TOKEN_KEY = 'ad-agent:settings-token'
const API_TOKEN_KEY = 'ad-agent:api-token'
const USER_ID_KEY = 'ad-agent:user-id'
const AUTH_TOKEN_KEY = 'ad-agent:auth-token'

/** 是否已建立账号会话（Cookie 生效）。登录后不再依赖浏览器匿名 ID。 */
let accountSession = false

export function setAccountSession(active: boolean): void {
  accountSession = active
  if (active) {
    try {
      window.localStorage.removeItem(USER_ID_KEY)
    } catch {
      /* localStorage 不可用时忽略 */
    }
  }
}

export function isAccountSession(): boolean {
  return accountSession
}

/** 未登录 / 令牌过期时广播，路由守卫与顶栏据此跳登录页 */
export const AUTH_EXPIRED_EVENT = 'ad-agent:auth-expired'

export function getAuthToken(): string {
  try {
    return window.localStorage.getItem(AUTH_TOKEN_KEY) ?? ''
  } catch {
    return ''
  }
}

export function setAuthToken(token: string): void {
  try {
    if (token) window.localStorage.setItem(AUTH_TOKEN_KEY, token)
    else window.localStorage.removeItem(AUTH_TOKEN_KEY)
  } catch {
    /* localStorage 不可用时忽略 */
  }
}

export function notifyAuthExpired(): void {
  try {
    window.dispatchEvent(new CustomEvent(AUTH_EXPIRED_EVENT))
  } catch {
    /* 非浏览器环境忽略 */
  }
}

export function getUserId(): string {
  // 登录后身份由账号决定，不再生成/复用浏览器匿名 ID
  if (accountSession) return ''
  try {
    const existing = window.localStorage.getItem(USER_ID_KEY)
    if (existing) return existing
    const created =
      typeof crypto !== 'undefined' && 'randomUUID' in crypto
        ? crypto.randomUUID()
        : `dev-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
    window.localStorage.setItem(USER_ID_KEY, created)
    return created
  } catch {
    return 'local'
  }
}

export function getSettingsToken(): string {
  try {
    return window.localStorage.getItem(SETTINGS_TOKEN_KEY) ?? ''
  } catch {
    return ''
  }
}

export function setSettingsToken(token: string): void {
  try {
    if (token) window.localStorage.setItem(SETTINGS_TOKEN_KEY, token)
    else window.localStorage.removeItem(SETTINGS_TOKEN_KEY)
  } catch {
    /* localStorage 不可用时忽略 */
  }
}

export function getApiToken(): string {
  try {
    return window.localStorage.getItem(API_TOKEN_KEY) ?? ''
  } catch {
    return ''
  }
}

export function setApiToken(token: string): void {
  try {
    if (token) window.localStorage.setItem(API_TOKEN_KEY, token)
    else window.localStorage.removeItem(API_TOKEN_KEY)
  } catch {
    /* localStorage 不可用时忽略 */
  }
}

http.interceptors.request.use((config) => {
  const token = getSettingsToken()
  if (token) config.headers.set('X-Settings-Token', token)
  const authToken = getAuthToken()
  if (authToken) config.headers.set('X-Auth-Token', authToken)
  const apiToken = getApiToken()
  if (apiToken) config.headers.set('Authorization', `Bearer ${apiToken}`)
  const userId = getUserId()
  if (userId) config.headers.set('X-User-Id', userId)
  return config
})

interface RetriableConfig {
  __retried?: boolean
}

/** FastAPI 422 的 detail 是数组，直接塞进 Error 会变成 "[object Object]" */
function detailText(detail: unknown): string {
  if (typeof detail === 'string') return detail.trim()
  if (Array.isArray(detail)) {
    return detail
      .map((item) => {
        if (typeof item === 'string') return item
        if (!item || typeof item !== 'object') return ''
        const record = item as { msg?: unknown; loc?: unknown }
        const message = typeof record.msg === 'string' ? record.msg : ''
        const location = Array.isArray(record.loc) ? record.loc.join('.') : ''
        if (message && location) return `${location}: ${message}`
        return message
      })
      .filter(Boolean)
      .join('；')
  }
  if (detail && typeof detail === 'object') {
    const record = detail as { msg?: unknown; detail?: unknown }
    if (typeof record.msg === 'string') return record.msg
    if (typeof record.detail === 'string') return record.detail
  }
  return ''
}

http.interceptors.response.use(
  (response) => response,
  (error: unknown) => {
    if (axios.isAxiosError(error)) {
      // GET 幂等请求：网络故障/超时时自动重试一次
      const config = error.config as (RetriableConfig & { method?: string }) | undefined
      if (!error.response && config && config.method === 'get' && !config.__retried) {
        config.__retried = true
        return http.request(config)
      }

      const status = error.response?.status
      const payload = error.response?.data as { detail?: unknown; code?: unknown } | undefined
      const code =
        typeof payload?.code === 'string'
          ? payload.code
          : status
            ? `HTTP_${status}`
            : 'NETWORK_ERROR'
      // 令牌/Cookie 失效（过期、被禁用、改密后旧 token 作废）：清掉本地令牌并广播一次
      if (status === 401 && code === 'unauthorized') {
        setAuthToken('')
        setAccountSession(false)
        notifyAuthExpired()
      }
      const message =
        detailText(payload?.detail) ||
        (error.code === 'ECONNABORTED'
          ? '请求超时，请稍后重试'
          : status
            ? `请求失败（HTTP ${status}）`
            : '无法连接后端服务，请确认服务已启动')
      return Promise.reject(new ApiError(message, code, status))
    }
    return Promise.reject(error)
  },
)
