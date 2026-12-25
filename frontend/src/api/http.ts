import axios from 'axios'

export class ApiError extends Error {
  readonly code: string
  readonly status?: number
  /** 服务端返回的 X-Request-Id，5xx 反馈问题时凭它定位日志 */
  readonly requestId?: string

  constructor(message: string, code: string, status?: number, requestId?: string) {
    super(message)
    this.name = 'ApiError'
    this.code = code
    this.status = status
    this.requestId = requestId
  }
}

/**
 * HTTP 状态码 → 面向用户的原因说明。
 * 仅在后端没给可读 detail（缺失或 Not Found 这类框架英文默认值）时使用，
 * 后端 HTTPException 自带的中文说明永远优先。
 */
const STATUS_HINTS: Record<number, string> = {
  400: '请求参数不正确，请检查输入后重试',
  401: '登录已过期或未登录，请重新登录',
  403: '没有访问权限：访问令牌无效或权限不足，可在「数据管理」页配置令牌',
  404: '接口不存在（HTTP 404）：后端可能还是未包含该功能的旧版本，请重启后端服务后重试',
  409: '与当前状态冲突，例如同名资源已存在',
  413: '上传内容超过大小限制',
  422: '请求参数校验未通过，请检查必填项与格式',
  429: '请求过于频繁，请稍后再试',
  500: '服务器内部错误，请稍后重试；若持续出现请凭追踪码反馈',
  502: '后端服务未就绪或正在重启，请稍后重试',
  503: '后端服务不可用（可能正在维护），请稍后重试',
  504: '网关超时：后端处理时间过长，请缩小查询范围后重试',
}

/** 框架/代理生成的英文默认 detail，视为“没有可读说明”走状态映射 */
const GENERIC_DETAILS = new Set(
  [
    'not found',
    'internal server error',
    'bad request',
    'unauthorized',
    'forbidden',
    'conflict',
    'payload too large',
    'unprocessable entity',
    'too many requests',
    'service unavailable',
    'gateway timeout',
  ].map((item) => ` ${item.toLowerCase()} `),
)

function isGenericDetail(text: string): boolean {
  return GENERIC_DETAILS.has(` ${text.trim().toLowerCase()} `)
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

/** 旧版本把令牌和账号信息放在 localStorage：升级后立即清掉，避免长期明文残留 */
const LEGACY_LOCAL_KEYS = [
  'ad-agent:auth-user',
  'ad-agent:auth-token',
  'ad-agent:settings-token',
  'ad-agent:api-token',
  'ad-agent:settings',
  'ad-agent:onboarding-seen:local',
  'ad-agent:pending-imported-table',
  'ad-agent:task-draft',
]
if (typeof window !== 'undefined') {
  try {
    for (const key of LEGACY_LOCAL_KEYS) window.localStorage.removeItem(key)
    // 旧版按用户 ID 存过 onboarding-seen:<id> 标记，已改存数据库偏好，启动时顺手清掉
    for (let i = window.localStorage.length - 1; i >= 0; i -= 1) {
      const key = window.localStorage.key(i) || ''
      if (key.startsWith('ad-agent:onboarding-seen:')) window.localStorage.removeItem(key)
    }
  } catch {
    /* localStorage 不可用时忽略 */
  }
}

function readSession(key: string): string {
  try {
    return window.sessionStorage.getItem(key) ?? ''
  } catch {
    return ''
  }
}

function writeSession(key: string, value: string): void {
  try {
    if (value) window.sessionStorage.setItem(key, value)
    else window.sessionStorage.removeItem(key)
  } catch {
    /* sessionStorage 不可用时忽略 */
  }
}

/** 是否已建立账号会话（Cookie 生效）。登录后不再依赖浏览器匿名 ID。 */
let accountSession = false
/** 后端是否启用了账号体系；启用后任何请求都不应再生成匿名设备 ID */
let accountAuthEnabled = false

export function setAccountAuthEnabled(enabled: boolean): void {
  accountAuthEnabled = enabled
  if (enabled) {
    try {
      window.localStorage.removeItem(USER_ID_KEY)
    } catch {
      /* localStorage 不可用时忽略 */
    }
  }
}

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

/**
 * 强制改密：账号带 must_change_password 标记（初始/弱口令、超管重置），
 * 后端在改密前拦截业务接口（403 + code）。广播后由 auth store 引导到账号安全页。
 */
export const MUST_CHANGE_PASSWORD_EVENT = 'ad-agent:must-change-password'

/**
 * 登录令牌兜底：仅当 HttpOnly Cookie 不可用时使用，放 sessionStorage
 * （刷新保留、关标签页即清），不再长期落 localStorage。
 */
export function getAuthToken(): string {
  return readSession(AUTH_TOKEN_KEY)
}

export function setAuthToken(token: string): void {
  writeSession(AUTH_TOKEN_KEY, token)
}

export function notifyAuthExpired(): void {
  try {
    window.dispatchEvent(new CustomEvent(AUTH_EXPIRED_EVENT))
  } catch {
    /* 非浏览器环境忽略 */
  }
}

/**
 * 统一的 401 会话失效处理：清本地令牌并广播过期事件。
 * SSE 走原生 fetch 不经过 axios 拦截器，流式 401 也要调用这里才能踢回登录页。
 */
export function handleAuthExpired(): void {
  setAuthToken('')
  setAccountSession(false)
  notifyAuthExpired()
}

export function getUserId(): string {
  // 登录后（或后端启用了账号体系时）身份由账号决定，不再生成/复用浏览器匿名 ID
  if (accountSession || accountAuthEnabled) return ''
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
  return readSession(SETTINGS_TOKEN_KEY)
}

export function setSettingsToken(token: string): void {
  writeSession(SETTINGS_TOKEN_KEY, token)
}

export function getApiToken(): string {
  return readSession(API_TOKEN_KEY)
}

export function setApiToken(token: string): void {
  writeSession(API_TOKEN_KEY, token)
}

http.interceptors.request.use((config) => {
  const token = getSettingsToken()
  if (token) config.headers.set('X-Settings-Token', token)
  // skipAuthHeader：探测 HttpOnly Cookie 会话是否可用时，不附带本地兜底令牌
  if (!config.skipAuthHeader) {
    const authToken = getAuthToken()
    if (authToken) config.headers.set('X-Auth-Token', authToken)
  }
  const apiToken = getApiToken()
  if (apiToken) config.headers.set('Authorization', `Bearer ${apiToken}`)
  const userId = getUserId()
  if (userId) config.headers.set('X-User-Id', userId)
  return config
})

interface RetriableConfig {
  __retried?: boolean
}

declare module 'axios' {
  export interface AxiosRequestConfig {
    /** 请求不附带 X-Auth-Token（仅用 HttpOnly Cookie 探测登录态） */
    skipAuthHeader?: boolean
    /** 401 只报错，不清理登录态、不广播过期事件（登录/注册/公开分享/探测请求用） */
    skipAuthExpired?: boolean
  }
}

/** 这些接口的 401 属于业务语义（密码错误/分享密码/静态配置），不能当作登录态失效 */
const AUTH_EXPIRED_SKIP_PREFIXES = ['/auth/login', '/auth/register', '/share/']

function isAuthExpiredSkipped(url: string | undefined): boolean {
  if (!url) return false
  const path = url.split('?')[0]
  return AUTH_EXPIRED_SKIP_PREFIXES.some((prefix) => path === prefix || path.startsWith(prefix))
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
      const config = error.config as
        | (RetriableConfig & { method?: string; url?: string; skipAuthExpired?: boolean })
        | undefined
      if (!error.response && config && config.method === 'get' && !config.__retried) {
        config.__retried = true
        return http.request(config)
      }

      const status = error.response?.status
      const payload = error.response?.data as { detail?: unknown; code?: unknown } | undefined
      const requestId = String(error.response?.headers?.['x-request-id'] ?? '').slice(0, 64)
      const code =
        typeof payload?.code === 'string'
          ? payload.code
          : status
            ? `HTTP_${status}`
            : 'NETWORK_ERROR'
      // 令牌/Cookie 失效（过期、被禁用、改密后旧 token 作废）：清掉本地令牌并广播一次。
      // 登录/注册/公开分享与显式探测请求的 401 是业务错误，不踢登录态。
      if (status === 401 && !config?.skipAuthExpired && !isAuthExpiredSkipped(config?.url)) {
        handleAuthExpired()
      }
      // 强制改密拦截：不清登录态，只广播引导用户去改密（后端已放行 /auth/* 与公开路径）
      if (status === 403 && code === 'must_change_password') {
        try {
          window.dispatchEvent(new CustomEvent(MUST_CHANGE_PASSWORD_EVENT))
        } catch {
          /* 非浏览器环境忽略 */
        }
      }
      const readable = detailText(payload?.detail)
      const useStatusHint = !readable || isGenericDetail(readable)
      let message: string
      if (!status) {
        message =
          error.code === 'ECONNABORTED'
            ? '请求超时，请稍后重试'
            : '无法连接后端服务，请确认服务已启动'
      } else if (useStatusHint) {
        message = STATUS_HINTS[status] ?? `请求失败（HTTP ${status}）`
      } else if (status === 422) {
        // pydantic 校验消息是英文（Field required 等），加中文前缀说明类别
        message = `参数校验未通过：${readable}`
      } else {
        message = readable
      }
      // 5xx 附追踪码：用户反馈时凭它在 trace 日志里精确定位这一次请求
      if (status !== undefined && status >= 500 && requestId) {
        message = `${message}（追踪码 ${requestId}）`
      }
      return Promise.reject(new ApiError(message, code, status, requestId || undefined))
    }
    return Promise.reject(error)
  },
)
