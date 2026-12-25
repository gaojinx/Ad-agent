import { computed, ref } from 'vue'

import { defineStore } from 'pinia'

import {
  getAuthConfig,
  getCaptcha as apiGetCaptcha,
  getMe,
  getMyCredits,
  login as apiLogin,
  logout as apiLogout,
  logoutAll as apiLogoutAll,
  promoteSession,
  register as apiRegister,
} from '@/api/auth'
import {
  AUTH_EXPIRED_EVENT,
  MUST_CHANGE_PASSWORD_EVENT,
  getAuthToken,
  setAccountAuthEnabled,
  setAccountSession,
  setAuthToken,
} from '@/api/http'
import type {
  AuthUser,
  CaptchaResponse,
  CreditUsage,
  LoginPayload,
  RegisterPayload,
} from '@/api/types'
import { clearChatLiveState } from '@/api/chat'
import { ROLE_LABELS, notifyCreditsUpdated } from '@/utils/credits'
import { markOnboardingPending } from '@/utils/onboarding'
import { usePreferencesStore } from '@/stores/preferences'

/**
 * 清掉旧版本留在本机的账号缓存与用户级数据。
 *
 * 账号资料改为只放内存，页面加载一律通过 HttpOnly Cookie 向 /auth/me 取；
 * 会话/回收站/通知以数据库为准，首次进入后从服务端拉取，不再依赖本地缓存。
 * 换账号时同时清空偏好 store，防止上一个账号的界面状态串到新账号。
 */
const LEGACY_USER_SCOPED_KEYS = [
  'ad-agent:auth-user',
  'ad-agent:auth-token',
  'ad-agent:conversations',
  'ad-agent:trash-conversations',
  'ad-agent:active-conversation',
  'ad-agent:notices',
  'ad-agent:notices-migrated',
  'ad-agent:deleted-sessions',
  'ad-agent:chat-history',
  'ad-agent:session-id',
  // 偏好类旧键（thinking-mode/sider-collapsed/dashboard-view/known-auto-skills/
  // notified-task-failures）不在这里清：登录后由偏好 store 迁入数据库并确认成功再删
  'ad-agent:task-draft',
  'ad-agent:pending-imported-table',
]

function resetLocalUserData(): void {
  try {
    for (const key of LEGACY_USER_SCOPED_KEYS) window.localStorage.removeItem(key)
    // 当前标签页的临时会话状态也不能跨账号残留（上次会话 id / 任务草稿 / 待导入表）
    for (const key of [
      'ad-agent:active-conversation',
      'ad-agent:task-draft',
      'ad-agent:pending-imported-table',
      'ad-agent:onboarding-pending',
    ]) {
      window.sessionStorage.removeItem(key)
    }
  } catch {
    /* 存储不可用时忽略 */
  }
  usePreferencesStore().reset('__switch__')
}

/**
 * 账号状态：登录态优先由后端下发的 HttpOnly Cookie 承载，令牌不落本地存储；
 * 仅当 Cookie 不可用（跨站限制等）时才退回请求头令牌。
 * authEnabled=false 时整套登录逻辑自动跳过，单机模式照旧可用。
 */
export const useAuthStore = defineStore('auth', () => {
  // 账号资料只保存在内存：刷新后通过 HttpOnly Cookie 调 /auth/me 从数据库重新拉取
  const user = ref<AuthUser | null>(null)
  const token = ref(getAuthToken())
  const sessionActive = ref(false)
  /** 本次页面生命周期内是否已向服务端核对过当前账号身份（防止 localStorage 残留旧角色） */
  const sessionValidated = ref(false)
  const authEnabled = ref(false)
  const configLoaded = ref(false)
  const checking = ref(false)
  // 登录页注册开关与积分口径（来自 /auth/config）
  const registerEnabled = ref(true)
  const registerBonusCredits = ref(10)
  const registerInviteRequired = ref(false)
  const tokensPerCredit = ref(10_000)
  const passwordMinLength = ref(6)
  const passwordRequireComplexity = ref(false)
  /** 本轮部署标识（/auth/config 下发）：仅用于标识部署版本，不再触发新手引导重弹 */
  const deployId = ref('')

  const loggedIn = computed(() => {
    if (!authEnabled.value) return true
    return Boolean(token.value) || sessionActive.value
  })
  // 管理员及以上：可进入设置、数据管理、团队管理
  const isAdmin = computed(() => user.value?.role === 'admin' || user.value?.role === 'super_admin')
  // 超级管理员：用户管理、分配积分与系统配置；AI 不限额度但用量照常记录
  const isSuperAdmin = computed(() => user.value?.role === 'super_admin')
  const displayName = computed(() => user.value?.username ?? '')
  const roleLabel = computed(() => (user.value ? ROLE_LABELS[user.value.role] : ''))
  /** 当前可用积分（超级管理员 / 单机模式不受限） */
  const credits = computed(() => Number(user.value?.credits ?? 0))
  const creditsExempt = computed(() => Boolean(user.value?.credits_exempt) || isSuperAdmin.value)
  /** 是否还有积分可用 AI（本地判断，最终以后端 402 拦截为准） */
  const hasCredits = computed(() => {
    if (!authEnabled.value || creditsExempt.value) return true
    return credits.value > 0
  })

  function updateStoredUser(patch: Partial<AuthUser>): void {
    if (!user.value) return
    user.value = { ...user.value, ...patch }
  }

  async function loadConfig(): Promise<void> {
    try {
      const config = await getAuthConfig()
      authEnabled.value = config.auth_enabled
      setAccountAuthEnabled(config.auth_enabled)
      registerEnabled.value = config.register_enabled !== false
      registerBonusCredits.value = Number(config.register_bonus_credits ?? 10)
      registerInviteRequired.value = Boolean(config.register_invite_required)
      tokensPerCredit.value = Number(config.tokens_per_credit ?? 10_000)
      passwordMinLength.value = Number(config.password_min_length ?? 6) || 6
      passwordRequireComplexity.value = Boolean(config.password_require_complexity)
      deployId.value = String(config.deploy_id ?? '')
      // 后端关掉账号体系时，把本地登录痕迹清掉，避免旧令牌造成 401 抖动
      if (!config.auth_enabled) {
        clearSession()
      }
      configLoaded.value = true
    } catch {
      // 拉取失败（后端未起/网络抖动）：按需要登录处理（fail-closed），且不标记 loaded——
      // 路由守卫下次导航会重试拉取。否则 authEnabled=false 会让 loggedIn 恒真、
      // 401 监听短路，整个应用静默停在无登录态的假单机模式
      authEnabled.value = true
      setAccountAuthEnabled(true)
    }
  }

  async function fetchCaptcha(): Promise<CaptchaResponse> {
    return apiGetCaptcha()
  }

  /** 登录 / 注册成功后的统一会话落地：优先 Cookie，Cookie 不可用时回退请求头令牌 */
  async function establishSession(result: { token: string; user: AuthUser }): Promise<void> {
    // 换账号时先清掉上一账号留在本机的会话缓存，避免对话列表串号
    resetLocalUserData()
    user.value = result.user
    sessionActive.value = true
    setAccountSession(true)
    // 先用 HttpOnly Cookie 验证会话（不带 X-Auth-Token）：成功说明 Cookie 可用，本地不落令牌
    try {
      const me = await getMe({ cookieOnly: true })
      user.value = me
      token.value = ''
      setAuthToken('')
      sessionValidated.value = true
      return
    } catch {
      /* Cookie 不可用（跨站/浏览器拒绝 Set-Cookie）：回退到 sessionStorage 令牌 */
    }
    token.value = result.token
    setAuthToken(result.token)
    sessionValidated.value = true
  }

  async function login(payload: LoginPayload): Promise<void> {
    const result = await apiLogin(payload)
    await establishSession(result)
    // 只在该账号第一次成功登录时安排新手指引，后续登录不再展示
    if (result.first_login) markOnboardingPending(user.value?.id || result.user.id)
  }

  /** 自助注册：默认普通用户并赠送注册积分，注册成功即登录 */
  async function register(payload: RegisterPayload): Promise<AuthUser> {
    const result = await apiRegister(payload)
    await establishSession(result)
    if (result.first_login !== false) markOnboardingPending(user.value?.id || result.user.id)
    return user.value ?? result.user
  }

  /** 本轮对话结束后的扣费明细：即时刷新本地余额，不必再请求一次 /auth/me */
  function applyCreditUsage(usage: CreditUsage | null | undefined): void {
    if (!usage || usage.exempt) return
    if (usage.credits === null || usage.credits === undefined) return
    updateStoredUser({
      credits: usage.credits,
      credit_tokens: usage.balance_tokens ?? undefined,
    })
    notifyCreditsUpdated({ credits: usage.credits, balance_tokens: usage.balance_tokens ?? undefined })
  }

  /** 主动刷新积分余额（顶栏弹层打开、分配积分后等） */
  async function refreshCredits(): Promise<void> {
    if (!authEnabled.value || !loggedIn.value || !user.value) return
    try {
      const data = await getMyCredits()
      updateStoredUser({
        credits: data.balance.credits,
        credit_tokens: data.balance.balance_tokens,
        credits_exempt: data.balance.exempt,
        total_used_credits: data.balance.total_used_credits,
      })
    } catch {
      /* 静默失败：保持本地缓存余额 */
    }
  }

  /** 校验登录态是否仍然有效（Cookie 过期、被禁用、改密都会失效） */
  async function refreshMe(): Promise<boolean> {
    if (!authEnabled.value) return true
    checking.value = true
    try {
      if (token.value) {
        // 旧版浏览器本地令牌：尝试换成 Cookie；只有「不带 Header」的 /auth/me 验证 Cookie
        // 真正可用后才清掉本地令牌，避免 Cookie 被浏览器拒绝时把唯一可用凭证删掉
        try {
          await promoteSession()
          const me = await getMe({ cookieOnly: true })
          token.value = ''
          setAuthToken('')
          user.value = me
          sessionActive.value = true
          setAccountSession(true)
          sessionValidated.value = true
          return true
        } catch {
          /* Cookie 不可用或旧令牌已失效：继续用本地令牌完成本次校验 */
        }
      }
      const me = await getMe()
      user.value = me
      sessionActive.value = true
      setAccountSession(true)
      sessionValidated.value = true
      return true
    } catch {
      clearSession()
      return false
    } finally {
      checking.value = false
    }
  }

  async function logout(): Promise<void> {
    // 先清掉后端的对话实时状态（进行中的回答/排队追问）：退出后不应在被重新登录时恢复
    await clearChatLiveState()
    try {
      await apiLogout()
    } catch {
      /* 后端不可达时本地登出依旧生效 */
    }
    clearSession()
  }

  /** 退出全部设备：让该账号在其他设备/浏览器上的登录态一并失效 */
  async function logoutAllDevices(): Promise<void> {
    await clearChatLiveState()
    try {
      await apiLogoutAll()
    } catch {
      /* 后端不可达时本地登出依旧生效 */
    }
    clearSession()
  }

  function clearSession(): void {
    token.value = ''
    sessionActive.value = false
    sessionValidated.value = false
    user.value = null
    setAuthToken('')
    setAccountSession(false)
    usePreferencesStore().reset('__logout__')
  }

  // 任意接口返回 401：登录态已失效，同步清理本地状态（路由守卫会跳登录页）
  if (typeof window !== 'undefined') {
    window.addEventListener(AUTH_EXPIRED_EVENT, () => {
      token.value = ''
      sessionActive.value = false
      sessionValidated.value = false
      user.value = null
    })

    // 强制改密：403 + must_change_password 时不清登录态，直接带到账号安全页改密；
    // 路由模块动态引入，避免 router → stores/auth → router 的静态循环依赖
    window.addEventListener(MUST_CHANGE_PASSWORD_EVENT, () => {
      import('@/router').then(({ default: router }) => {
        if (router.currentRoute.value.path !== '/settings/account') {
          void router.push('/settings/account')
        }
      })
    })
  }

  return {
    user,
    token,
    sessionActive,
    sessionValidated,
    authEnabled,
    configLoaded,
    checking,
    registerEnabled,
    registerBonusCredits,
    registerInviteRequired,
    tokensPerCredit,
    passwordMinLength,
    passwordRequireComplexity,
    deployId,
    loggedIn,
    isAdmin,
    isSuperAdmin,
    displayName,
    roleLabel,
    credits,
    creditsExempt,
    hasCredits,
    loadConfig,
    fetchCaptcha,
    login,
    register,
    refreshMe,
    logout,
    logoutAllDevices,
    clearSession,
    applyCreditUsage,
    refreshCredits,
  }
})