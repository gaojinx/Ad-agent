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
  headers: { 'Content-Type': 'application/json' },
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
      const payload = error.response?.data as { detail?: string; code?: string } | undefined
      const code = payload?.code ?? (status ? `HTTP_${status}` : 'NETWORK_ERROR')
      const message =
        payload?.detail ??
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
