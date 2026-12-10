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
})

const SETTINGS_TOKEN_KEY = 'ad-agent:settings-token'
const API_TOKEN_KEY = 'ad-agent:api-token'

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
  const apiToken = getApiToken()
  if (apiToken) config.headers.set('Authorization', `Bearer ${apiToken}`)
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
