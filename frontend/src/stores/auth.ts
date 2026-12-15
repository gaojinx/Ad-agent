import { computed, ref } from 'vue'

import { defineStore } from 'pinia'

import {
  getAuthConfig,
  getCaptcha as apiGetCaptcha,
  getMe,
  login as apiLogin,
  logout as apiLogout,
  promoteSession,
} from '@/api/auth'
import {
  AUTH_EXPIRED_EVENT,
  getAuthToken,
  setAccountSession,
  setAuthToken,
} from '@/api/http'
import type { AuthUser, CaptchaResponse, LoginPayload } from '@/api/types'

function readStoredUser(): AuthUser | null {
  try {
    const raw = window.localStorage.getItem('ad-agent:auth-user')
    if (!raw) return null
    return JSON.parse(raw) as AuthUser
  } catch {
    return null
  }
}

function writeStoredUser(user: AuthUser | null): void {
  try {
    if (user) window.localStorage.setItem('ad-agent:auth-user', JSON.stringify(user))
    else window.localStorage.removeItem('ad-agent:auth-user')
  } catch {
    /* localStorage 不可用时忽略 */
  }
}

/**
 * 清掉本机与该账号绑定的对话缓存。
 *
 * 换账号后如果沿用同一份本地缓存，会把上一个账号的对话标题、消息带进新会话列表，
 * 属于跨账号串数据。服务端 chat_session / chat_turn 才是权威来源，登录后会重新同步，
 * 因此这里直接清空即可，不会真正丢数据。
 */
const USER_SCOPED_KEYS = [
  'ad-agent:conversations',
  'ad-agent:trash-conversations',
  'ad-agent:active-conversation',
  'ad-agent:notices',
  'ad-agent:notices-migrated',
  'ad-agent:deleted-sessions',
  'ad-agent:chat-history',
  'ad-agent:session-id',
]

function resetLocalUserData(): void {
  try {
    for (const key of USER_SCOPED_KEYS) window.localStorage.removeItem(key)
  } catch {
    /* localStorage 不可用时忽略 */
  }
}

/**
 * 账号状态：登录态优先由后端下发的 HttpOnly Cookie 承载，令牌不落本地存储；
 * 仅当 Cookie 不可用（跨站限制等）时才退回请求头令牌。
 * authEnabled=false 时整套登录逻辑自动跳过，单机模式照旧可用。
 */
export const useAuthStore = defineStore('auth', () => {
  const user = ref<AuthUser | null>(readStoredUser())
  const token = ref(getAuthToken())
  const sessionActive = ref(false)
  const authEnabled = ref(false)
  const configLoaded = ref(false)
  const checking = ref(false)

  const loggedIn = computed(() => {
    if (!authEnabled.value) return true
    return Boolean(token.value) || sessionActive.value
  })
  const isAdmin = computed(() => user.value?.role === 'admin')
  const displayName = computed(() => user.value?.username ?? '')

  async function loadConfig(): Promise<void> {
    try {
      const config = await getAuthConfig()
      authEnabled.value = config.auth_enabled
      // 后端关掉账号体系时，把本地登录痕迹清掉，避免旧令牌造成 401 抖动
      if (!config.auth_enabled) {
        clearSession()
      }
    } catch {
      authEnabled.value = false
    } finally {
      configLoaded.value = true
    }
  }

  async function fetchCaptcha(): Promise<CaptchaResponse> {
    return apiGetCaptcha()
  }

  async function login(payload: LoginPayload): Promise<void> {
    const result = await apiLogin(payload)
    // 换账号时先清掉上一账号留在本机的会话缓存，避免对话列表串号
    resetLocalUserData()
    user.value = result.user
    writeStoredUser(result.user)
    // 登录接口已下发 HttpOnly Cookie：先按 Cookie 会话处理，令牌不进本地存储
    token.value = ''
    setAuthToken('')
    sessionActive.value = true
    setAccountSession(true)
    try {
      const me = await getMe()
      user.value = me
      writeStoredUser(me)
    } catch {
      // Cookie 不可用时回退到请求头令牌，保证仍然能登录
      sessionActive.value = false
      setAccountSession(false)
      token.value = result.token
      setAuthToken(result.token)
    }
  }

  /** 校验登录态是否仍然有效（Cookie 过期、被禁用、改密都会失效） */
  async function refreshMe(): Promise<boolean> {
    if (!authEnabled.value) return true
    checking.value = true
    try {
      if (token.value) {
        // 旧版浏览器本地令牌：先换成 HttpOnly Cookie，成功后就地清除
        try {
          if (await promoteSession()) {
            token.value = ''
            setAuthToken('')
          }
        } catch {
          /* 旧令牌可能已失效，继续用令牌完成本次校验 */
        }
      }
      const me = await getMe()
      user.value = me
      sessionActive.value = true
      setAccountSession(true)
      writeStoredUser(me)
      return true
    } catch {
      clearSession()
      return false
    } finally {
      checking.value = false
    }
  }

  async function logout(): Promise<void> {
    try {
      await apiLogout()
    } catch {
      /* 后端不可达时本地登出依旧生效 */
    }
    clearSession()
  }

  function clearSession(): void {
    token.value = ''
    sessionActive.value = false
    user.value = null
    setAuthToken('')
    setAccountSession(false)
    writeStoredUser(null)
  }

  // 任意接口返回 401：登录态已失效，同步清理本地状态（路由守卫会跳登录页）
  if (typeof window !== 'undefined') {
    window.addEventListener(AUTH_EXPIRED_EVENT, () => {
      token.value = ''
      sessionActive.value = false
      user.value = null
      writeStoredUser(null)
    })
  }

  return {
    user,
    token,
    sessionActive,
    authEnabled,
    configLoaded,
    checking,
    loggedIn,
    isAdmin,
    displayName,
    loadConfig,
    fetchCaptcha,
    login,
    refreshMe,
    logout,
    clearSession,
  }
})