<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'

import { Key, UserFilled } from '@element-plus/icons-vue'
import { useRoute, useRouter } from 'vue-router'

import { ApiError } from '@/api/http'
import type { CaptchaResponse } from '@/api/types'
import BrandMark from '@/components/common/BrandMark.vue'
import { useAuthStore } from '@/stores/auth'
import { usePreferencesStore } from '@/stores/preferences'
import { landingPath } from '@/utils/landing'
import { passwordPolicyError, passwordPolicyHint } from '@/utils/passwordPolicy'

const authStore = useAuthStore()
const preferences = usePreferencesStore()
const router = useRouter()
const route = useRoute()

const form = reactive({ username: '', password: '', confirmPassword: '', code: '', inviteCode: '', mfaCode: '' })
const captcha = ref<CaptchaResponse | null>(null)
const loading = ref(false)
const captchaLoading = ref(false)
/** 当前验证码的本地过期时间（毫秒）：有效期内登录/注册切换复用同一张，不再重复请求 */
const captchaExpiresAt = ref(0)
const errorText = ref('')
const mfaRequired = ref(false)
const cardRef = ref<HTMLElement | null>(null)
const auroraRef = ref<HTMLElement | null>(null)
const spotlightRef = ref<HTMLElement | null>(null)
const glassPointerRef = ref<HTMLElement | null>(null)
/** 标签页不可见时暂停背景动画，避免后台空耗 CPU/GPU */
const paused = ref(false)
/** 低配设备（核心数或内存偏低）自动降级：关闭部分装饰层，优先保证表单操作流畅 */
const lite = ref(false)
let pointerRaf = 0
let pendingPointer: { x: number; y: number } | null = null
let cardPointerRaf = 0
let pendingCardPointer: { x: number; y: number } | null = null
/** 登录 / 注册 两种模式共用同一张表单卡片 */
const mode = ref<'login' | 'register'>('login')

const capsid = computed(() => captcha.value?.captcha_id ?? '')
const isRegister = computed(() => mode.value === 'register')
const canRegister = computed(() => authStore.registerEnabled)
const inviteRequired = computed(() => authStore.registerInviteRequired)
const bonusCredits = computed(() => authStore.registerBonusCredits)
const noticeText = computed(() =>
  route.query.reason === 'password-changed' ? '密码已修改，请使用新密码重新登录' : '',
)
const registerHint = computed(() =>
  bonusCredits.value > 0 ? `注册即赠送 ${bonusCredits.value} 积分` : '',
)
const submitDisabled = computed(() => {
  if (loading.value || !form.username.trim() || !form.password || form.code.trim().length < 4) {
    return true
  }
  if (isRegister.value) {
    if (inviteRequired.value && !form.inviteCode.trim()) return true
    return (
      Boolean(
        passwordPolicyError(form.password, {
          minLength: authStore.passwordMinLength,
          requireComplexity: authStore.passwordRequireComplexity,
        }),
      ) || form.password !== form.confirmPassword
    )
  }
  if (mfaRequired.value && !/^\d{6}$/.test(form.mfaCode.trim())) return true
  return false
})

async function loadCaptcha(force = false): Promise<void> {
  if (captchaLoading.value) return
  const now = Date.now()
  // 未强制刷新且当前验证码仍在有效期内：直接复用，避免登录/注册来回切换刷爆验证码接口
  if (!force && captcha.value && now < captchaExpiresAt.value) return
  captchaLoading.value = true
  if (force || !captcha.value || now >= captchaExpiresAt.value) {
    form.code = ''
  }
  try {
    const next = await authStore.fetchCaptcha()
    captcha.value = next
    const ttlSec = Number(next.expires_in)
    captchaExpiresAt.value = Date.now() + (Number.isFinite(ttlSec) && ttlSec > 0 ? ttlSec : 180) * 1000
  } catch (error) {
    captcha.value = null
    captchaExpiresAt.value = 0
    errorText.value = error instanceof Error ? error.message : '验证码加载失败'
  } finally {
    captchaLoading.value = false
  }
}

function refreshCaptcha(): void {
  form.code = ''
  void loadCaptcha(true)
}

/** 卡片镜面高光跟随鼠标：rAF 合并到每帧一次，且变量只写在 .glass-pointer 自身（不写卡片根节点，避免自定义属性继承到整棵卡片子树触发大范围样式重算） */
function flushCardPointer(): void {
  cardPointerRaf = 0
  const point = pendingCardPointer
  const pointer = glassPointerRef.value
  if (!point || !pointer) return
  pointer.style.setProperty('--gx', `${point.x}px`)
  pointer.style.setProperty('--gy', `${point.y}px`)
}

function trackPointer(event: PointerEvent): void {
  const card = cardRef.value
  if (!card) return
  const rect = card.getBoundingClientRect()
  pendingCardPointer = { x: event.clientX - rect.left, y: event.clientY - rect.top }
  if (!cardPointerRaf) cardPointerRaf = window.requestAnimationFrame(flushCardPointer)
}

/** 整页指针位置：驱动背景聚光跟随鼠标 + 极光层轻微视差。
 *  直接在两个合成层上写 transform（rAF 合并到每帧一次），不走根节点 CSS 变量继承，避免鼠标移动时整页样式重算 */
function flushPagePointer(): void {
  pointerRaf = 0
  const point = pendingPointer
  if (!point) return
  const spotlight = spotlightRef.value
  const aurora = auroraRef.value
  if (spotlight) {
    spotlight.style.transform = `translate3d(${point.x}px, ${point.y}px, 0)`
  }
  if (aurora) {
    const px = ((point.x / window.innerWidth - 0.5) * -28).toFixed(1)
    const py = ((point.y / window.innerHeight - 0.5) * -22).toFixed(1)
    aurora.style.transform = `translate3d(${px}px, ${py}px, 0)`
  }
}

function trackPagePointer(event: PointerEvent): void {
  pendingPointer = { x: event.clientX, y: event.clientY }
  if (!pointerRaf) pointerRaf = window.requestAnimationFrame(flushPagePointer)
}

function resetPagePointer(): void {
  if (pointerRaf) {
    window.cancelAnimationFrame(pointerRaf)
    pointerRaf = 0
  }
  pendingPointer = null
  if (spotlightRef.value) spotlightRef.value.style.transform = ''
  if (auroraRef.value) auroraRef.value.style.transform = ''
}

/** 切换登录 / 注册：两个面板叠放在固定高度的舞台里，只切换激活状态（透明度 + 轻位移），卡片尺寸不变；
 *  不消耗验证码，有效期内复用当前验证码，过期才换新 */
function switchMode(next: 'login' | 'register'): void {
  if (loading.value || mode.value === next) return
  if (next === 'register' && !canRegister.value) return
  mode.value = next
  errorText.value = ''
  form.confirmPassword = ''
  if (next === 'register') {
    mfaRequired.value = false
    form.mfaCode = ''
  }
  if (captcha.value && Date.now() >= captchaExpiresAt.value) {
    void loadCaptcha(true)
  }
}

async function submit(): Promise<void> {
  if (submitDisabled.value || !captcha.value) return
  errorText.value = ''
  const username = form.username.trim()
  const captchaCode = form.code.trim().toUpperCase()
  if (isRegister.value) {
    const policyError = passwordPolicyError(form.password, {
      minLength: authStore.passwordMinLength,
      requireComplexity: authStore.passwordRequireComplexity,
    })
    if (policyError) {
      errorText.value = policyError
      return
    }
    if (form.password !== form.confirmPassword) {
      errorText.value = '两次输入的密码不一致'
      return
    }
  }
  loading.value = true
  try {
    if (isRegister.value) {
      await authStore.register({
        username,
        password: form.password,
        captcha_id: capsid.value,
        captcha_code: captchaCode,
        invite_code: form.inviteCode.trim(),
      })
    } else {
      await authStore.login({
        username,
        password: form.password,
        captcha_id: capsid.value,
        captcha_code: captchaCode,
        ...(mfaRequired.value ? { mfa_code: form.mfaCode.trim() } : {}),
      })
    }
    // 登录后按账号偏好进入默认首页（通用设置里可选）；带 redirect 参数时仍按参数跳转
    await preferences.load(true)
    const fallbackLanding = landingPath(preferences.prefs.default_page)
    // 默认/弱口令账号由后端强制改密（403 code=must_change_password，前端引导到账号安全页）；
    // AUTH_FORCE_PASSWORD_CHANGE=false 时退回仅顶栏「建议改密」提醒
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : fallbackLanding
    // 只接受站内绝对路径：用 URL 解析校验同源，拒绝 //evil.com、/\evil.com、
    // 以及 %09/%0A 等控制字符（浏览器会剥离后当协议相对地址跳外站）
    let safeRedirect = fallbackLanding
    try {
      if (redirect.startsWith('/') && !/[\u0000-\u001f\\]/.test(redirect)) {
        const parsed = new URL(redirect, window.location.origin)
        if (parsed.origin === window.location.origin && parsed.pathname.startsWith('/')) {
          safeRedirect = `${parsed.pathname}${parsed.search}${parsed.hash}`
        }
      }
    } catch {
      /* 非法地址回落 /chat */
    }
    // 整页重载而不是路由跳转：Pinia 里上一个账号的对话状态必须彻底丢弃
    window.location.replace(safeRedirect)
  } catch (error) {
    // 验证码一次性消费：业务失败后必须换一张，否则重试必然报“验证码错误”；
    // 若是 429 限流，请求尚未进入登录逻辑、验证码未被消费，不再追加验证码请求
    if (!(error instanceof ApiError && error.status === 429)) {
      refreshCaptcha()
    }
    errorText.value =
      error instanceof ApiError
        ? error.message
        : error instanceof Error
          ? error.message
          : isRegister.value
            ? '注册失败，请稍后重试'
            : '登录失败'
    if (!isRegister.value && /二次验证|动态验证码/.test(errorText.value)) {
      mfaRequired.value = true
    }
  } finally {
    loading.value = false
  }
}

function onVisibilityChange(): void {
  paused.value = document.hidden
}

onBeforeUnmount(() => {
  if (pointerRaf) window.cancelAnimationFrame(pointerRaf)
  if (cardPointerRaf) window.cancelAnimationFrame(cardPointerRaf)
  document.removeEventListener('visibilitychange', onVisibilityChange)
})

onMounted(async () => {
  const cores = navigator.hardwareConcurrency || 8
  const memory = (navigator as Navigator & { deviceMemory?: number }).deviceMemory ?? 8
  lite.value = cores <= 4 || memory <= 4
  paused.value = document.hidden
  document.addEventListener('visibilitychange', onVisibilityChange)
  await authStore.loadConfig()
  if (!authStore.authEnabled) {
    await preferences.load(true)
    await router.replace(landingPath(preferences.prefs.default_page))
    return
  }
  // 已有 Cookie 会话（无本地令牌）也要能直接进主界面
  if (await authStore.refreshMe()) {
    await preferences.load(true)
    window.location.replace(landingPath(preferences.prefs.default_page))
    return
  }
  await loadCaptcha()
})
</script>

<template>
  <div
    class="login-page"
    :class="{ 'is-paused': paused, 'is-lite': lite }"
    @pointermove="trackPagePointer"
    @pointerleave="resetPagePointer"
  >
    <!-- 固定背景层：独立成层并裁剪，卡片超出视口时页面可滚动而背景保持不动 -->
    <div class="login-bg" aria-hidden="true">
      <!-- 流动光晕背景：旋转极光 + 彩色光团 + 两道光幕 + 漂浮光点，随指针轻微视差 -->
      <div class="aurora" ref="auroraRef">
        <span class="swirl" />
        <span class="blob blob-1" />
        <span class="blob blob-2" />
        <span class="blob blob-3" />
        <span class="blob blob-4" />
        <span class="blob blob-5" />
        <span class="ribbon ribbon-1" />
        <span class="ribbon ribbon-2" />
        <span class="beam beam-1" />
        <span class="beam beam-2" />
        <span class="comet comet-1" />
        <span class="comet comet-2" />
        <span class="comet comet-3" />
      </div>
      <div class="grid" />
      <div class="spotlight" ref="spotlightRef" />
      <div class="sparks">
        <span v-for="n in 12" :key="n" class="spark" />
      </div>
      <div class="grain" />
      <!-- 卡片正后方的色光与旋转光环，透过玻璃被模糊后形成液态质感 -->
      <div class="halo" />
      <div class="halo-ring" />
      <div class="vignette" />
    </div>

    <!-- 液态玻璃卡片：平滑透镜边缘 + 镜面高光 + 细亮边，三层纯净叠加（无噪波扭曲，避免边缘出现不规则鼓包） -->
    <section ref="cardRef" class="login-card" @pointermove="trackPointer">
      <span class="glass-refract" aria-hidden="true" />
      <span class="glass-gloss" aria-hidden="true" />
      <span class="glass-rim" aria-hidden="true" />
      <span class="glass-pointer" ref="glassPointerRef" aria-hidden="true" />

      <header class="login-brand">
        <span class="login-mark" aria-hidden="true">
          <BrandMark :size="44" decorative />
        </span>
        <div class="brand-text">
          <h1>Ad Agent</h1>
          <p>短视频投放数据分析平台</p>
        </div>
        <ul class="brand-points">
          <li>自然语言取数，自动生成投放日报</li>
          <li>成本 / ROI 异常识别与定位</li>
          <li>会话、任务、反馈全部落库留痕</li>
        </ul>
      </header>

      <span class="login-rule" aria-hidden="true" />

      <form class="login-form" @submit.prevent="submit">
        <div v-if="canRegister" class="mode-tabs" role="tablist" aria-label="登录或注册">
          <button
            type="button"
            role="tab"
            class="mode-tab"
            :class="{ active: !isRegister }"
            :aria-selected="!isRegister"
            :disabled="loading"
            @click="switchMode('login')"
          >
            登录
          </button>
          <button
            type="button"
            role="tab"
            class="mode-tab"
            :class="{ active: isRegister }"
            :aria-selected="isRegister"
            :disabled="loading"
            @click="switchMode('register')"
          >
            注册
          </button>
          <span class="mode-thumb" :class="{ right: isRegister }" aria-hidden="true" />
        </div>

        <!-- 登录 / 注册两个面板叠放在同一网格单元里：卡片高度始终等于较高面板，切换只做透明度 + 位移，不触发卡片重排和背景重采样 -->
        <div class="form-stage">
          <!-- 登录面板 -->
          <div
            class="form-pane"
            :class="{ active: !isRegister }"
            :inert="isRegister"
            :aria-hidden="isRegister"
          >
            <label class="field">
              <span class="field-label">用户名</span>
              <el-input
                v-model="form.username"
                size="large"
                placeholder="请输入用户名"
                autocomplete="username"
                :prefix-icon="UserFilled"
              />
            </label>

            <label class="field">
              <span class="field-label">密码</span>
              <el-input
                v-model="form.password"
                type="password"
                size="large"
                show-password
                placeholder="请输入密码"
                autocomplete="current-password"
                :prefix-icon="Key"
                @keyup.enter="submit"
              />
            </label>

            <label v-if="mfaRequired" class="field mfa-field">
              <span class="field-label">动态验证码（手机验证器）</span>
              <el-input
                v-model="form.mfaCode"
                size="large"
                maxlength="6"
                inputmode="numeric"
                autocomplete="one-time-code"
                placeholder="请输入 6 位动态验证码"
                @keyup.enter="submit"
              />
            </label>

            <label class="field">
              <span class="field-label">验证码</span>
              <div class="captcha-row">
                <el-input
                  v-model="form.code"
                  size="large"
                  maxlength="4"
                  placeholder="4 位字符"
                  class="captcha-input"
                  @keyup.enter="submit"
                />
                <button
                  type="button"
                  class="captcha-box"
                  :class="{ loading: captchaLoading }"
                  title="看不清？点击刷新"
                  aria-label="刷新验证码"
                  @click="refreshCaptcha"
                >
                  <span v-if="captcha" class="captcha-svg" v-html="captcha.svg" />
                  <span v-else class="captcha-fallback">{{ captchaLoading ? '加载中' : '点击刷新' }}</span>
                </button>
              </div>
            </label>

            <p v-if="noticeText" class="login-notice">{{ noticeText }}</p>
            <p v-if="errorText && !isRegister" class="login-error">{{ errorText }}</p>

            <el-button
              type="primary"
              size="large"
              native-type="submit"
              class="login-submit"
              :loading="loading"
              :disabled="submitDisabled || isRegister"
            >
              登录
            </el-button>

            <footer class="login-foot">
              <span v-if="canRegister">
                还没有账号？
                <button
                  type="button"
                  class="login-link"
                  :disabled="loading"
                  @click="switchMode('register')"
                >
                  免费注册
                </button>
                <template v-if="bonusCredits > 0">，注册即送 {{ bonusCredits }} 积分</template>
              </span>
              <span v-else>账号由管理员分配，忘记密码请联系管理员重置</span>
            </footer>
          </div>

          <!-- 注册面板 -->
          <div
            class="form-pane"
            :class="{ active: isRegister }"
            :inert="!isRegister"
            :aria-hidden="!isRegister"
          >
            <label class="field">
              <span class="field-label">用户名</span>
              <el-input
                v-model="form.username"
                size="large"
                placeholder="2-64 个字符，支持中文、字母、数字"
                autocomplete="username"
                :prefix-icon="UserFilled"
              />
            </label>

            <label class="field">
              <span class="field-label">密码</span>
              <el-input
                v-model="form.password"
                type="password"
                size="large"
                show-password
                :placeholder="passwordPolicyHint({ minLength: authStore.passwordMinLength, requireComplexity: authStore.passwordRequireComplexity })"
                autocomplete="new-password"
                :prefix-icon="Key"
              />
            </label>

            <label class="field">
              <span class="field-label">确认密码</span>
              <el-input
                v-model="form.confirmPassword"
                type="password"
                size="large"
                show-password
                placeholder="请再次输入密码"
                autocomplete="new-password"
                :prefix-icon="Key"
                @keyup.enter="submit"
              />
            </label>

            <label v-if="inviteRequired" class="field">
              <span class="field-label">邀请码</span>
              <el-input
                v-model="form.inviteCode"
                size="large"
                placeholder="请输入管理员提供的邀请码"
                autocomplete="off"
                maxlength="64"
              />
            </label>

            <label class="field">
              <span class="field-label">验证码</span>
              <div class="captcha-row">
                <el-input
                  v-model="form.code"
                  size="large"
                  maxlength="4"
                  placeholder="4 位字符"
                  class="captcha-input"
                  @keyup.enter="submit"
                />
                <button
                  type="button"
                  class="captcha-box"
                  :class="{ loading: captchaLoading }"
                  title="看不清？点击刷新"
                  aria-label="刷新验证码"
                  @click="refreshCaptcha"
                >
                  <span v-if="captcha" class="captcha-svg" v-html="captcha.svg" />
                  <span v-else class="captcha-fallback">{{ captchaLoading ? '加载中' : '点击刷新' }}</span>
                </button>
              </div>
            </label>

            <p v-if="registerHint" class="login-register-tip">{{ registerHint }}</p>
            <p v-if="errorText && isRegister" class="login-error">{{ errorText }}</p>

            <el-button
              type="primary"
              size="large"
              native-type="submit"
              class="login-submit"
              :loading="loading"
              :disabled="submitDisabled || !isRegister"
            >
              注册并登录
            </el-button>

            <footer class="login-foot">
              <span v-if="canRegister">
                已有账号？
                <button
                  type="button"
                  class="login-link"
                  :disabled="loading"
                  @click="switchMode('login')"
                >
                  返回登录
                </button>
              </span>
              <span v-else>账号由管理员分配，忘记密码请联系管理员重置</span>
            </footer>
          </div>
        </div>
      </form>
    </section>
  </div>
</template>

<style scoped>
.mfa-field {
  animation: mfa-in 0.28s ease both;
}
@keyframes mfa-in {
  from { opacity: 0; transform: translateY(-4px); }
  to { opacity: 1; transform: translateY(0); }
}

.login-page {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  /* 固定为视口高度并在内部滚动：视口较矮（如 Windows 150% 缩放、手机弹出键盘）时仍能滚到注册按钮，不会裁掉 */
  height: 100vh;
  height: 100dvh;
  padding: 24px;
  overflow-x: hidden;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-width: none;
  -ms-overflow-style: none;
  background:
    radial-gradient(120% 120% at 12% 8%, #122347 0%, #080e21 46%, #04060e 100%),
    #04060e;
  color: #e8eefc;
  isolation: isolate;
}

.login-page::-webkit-scrollbar {
  display: none;
}

/* 背景装饰独立成层并裁剪：自身不产生额外滚动高度；卡片超出视口时可滚动页面查看底部按钮 */
.login-bg {
  position: absolute;
  inset: 0;
  z-index: 0;
  overflow: hidden;
  pointer-events: none;
}

/* ---------------- 流动光晕背景 ---------------- */
.aurora {
  position: absolute;
  inset: -12%;
  z-index: 0;
  pointer-events: none;
  /* 随鼠标轻微视差移动，让背景对指针有回应 */
  /* 视差 transform 由 trackPagePointer 直接写在内联样式上 */
  transform: translate3d(0, 0, 0);
  transition: transform 0.7s cubic-bezier(0.22, 1, 0.36, 1);
  will-change: transform;
}

/* 旋转极光：超大锥形渐变持续旋转，整片背景的色彩位置一直在流动 */
.swirl {
  position: absolute;
  left: 50%;
  top: 50%;
  width: 120vmax;
  height: 120vmax;
  margin: -60vmax 0 0 -60vmax;
  border-radius: 50%;
  background: conic-gradient(
    from 0deg,
    rgba(56, 189, 248, 0) 0deg,
    rgba(56, 189, 248, 0.72) 42deg,
    rgba(99, 102, 241, 0.62) 96deg,
    rgba(168, 85, 247, 0.66) 148deg,
    rgba(236, 72, 153, 0.42) 202deg,
    rgba(45, 212, 191, 0.56) 262deg,
    rgba(56, 189, 248, 0) 328deg,
    rgba(56, 189, 248, 0) 360deg
  );
  filter: blur(48px);
  opacity: 0.55;
  mix-blend-mode: screen;
  animation: swirl-spin 15s linear infinite;
  will-change: transform;
}

@keyframes swirl-spin {
  to {
    transform: rotate(360deg);
  }
}

.blob {
  position: absolute;
  border-radius: 50%;
  filter: blur(34px);
  will-change: transform, opacity;
}

.blob-1 {
  width: 52vw;
  height: 52vw;
  left: -8%;
  top: -14%;
  background: radial-gradient(circle at 40% 40%, rgba(34, 211, 238, 0.8) 0%, rgba(56, 189, 248, 0.46) 34%, rgba(56, 189, 248, 0) 68%);
  animation: drift-a 9s ease-in-out infinite;
}

.blob-2 {
  width: 48vw;
  height: 48vw;
  right: -10%;
  top: -2%;
  background: radial-gradient(circle at 50% 50%, rgba(99, 102, 241, 0.72) 0%, rgba(139, 92, 246, 0.42) 36%, rgba(139, 92, 246, 0) 68%);
  animation: drift-b 11s ease-in-out infinite;
}

.blob-3 {
  width: 44vw;
  height: 44vw;
  left: 12%;
  bottom: -24%;
  background: radial-gradient(circle at 48% 48%, rgba(45, 212, 191, 0.64) 0%, rgba(16, 185, 129, 0.36) 38%, rgba(16, 185, 129, 0) 70%);
  animation: drift-c 10s ease-in-out infinite;
}

.blob-4 {
  width: 40vw;
  height: 40vw;
  right: 2%;
  bottom: -18%;
  background: radial-gradient(circle at 50% 50%, rgba(232, 121, 249, 0.6) 0%, rgba(217, 70, 239, 0.34) 40%, rgba(217, 70, 239, 0) 70%);
  animation: drift-d 12s ease-in-out infinite;
}

.blob-5 {
  width: 26vw;
  height: 26vw;
  left: 40%;
  top: 40%;
  background: radial-gradient(circle at 50% 50%, rgba(251, 146, 60, 0.46) 0%, rgba(244, 114, 182, 0.24) 42%, rgba(244, 114, 182, 0) 70%);
  animation: drift-e 7.5s ease-in-out infinite;
}

@keyframes drift-a {
  0%,
  100% {
    transform: translate3d(0, 0, 0) scale(1);
  }
  33% {
    transform: translate3d(15vw, 9vh, 0) scale(1.2);
  }
  66% {
    transform: translate3d(4vw, 18vh, 0) scale(0.94);
  }
}

@keyframes drift-b {
  0%,
  100% {
    transform: translate3d(0, 0, 0) scale(1);
  }
  33% {
    transform: translate3d(-17vw, 12vh, 0) scale(1.18);
  }
  66% {
    transform: translate3d(-6vw, 24vh, 0) scale(1.04);
  }
}

@keyframes drift-c {
  0%,
  100% {
    transform: translate3d(0, 0, 0) scale(1);
  }
  33% {
    transform: translate3d(19vw, -15vh, 0) scale(1.16);
  }
  66% {
    transform: translate3d(31vw, 2vh, 0) scale(0.96);
  }
}

@keyframes drift-d {
  0%,
  100% {
    transform: translate3d(0, 0, 0) scale(1);
  }
  33% {
    transform: translate3d(-15vw, -17vh, 0) scale(1.22);
  }
  66% {
    transform: translate3d(-24vw, 6vh, 0) scale(1.02);
  }
}

@keyframes drift-e {
  0%,
  100% {
    transform: translate3d(0, 0, 0) scale(0.92);
    opacity: 0.55;
  }
  50% {
    transform: translate3d(10vw, -12vh, 0) scale(1.18);
    opacity: 0.95;
  }
}

/* 两道光幕：斜向长条色带来回扫过画面 */
.ribbon {
  position: absolute;
  height: 16vh;
  border-radius: 999px;
  filter: blur(18px);
  will-change: transform, opacity;
}

.ribbon-1 {
  left: -25vw;
  top: 16%;
  width: 150vw;
  background: linear-gradient(
    90deg,
    transparent 0%,
    rgba(56, 189, 248, 0) 8%,
    rgba(56, 189, 248, 0.4) 30%,
    rgba(167, 139, 250, 0.48) 48%,
    rgba(244, 114, 182, 0.36) 64%,
    transparent 88%
  );
  animation: ribbon-flow-1 7s ease-in-out infinite;
}

.ribbon-2 {
  right: -30vw;
  bottom: 12%;
  width: 150vw;
  background: linear-gradient(
    90deg,
    transparent 0%,
    rgba(45, 212, 191, 0) 6%,
    rgba(45, 212, 191, 0.34) 28%,
    rgba(99, 102, 241, 0.42) 50%,
    rgba(217, 70, 239, 0.36) 68%,
    transparent 90%
  );
  animation: ribbon-flow-2 9s ease-in-out infinite;
}

@keyframes ribbon-flow-1 {
  0%,
  100% {
    transform: translate3d(-26vw, 5vh, 0) rotate(-12deg) scaleY(0.85);
    opacity: 0.5;
  }
  50% {
    transform: translate3d(18vw, -4vh, 0) rotate(-8deg) scaleY(1.2);
    opacity: 0.92;
  }
}

@keyframes ribbon-flow-2 {
  0%,
  100% {
    transform: translate3d(26vw, -5vh, 0) rotate(10deg) scaleY(0.9);
    opacity: 0.5;
  }
  50% {
    transform: translate3d(-18vw, 4vh, 0) rotate(6deg) scaleY(1.22);
    opacity: 0.88;
  }
}

/* 扫过的光幕：两片带明确边缘的斜向极光窗帘，速度更快、位移更大，肉眼能明显看到从一侧扫到另一侧 */
.beam {
  position: absolute;
  top: -45vh;
  left: 0;
  width: 36vw;
  height: 190vh;
  border-radius: 999px;
  pointer-events: none;
  filter: blur(26px);
  will-change: transform, opacity;
}

.beam-1 {
  background: linear-gradient(
    90deg,
    transparent 0%,
    rgba(56, 189, 248, 0.34) 30%,
    rgba(167, 139, 250, 0.46) 52%,
    rgba(244, 114, 182, 0.26) 68%,
    transparent 92%
  );
  animation: beam-sweep-1 8s ease-in-out infinite;
}

.beam-2 {
  background: linear-gradient(
    90deg,
    transparent 0%,
    rgba(45, 212, 191, 0.34) 28%,
    rgba(99, 102, 241, 0.46) 50%,
    rgba(125, 211, 252, 0.28) 70%,
    transparent 92%
  );
  animation: beam-sweep-2 10.5s ease-in-out infinite;
  animation-delay: -4.2s;
}

@keyframes beam-sweep-1 {
  0% {
    transform: translate3d(-52vw, 0, 0) rotate(18deg) scaleX(0.85);
    opacity: 0;
  }
  16% {
    opacity: 0.88;
  }
  82% {
    opacity: 0.82;
  }
  100% {
    transform: translate3d(96vw, 0, 0) rotate(18deg) scaleX(1.1);
    opacity: 0;
  }
}

@keyframes beam-sweep-2 {
  0% {
    transform: translate3d(96vw, 0, 0) rotate(-16deg) scaleX(1.05);
    opacity: 0;
  }
  16% {
    opacity: 0.82;
  }
  82% {
    opacity: 0.78;
  }
  100% {
    transform: translate3d(-52vw, 0, 0) rotate(-16deg) scaleX(0.85);
    opacity: 0;
  }
}

/* 流星状光束：几道细长流光沿对角线划过画面，提供清晰的运动线索 */
.comet {
  position: absolute;
  left: 0;
  top: 0;
  width: 220px;
  height: 2px;
  border-radius: 999px;
  pointer-events: none;
  background: linear-gradient(
    90deg,
    rgba(125, 211, 252, 0) 0%,
    rgba(125, 211, 252, 0.65) 55%,
    rgba(255, 255, 255, 0.95) 92%,
    #fff 100%
  );
  box-shadow:
    0 0 12px rgba(125, 211, 252, 0.9),
    0 0 26px rgba(129, 140, 248, 0.55);
  opacity: 0;
  will-change: transform, opacity;
}

.comet-1 {
  animation: comet-run-1 6.5s linear infinite;
  animation-delay: -1.2s;
}

.comet-2 {
  animation: comet-run-2 8.5s linear infinite;
  animation-delay: -4.6s;
}

.comet-3 {
  animation: comet-run-3 7.2s linear infinite;
  animation-delay: -3s;
}

@keyframes comet-run-1 {
  0% {
    transform: translate3d(-20vw, 78vh, 0) rotate(-24deg) scaleX(0.35);
    opacity: 0;
  }
  8% {
    opacity: 0.95;
  }
  55% {
    opacity: 0.85;
  }
  100% {
    transform: translate3d(98vw, 14vh, 0) rotate(-24deg) scaleX(1);
    opacity: 0;
  }
}

@keyframes comet-run-2 {
  0% {
    transform: translate3d(-18vw, 18vh, 0) rotate(22deg) scaleX(0.4);
    opacity: 0;
  }
  9% {
    opacity: 0.85;
  }
  52% {
    opacity: 0.75;
  }
  100% {
    transform: translate3d(98vw, 82vh, 0) rotate(22deg) scaleX(1);
    opacity: 0;
  }
}

@keyframes comet-run-3 {
  0% {
    transform: translate3d(8vw, 98vh, 0) rotate(-18deg) scaleX(0.3);
    opacity: 0;
  }
  9% {
    opacity: 0.8;
  }
  50% {
    opacity: 0.7;
  }
  100% {
    transform: translate3d(102vw, 46vh, 0) rotate(-18deg) scaleX(0.95);
    opacity: 0;
  }
}

/* 科技感网格：缓慢斜向平移，径向淡出避免抢卡片 */
.grid {
  position: absolute;
  inset: -100px;
  z-index: 0;
  pointer-events: none;
  opacity: 0.55;
  background-image:
    linear-gradient(rgba(125, 211, 252, 0.16) 1px, transparent 1px),
    linear-gradient(90deg, rgba(125, 211, 252, 0.16) 1px, transparent 1px);
  background-size: 56px 56px;
  -webkit-mask-image: radial-gradient(ellipse 72% 64% at 50% 46%, #000 0%, transparent 78%);
  mask-image: radial-gradient(ellipse 72% 64% at 50% 46%, #000 0%, transparent 78%);
  /* 用 transform 平移整层网格（合成层动画），替代 background-position 每帧重绘整屏 */
  animation: grid-pan 9s linear infinite;
  will-change: transform;
}

@keyframes grid-pan {
  from {
    transform: translate3d(0, 0, 0);
  }
  to {
    transform: translate3d(56px, 56px, 0);
  }
}

/* 跟随鼠标的聚光：指针移到哪里，哪里的背景就亮起一片冷光 */
.spotlight {
  position: absolute;
  left: 0;
  top: 0;
  width: 920px;
  height: 920px;
  margin: -460px 0 0 -460px;
  z-index: 1;
  pointer-events: none;
  mix-blend-mode: screen;
  background: radial-gradient(
    circle,
    rgba(125, 211, 252, 0.17) 0%,
    rgba(129, 140, 248, 0.08) 38%,
    transparent 68%
  );
  /* 用 transform 移动已经绘制好的光斑图层（由 trackPagePointer 直接写内联 transform），指针移动时不再重绘整屏径向渐变 */
  transform: translate3d(64vw, 36vh, 0);
  will-change: transform;
}

/* 漂浮光点：从底部缓缓上升并轻微左右摆动 */
.sparks {
  position: absolute;
  inset: 0;
  z-index: 1;
  pointer-events: none;
  overflow: hidden;
}

.spark {
  position: absolute;
  bottom: -4%;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: radial-gradient(circle, rgba(255, 255, 255, 0.98) 0%, rgba(125, 211, 252, 0.9) 38%, rgba(125, 211, 252, 0) 72%);
  box-shadow: 0 0 14px rgba(125, 211, 252, 0.95);
  opacity: 0;
  animation: rise 9s linear infinite;
  will-change: transform, opacity;
}

.spark:nth-child(1) { left: 6%; --sx: 42px; animation-duration: 9s; animation-delay: 0s; }
.spark:nth-child(2) { left: 14%; --sx: -34px; animation-duration: 11s; animation-delay: -4s; width: 4px; height: 4px; }
.spark:nth-child(3) { left: 24%; --sx: 50px; animation-duration: 8s; animation-delay: -2s; }
.spark:nth-child(4) { left: 36%; --sx: -40px; animation-duration: 12s; animation-delay: -7s; width: 6px; height: 6px; }
.spark:nth-child(5) { left: 47%; --sx: 32px; animation-duration: 10s; animation-delay: -5s; }
.spark:nth-child(6) { left: 56%; --sx: -46px; animation-duration: 11.5s; animation-delay: -8s; width: 4px; height: 4px; }
.spark:nth-child(7) { left: 66%; --sx: 38px; animation-duration: 8.5s; animation-delay: -3s; }
.spark:nth-child(8) { left: 74%; --sx: -30px; animation-duration: 10.5s; animation-delay: -6s; width: 6px; height: 6px; }
.spark:nth-child(9) { left: 83%; --sx: 44px; animation-duration: 9s; animation-delay: -1.5s; }
.spark:nth-child(10) { left: 91%; --sx: -36px; animation-duration: 12s; animation-delay: -9s; width: 4px; height: 4px; }
.spark:nth-child(11) { left: 29%; --sx: -26px; animation-duration: 12.5s; animation-delay: -10s; }
.spark:nth-child(12) { left: 60%; --sx: 46px; animation-duration: 9.5s; animation-delay: -7s; width: 7px; height: 7px; }

@keyframes rise {
  0% {
    transform: translate3d(0, 0, 0) scale(0.6);
    opacity: 0;
  }
  12% {
    opacity: 0.9;
  }
  80% {
    opacity: 0.65;
  }
  100% {
    transform: translate3d(var(--sx, 24px), -106vh, 0) scale(1.1);
    opacity: 0;
  }
}

.grain {
  position: absolute;
  inset: 0;
  z-index: 1;
  pointer-events: none;
  opacity: 0.05;
  mix-blend-mode: overlay;
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='140' height='140'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.85' numOctaves='3'/%3E%3C/filter%3E%3Crect width='140' height='140' filter='url(%23n)'/%3E%3C/svg%3E");
}


/* 卡片后方色光：透过玻璃被模糊、被边缘折射 */
.halo {
  position: absolute;
  z-index: 1;
  width: min(780px, 88vw);
  height: min(780px, 88vw);
  border-radius: 50%;
  pointer-events: none;
  filter: blur(44px);
  background:
    radial-gradient(circle at 34% 30%, rgba(56, 189, 248, 0.38), transparent 56%),
    radial-gradient(circle at 70% 64%, rgba(139, 92, 246, 0.38), transparent 58%),
    radial-gradient(circle at 50% 86%, rgba(45, 212, 191, 0.26), transparent 60%);
  animation: halo-breathe 6s ease-in-out infinite;
  will-change: transform, opacity;
}

@keyframes halo-breathe {
  0%,
  100% {
    transform: scale(0.93) translateY(6px) rotate(-6deg);
    opacity: 0.7;
  }
  50% {
    transform: scale(1.08) translateY(-8px) rotate(6deg);
    opacity: 0.85;
  }
}

/* 卡片背后旋转的椭圆光环：色光绕着玻璃边缘流动 */
.halo-ring {
  position: absolute;
  z-index: 1;
  width: min(780px, 90vw);
  height: min(480px, 62vw);
  border-radius: 50%;
  pointer-events: none;
  background: conic-gradient(
    from 0deg,
    rgba(56, 189, 248, 0) 0deg,
    rgba(56, 189, 248, 0.78) 55deg,
    rgba(167, 139, 250, 0.78) 130deg,
    rgba(56, 189, 248, 0) 200deg,
    rgba(45, 212, 191, 0.62) 272deg,
    rgba(56, 189, 248, 0) 340deg
  );
  filter: blur(34px);
  opacity: 0.56;
  mix-blend-mode: screen;
  animation: halo-spin 10s linear infinite;
  will-change: transform;
}

@keyframes halo-spin {
  to {
    transform: rotate(360deg);
  }
}

/* 四周暗角：把视线收到中间的玻璃卡片上 */
.vignette {
  position: absolute;
  inset: 0;
  z-index: 1;
  pointer-events: none;
  background:`n    radial-gradient(ellipse 62% 58% at 50% 47%, rgba(4, 8, 20, 0.38) 0%, rgba(4, 8, 20, 0.3) 46%, rgba(3, 6, 16, 0.62) 100%);
}

/* ---------------- 液态玻璃卡片（Apple / 鸿蒙液态玻璃风格：纯净圆角 + 平滑透镜边缘 + 镜面高光） ---------------- */
.login-card {
  position: relative;
  flex: 0 0 auto;
  margin: auto;
  width: min(760px, 94vw);
  padding: 34px 42px 26px;
  border-radius: 32px;
  display: grid;
  grid-template-columns: minmax(0, 1fr) 1px minmax(0, 1.02fr);
  grid-template-rows: 1fr auto;
  column-gap: 40px;
  z-index: 2;
  /* 高透玻璃：薄层冷白反光 + 轻烟色底，背后流动色场自然透出 */
  background:
    linear-gradient(
      140deg,
      rgba(255, 255, 255, 0.17) 0%,
      rgba(255, 255, 255, 0.06) 24%,
      rgba(255, 255, 255, 0.02) 52%,
      rgba(255, 255, 255, 0.075) 100%
    ),
    rgba(6, 12, 26, 0.3);
  /* 均匀柔和的磨砂通透感（8px 半径兼顾玻璃质感与每帧采样成本） */
  backdrop-filter: blur(8px) saturate(172%) brightness(0.94) contrast(1.03);
  -webkit-backdrop-filter: blur(8px) saturate(172%) brightness(0.94) contrast(1.03);
  /* 液态玻璃厚度：柔和外投影 + 顶部内壁高光与底部冷色回光 */
  box-shadow:
    0 28px 70px rgba(2, 6, 23, 0.5),
    0 8px 24px rgba(2, 6, 23, 0.28),
    0 0 0 1px rgba(255, 255, 255, 0.08),
    inset 0 1px 0 rgba(255, 255, 255, 0.55),
    inset 0 0 28px rgba(255, 255, 255, 0.07),
    inset 0 20px 36px -26px rgba(255, 255, 255, 0.34),
    inset 0 -22px 40px -30px rgba(125, 211, 252, 0.3);
  animation: card-in 0.55s cubic-bezier(0.2, 0.8, 0.2, 1);
}

/* 平滑透镜边缘：内缘 16px 环带轻微提亮增饱和，让流动色彩在边缘像被厚玻璃聚拢；无噪波形变，边缘干净连续 */
.glass-refract {
  position: absolute;
  inset: 0;
  z-index: 2;
  border-radius: inherit;
  padding: 16px;
  pointer-events: none;
  backdrop-filter: blur(1.4px) saturate(205%) brightness(1.15) contrast(1.05);
  -webkit-backdrop-filter: blur(1.4px) saturate(205%) brightness(1.15) contrast(1.05);
  -webkit-mask:
    linear-gradient(#000 0 0) content-box,
    linear-gradient(#000 0 0);
  mask:
    linear-gradient(#000 0 0) content-box,
    linear-gradient(#000 0 0);
  -webkit-mask-composite: xor;
  mask-composite: exclude;
}

/* 镜面高光：左上柔和的液态主高光 + 右下浅冷色回光，过渡平滑无边界 */
.glass-gloss {
  position: absolute;
  inset: 0;
  z-index: 2;
  border-radius: inherit;
  overflow: hidden;
  pointer-events: none;
}

.glass-gloss::before {
  content: '';
  position: absolute;
  inset: 0;
  border-radius: inherit;
  background:
    radial-gradient(
      120% 90% at 8% -12%,
      rgba(255, 255, 255, 0.34) 0%,
      rgba(255, 255, 255, 0.12) 22%,
      transparent 52%
    ),
    radial-gradient(
      92% 82% at 98% 108%,
      rgba(147, 197, 253, 0.24) 0%,
      rgba(196, 181, 253, 0.1) 34%,
      transparent 62%
    );
}

/* 顶部内缘薄亮线：沿圆角平滑收尾，模拟光源在玻璃倒角上的细窄反光 */
.glass-gloss::after {
  content: '';
  position: absolute;
  inset: 0;
  border-radius: inherit;
  padding: 1px;
  background: linear-gradient(
    180deg,
    rgba(255, 255, 255, 0.72) 0%,
    rgba(255, 255, 255, 0.16) 12%,
    transparent 28%,
    transparent 74%,
    rgba(186, 230, 253, 0.34) 100%
  );
  -webkit-mask:
    linear-gradient(#000 0 0) content-box,
    linear-gradient(#000 0 0);
  mask:
    linear-gradient(#000 0 0) content-box,
    linear-gradient(#000 0 0);
  -webkit-mask-composite: xor;
  mask-composite: exclude;
  opacity: 0.7;
}

@keyframes card-in {
  from {
    opacity: 0;
    transform: translateY(14px) scale(0.992);
  }
  to {
    opacity: 1;
    transform: translateY(0) scale(1);
  }
}

/* 外轮廓细亮边：左上最亮，沿圆周平滑衰减，右下略微回亮 */
.glass-rim {
  position: absolute;
  inset: 0;
  z-index: 3;
  border-radius: inherit;
  padding: 1px;
  pointer-events: none;
  background: linear-gradient(
    145deg,
    rgba(255, 255, 255, 0.92) 0%,
    rgba(255, 255, 255, 0.52) 9%,
    rgba(255, 255, 255, 0.16) 26%,
    rgba(255, 255, 255, 0.06) 48%,
    rgba(196, 220, 255, 0.16) 72%,
    rgba(186, 230, 253, 0.5) 100%
  );
  -webkit-mask:
    linear-gradient(#000 0 0) content-box,
    linear-gradient(#000 0 0);
  mask:
    linear-gradient(#000 0 0) content-box,
    linear-gradient(#000 0 0);
  -webkit-mask-composite: xor;
  mask-composite: exclude;
}

/* 极淡色散：仅在左上与右下边缘留一丝青/紫冷色折光，保持边缘干净 */
.glass-rim::after {
  content: '';
  position: absolute;
  inset: 0;
  border-radius: inherit;
  padding: 1px;
  background: linear-gradient(
    150deg,
    rgba(125, 211, 252, 0.6) 0%,
    transparent 22%,
    transparent 74%,
    rgba(196, 181, 253, 0.55) 100%
  );
  -webkit-mask:
    linear-gradient(#000 0 0) content-box,
    linear-gradient(#000 0 0);
  mask:
    linear-gradient(#000 0 0) content-box,
    linear-gradient(#000 0 0);
  -webkit-mask-composite: xor;
  mask-composite: exclude;
  transform: translate(0.5px, 0.5px);
  opacity: 0.36;
}

/* 跟随指针的镜面高光：光斑本身用 transform 平移（合成层），只更新位置不重绘径向渐变 */
.glass-pointer {
  position: absolute;
  inset: 0;
  z-index: 1;
  border-radius: inherit;
  overflow: hidden;
  pointer-events: none;
  opacity: 0;
  transition: opacity 0.35s ease;
  mix-blend-mode: screen;
}

.glass-pointer::before {
  content: '';
  position: absolute;
  left: 0;
  top: 0;
  width: 520px;
  height: 520px;
  border-radius: 50%;
  background: radial-gradient(
    circle,
    rgba(255, 255, 255, 0.26) 0%,
    rgba(255, 255, 255, 0.05) 42%,
    transparent 68%
  );
  transform: translate3d(calc(var(--gx, 50%) - 260px), calc(var(--gy, 0%) - 260px), 0);
  will-change: transform;
}

.login-card:hover .glass-pointer {
  opacity: 1;
}

/* ---------------- 左栏：品牌（图标与文字居中） ---------------- */
.login-brand {
  position: relative;
  z-index: 4;
  grid-column: 1;
  grid-row: 1 / 3;
  align-self: center;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 14px;
}

.login-mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 60px;
  height: 60px;
  border-radius: 19px;
  background: rgba(255, 255, 255, 0.08);
  box-shadow:
    0 12px 30px rgba(56, 189, 248, 0.24),
    inset 0 1px 0 rgba(255, 255, 255, 0.42);
  backdrop-filter: blur(6px);
  -webkit-backdrop-filter: blur(6px);
}

.login-mark svg {
  width: 44px;
  height: 44px;
  filter: drop-shadow(0 0 10px rgba(147, 197, 253, 0.45));
}

.brand-text h1 {
  margin: 0;
  font-size: 23px;
  font-weight: 650;
  letter-spacing: 1.6px;
  color: #f4f8ff;
  text-shadow: 0 1px 18px rgba(125, 211, 252, 0.35);
}

.brand-text p {
  margin: 6px 0 0;
  font-size: 12px;
  letter-spacing: 3px;
  color: rgba(203, 222, 255, 0.6);
}

.brand-points {
  margin: 6px 0 0;
  padding: 0;
  list-style: none;
  width: max-content;
  max-width: 100%;
  display: flex;
  flex-direction: column;
  gap: 9px;
  text-align: left;
}

.brand-points li {
  position: relative;
  padding-left: 15px;
  font-size: 12.5px;
  line-height: 1.5;
  color: rgba(214, 232, 255, 0.78);
}

.brand-points li::before {
  content: '';
  position: absolute;
  left: 0;
  top: 6.5px;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: linear-gradient(135deg, #7dd3fc, #a78bfa);
  box-shadow: 0 0 6px rgba(125, 211, 252, 0.7);
}

/* 两栏之间的玻璃分隔线 */
.login-rule {
  grid-column: 2;
  grid-row: 1 / 3;
  align-self: stretch;
  margin: 12px 0;
  background: linear-gradient(
    180deg,
    transparent 0%,
    rgba(255, 255, 255, 0.16) 18%,
    rgba(255, 255, 255, 0.1) 50%,
    rgba(255, 255, 255, 0.16) 82%,
    transparent 100%
  );
  pointer-events: none;
}

/* ---------------- 右栏：表单 ---------------- */
.login-form {
  position: relative;
  z-index: 4;
  grid-column: 3;
  grid-row: 1;
  align-self: center;
  display: flex;
  flex-direction: column;
  gap: 15px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.field-label {
  font-size: 12px;
  letter-spacing: 0.6px;
  color: rgba(224, 238, 255, 0.82);
  text-shadow: 0 1px 2px rgba(2, 6, 23, 0.35);
}

.login-card :deep(.el-input__wrapper) {
  border-radius: 12px;
  padding: 2px 12px;
  background: rgba(255, 255, 255, 0.06);
  box-shadow:
    inset 0 0 0 1px rgba(255, 255, 255, 0.14),
    inset 0 1px 0 rgba(255, 255, 255, 0.12);
  transition:
    box-shadow 0.2s ease,
    background 0.2s ease;
}

.login-card :deep(.el-input__wrapper:hover) {
  background: rgba(255, 255, 255, 0.09);
  box-shadow:
    inset 0 0 0 1px rgba(255, 255, 255, 0.24),
    inset 0 1px 0 rgba(255, 255, 255, 0.16);
}

.login-card :deep(.el-input__wrapper.is-focus) {
  background: rgba(255, 255, 255, 0.1);
  box-shadow:
    inset 0 0 0 1px rgba(125, 211, 252, 0.75),
    0 0 0 4px rgba(56, 189, 248, 0.13),
    inset 0 1px 0 rgba(255, 255, 255, 0.2);
}

.login-card :deep(.el-input__inner) {
  height: 40px;
  color: #eef5ff;
  font-size: 14px;
}

.login-card :deep(.el-input__inner::placeholder) {
  color: rgba(210, 228, 255, 0.38);
}

/* 浏览器自动填充会把输入框刷成浅蓝白底、黑字（Chrome :-webkit-autofill）：
   用超长过渡延迟压住 UA 注入的背景色，文字与光标恢复为深色玻璃主题配色。
   登录 / 注册共用同一表单，四个输入框一并生效。 */
.login-card :deep(.el-input__inner:-webkit-autofill),
.login-card :deep(.el-input__inner:-webkit-autofill:hover),
.login-card :deep(.el-input__inner:-webkit-autofill:focus),
.login-card :deep(.el-input__inner:-webkit-autofill:active) {
  -webkit-text-fill-color: #eef5ff !important;
  caret-color: #eef5ff;
  background-color: transparent !important;
  background-clip: text;
  -webkit-box-shadow: 0 0 0 1000px transparent inset !important;
  transition:
    background-color 9999999s ease-out 0s,
    color 9999999s ease-out 0s;
}

.login-card :deep(.el-input__prefix-inner),
.login-card :deep(.el-input__suffix-inner) {
  color: rgba(198, 222, 255, 0.62);
}

.captcha-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.captcha-input {
  flex: 1;
  min-width: 0;
}

.captcha-box {
  flex: 0 0 auto;
  width: 116px;
  height: 44px;
  padding: 0;
  border-radius: 12px;
  border: 1px solid rgba(255, 255, 255, 0.18);
  background: rgba(243, 246, 251, 0.94);
  cursor: pointer;
  overflow: hidden;
  transition:
    border-color 0.16s ease,
    transform 0.16s ease,
    box-shadow 0.2s ease;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.6);
}

.captcha-box:hover {
  border-color: rgba(125, 211, 252, 0.8);
  transform: translateY(-1px);
  box-shadow: 0 8px 18px rgba(56, 189, 248, 0.18);
}

.captcha-box.loading {
  opacity: 0.6;
}

.captcha-svg :deep(svg) {
  display: block;
  width: 100%;
  height: 100%;
}

.captcha-fallback {
  font-size: 12px;
  color: #64748b;
}

.mode-tabs {
  position: relative;
  display: grid;
  grid-template-columns: 1fr 1fr;
  padding: 4px;
  border-radius: 14px;
  background: rgba(255, 255, 255, 0.06);
  box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.12);
}

.mode-tab {
  position: relative;
  z-index: 2;
  height: 34px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: rgba(206, 226, 255, 0.62);
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 1px;
  cursor: pointer;
  transition: color 0.2s ease;
}

.mode-tab.active {
  color: #f4f8ff;
}

.mode-tab:active:not(:disabled) {
  transform: scale(0.96);
}

.mode-tab:disabled {
  cursor: default;
  opacity: 0.6;
}

.mode-thumb {
  position: absolute;
  z-index: 1;
  pointer-events: none;
  top: 4px;
  left: 4px;
  width: calc(50% - 4px);
  height: 34px;
  border-radius: 10px;
  background: linear-gradient(135deg, rgba(59, 130, 246, 0.58), rgba(139, 92, 246, 0.58));
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.3),
    0 6px 16px rgba(59, 130, 246, 0.25);
  transition: transform 0.42s cubic-bezier(0.34, 1.56, 0.64, 1);
  will-change: transform;
}

.mode-thumb.right {
  transform: translateX(100%);
}

/* 登录 / 注册两个面板叠放在同一个 grid 单元：舞台高度恒等于较高面板（注册），
   卡片尺寸与位置在切换前后完全一致，只做透明度 + 轻位移动画，不触发卡片重排与背景重采样 */
.form-stage {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  grid-template-rows: minmax(0, 1fr);
}

.form-pane {
  grid-area: 1 / 1;
  /* 在固定高度的舞台内垂直居中：登录面板较短时上下留白均衡，避免整块信息挤在卡片上半部分 */
  align-self: center;
  z-index: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 15px;
  opacity: 0;
  visibility: hidden;
  pointer-events: none;
  transform: translate3d(0, 8px, 0) scale(0.992);
  transition:
    opacity 0.22s ease,
    transform 0.28s cubic-bezier(0.22, 1, 0.36, 1),
    visibility 0s linear 0.28s;
  will-change: opacity, transform;
  contain: layout style;
}

.form-pane.active {
  z-index: 2;
  opacity: 1;
  visibility: visible;
  pointer-events: auto;
  transform: translate3d(0, 0, 0) scale(1);
  transition:
    opacity 0.26s ease 0.04s,
    transform 0.34s cubic-bezier(0.22, 1, 0.36, 1) 0.04s,
    visibility 0s linear 0s;
}

/* 标签页切到后台时暂停背景持续动画（极光、光团、光带、网格、光点、光环），回到前台自动恢复 */
.login-page.is-paused .swirl,
.login-page.is-paused .blob,
.login-page.is-paused .ribbon,
.login-page.is-paused .beam,
.login-page.is-paused .comet,
.login-page.is-paused .grid,
.login-page.is-paused .spark,
.login-page.is-paused .halo,
.login-page.is-paused .halo-ring {
  animation-play-state: paused !important;
}

/* 低配设备降级：隐藏额外的光幕/流光/光环与网格装饰层，保留基础的极光与光团流动 */
.login-page.is-lite .beam,
.login-page.is-lite .comet,
.login-page.is-lite .halo-ring,
.login-page.is-lite .grid {
  display: none;
}

.login-page.is-lite .swirl,
.login-page.is-lite .blob,
.login-page.is-lite .ribbon,
.login-page.is-lite .halo {
  filter: blur(30px);
}

.login-page.is-lite .login-card {
  backdrop-filter: blur(6px) saturate(165%) brightness(0.94) contrast(1.03);
  -webkit-backdrop-filter: blur(6px) saturate(165%) brightness(0.94) contrast(1.03);
}

.login-register-tip {
  margin: -2px 0 0;
  padding: 8px 10px;
  border-radius: 10px;
  font-size: 12px;
  line-height: 1.5;
  color: #bae6fd;
  background: rgba(56, 189, 248, 0.12);
  border: 1px solid rgba(56, 189, 248, 0.24);
}

.login-link {
  border: 0;
  padding: 0;
  background: transparent;
  color: #93c5fd;
  font-size: inherit;
  cursor: pointer;
  text-decoration: underline;
  text-underline-offset: 3px;
}

.login-link:hover {
  color: #bfdbfe;
}

.login-error {
  margin: -2px 0 0;
  padding: 8px 10px;
  border-radius: 10px;
  font-size: 12px;
  line-height: 1.5;
  color: #fecaca;
  background: rgba(248, 113, 113, 0.14);
  border: 1px solid rgba(248, 113, 113, 0.28);
}

.login-notice {
  margin: -2px 0 0;
  padding: 8px 10px;
  border-radius: 10px;
  font-size: 12px;
  line-height: 1.5;
  color: #bbf7d0;
  background: rgba(74, 222, 128, 0.14);
  border: 1px solid rgba(74, 222, 128, 0.28);
}

.login-submit {
  width: 100%;
  height: 46px;
  margin-top: 2px;
  border: 1px solid rgba(255, 255, 255, 0.2);
  border-radius: 12px;
  font-weight: 600;
  letter-spacing: 2px;
  color: #ffffff;
  background: linear-gradient(135deg, #2563eb 0%, #1d4ed8 100%);
  box-shadow:
    0 10px 24px rgba(37, 99, 235, 0.35),
    inset 0 1px 0 rgba(255, 255, 255, 0.22);
  transition:
    transform 0.16s ease,
    box-shadow 0.2s ease,
    filter 0.2s ease;
}

.login-submit:hover:not(.is-disabled) {
  transform: translateY(-1px);
  filter: brightness(1.06);
  box-shadow:
    0 14px 28px rgba(37, 99, 235, 0.42),
    inset 0 1px 0 rgba(255, 255, 255, 0.28);
}

.login-submit:active:not(.is-disabled) {
  transform: translateY(0);
}

.login-submit.is-disabled,
.login-submit.is-disabled:hover {
  color: rgba(255, 255, 255, 0.86);
  background: rgba(59, 130, 246, 0.46);
  border-color: rgba(147, 197, 253, 0.28);
  box-shadow: none;
}

.login-foot {
  position: relative;
  z-index: 4;
  margin-top: 0;
  padding-top: 12px;
  border-top: 1px solid rgba(255, 255, 255, 0.09);
  font-size: 11px;
  line-height: 1.6;
  text-align: center;
  color: rgba(214, 230, 255, 0.72);
  text-shadow: 0 1px 2px rgba(2, 6, 23, 0.35);
}

/* 尊重系统「减少动态效果」偏好 */
@media (prefers-reduced-motion: reduce) {
  .swirl,
  .blob,
  .ribbon,
  .beam,
  .comet,
  .grid,
  .spark,
  .halo,
  .halo-ring,
  .login-card {
    animation: none;
  }

  .aurora {
    transition: none;
  }

  .form-pane,
  .mode-thumb {
    transition-duration: 0.01ms !important;
    transition-delay: 0s !important;
  }
}

/* 窄屏折回单栏，避免两栏被压扁 */
@media (max-width: 820px) {
  .login-card {
    width: min(420px, 94vw);
    grid-template-columns: 1fr;
    grid-template-rows: auto auto;
    row-gap: 20px;
    padding: 30px 22px 22px;
    border-radius: 26px;
  }

  .login-brand {
    grid-column: 1;
    grid-row: 1;
    gap: 10px;
  }

  .brand-points {
    display: none;
  }

  .login-rule {
    display: none;
  }

  .login-form {
    grid-column: 1;
    grid-row: 2;
  }

  .form-pane {
    gap: 13px;
  }

  .brand-text p {
    letter-spacing: 2px;
  }

  /* 移动端：降低大面积模糊的开销，隐藏跟随鼠标的聚光（触屏无 hover） */
  .swirl {
    filter: blur(48px);
    opacity: 0.36;
  }

  .blob {
    filter: blur(34px);
  }

  .ribbon {
    filter: blur(20px);
  }

  .halo-ring {
    filter: blur(34px);
  }

  .spotlight {
    display: none;
  }
}

/* 矮视口（Windows 150% 等高缩放、小窗口、手机键盘弹出）：压缩纵向间距，注册按钮保持完整可见；极矮时页面内部可滚动 */
@media (max-height: 640px) {
  .login-page {
    padding: 14px 24px;
  }

  .login-card {
    padding-block: 20px 16px;
    padding-inline: 34px;
    column-gap: 28px;
    border-radius: 28px;
  }

  .login-brand {
    gap: 8px;
  }

  .brand-points {
    display: none;
  }

  .login-form {
    gap: 10px;
  }

  .mode-tabs {
    padding: 3px;
    border-radius: 12px;
  }

  .mode-tab {
    height: 30px;
    font-size: 13px;
  }

  .mode-thumb {
    top: 3px;
    left: 3px;
    width: calc(50% - 3px);
    height: 30px;
  }

  .form-pane {
    gap: 9px;
  }

  .field {
    gap: 4px;
  }

  .field-label {
    font-size: 11px;
  }

  .login-card :deep(.el-input__wrapper) {
    padding: 1px 12px;
  }

  .login-card :deep(.el-input__inner) {
    height: 34px;
    font-size: 13px;
  }

  .captcha-box {
    height: 36px;
  }

  .login-register-tip,
  .login-error,
  .login-notice {
    padding: 6px 10px;
    line-height: 1.45;
  }

  .login-submit {
    height: 38px;
  }

  .login-foot {
    padding-top: 8px;
  }
}

@media (max-height: 640px) and (max-width: 820px) {
  .login-card {
    padding-inline: 22px;
  }
}
</style>
