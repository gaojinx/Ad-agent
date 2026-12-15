<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { Key, UserFilled } from '@element-plus/icons-vue'
import { useRoute, useRouter } from 'vue-router'

import { ApiError } from '@/api/http'
import type { CaptchaResponse } from '@/api/types'
import { useAuthStore } from '@/stores/auth'

const authStore = useAuthStore()
const router = useRouter()
const route = useRoute()

const form = reactive({ username: '', password: '', code: '' })
const captcha = ref<CaptchaResponse | null>(null)
const loading = ref(false)
const captchaLoading = ref(false)
const errorText = ref('')
const cardRef = ref<HTMLElement | null>(null)

const capsid = computed(() => captcha.value?.captcha_id ?? '')
const submitDisabled = computed(
  () => loading.value || !form.username.trim() || !form.password || form.code.trim().length < 4,
)

async function loadCaptcha(): Promise<void> {
  captchaLoading.value = true
  try {
    captcha.value = await authStore.fetchCaptcha()
  } catch (error) {
    captcha.value = null
    errorText.value = error instanceof Error ? error.message : '验证码加载失败'
  } finally {
    captchaLoading.value = false
  }
}

function refreshCaptcha(): void {
  form.code = ''
  void loadCaptcha()
}

/** 指针位置写入 CSS 变量：卡片表面的高光跟随鼠标，形成玻璃反射的实时位移 */
function trackPointer(event: PointerEvent): void {
  const card = cardRef.value
  if (!card) return
  const rect = card.getBoundingClientRect()
  card.style.setProperty('--gx', `${event.clientX - rect.left}px`)
  card.style.setProperty('--gy', `${event.clientY - rect.top}px`)
}

async function submit(): Promise<void> {
  if (submitDisabled.value || !captcha.value) return
  loading.value = true
  errorText.value = ''
  try {
    await authStore.login({
      username: form.username.trim(),
      password: form.password,
      captcha_id: capsid.value,
      captcha_code: form.code.trim().toUpperCase(),
    })
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/chat'
    // 整页重载而不是路由跳转：Pinia 里上一个账号的对话状态必须彻底丢弃
    window.location.replace(redirect.startsWith('/') ? redirect : '/chat')
  } catch (error) {
    // 验证码一次性消费：失败后必须换一张，否则重试必然报“验证码错误”
    refreshCaptcha()
    errorText.value =
      error instanceof ApiError ? error.message : error instanceof Error ? error.message : '登录失败'
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  await authStore.loadConfig()
  if (!authStore.authEnabled) {
    await router.replace('/chat')
    return
  }
  // 已有 Cookie 会话（无本地令牌）也要能直接进主界面
  if (await authStore.refreshMe()) {
    window.location.replace('/chat')
    return
  }
  await loadCaptcha()
})
</script>

<template>
  <div class="login-page">
    <!-- 流动光晕背景：多个色团缓慢漂移 + 一道扫光 -->
    <div class="aurora" aria-hidden="true">
      <span class="blob blob-1" />
      <span class="blob blob-2" />
      <span class="blob blob-3" />
      <span class="blob blob-4" />
      <span class="beam" />
    </div>
    <div class="grain" aria-hidden="true" />
    <!-- 卡片正后方的色光，透过玻璃被模糊后形成液态质感 -->
    <div class="halo" aria-hidden="true" />

    <!-- 液态玻璃边缘折射：feTurbulence 位移贴图让高光在边缘持续形变 -->
    <svg class="liquid-defs" aria-hidden="true" focusable="false">
      <defs>
        <filter id="liquid-warp" x="-30%" y="-30%" width="160%" height="160%">
          <feTurbulence type="fractalNoise" baseFrequency="0.008 0.014" numOctaves="2" seed="7">
            <animate
              attributeName="baseFrequency"
              dur="16s"
              values="0.006 0.01;0.013 0.018;0.006 0.01"
              repeatCount="indefinite"
            />
          </feTurbulence>
          <feDisplacementMap in="SourceGraphic" scale="8" xChannelSelector="R" yChannelSelector="G" />
        </filter>
      </defs>
    </svg>

    <section ref="cardRef" class="login-card" @pointermove="trackPointer">
      <span class="glass-lens" aria-hidden="true" />
      <span class="glass-caustic" aria-hidden="true" />
      <span class="glass-rim" aria-hidden="true" />
      <span class="glass-pointer" aria-hidden="true" />

      <header class="login-brand">
        <span class="login-mark" aria-hidden="true">
          <svg viewBox="0 0 40 40" role="presentation">
            <defs>
              <linearGradient id="mark-fill" x1="0" y1="0" x2="1" y2="1">
                <stop offset="0%" stop-color="rgba(125,211,252,0.42)" />
                <stop offset="55%" stop-color="rgba(129,140,248,0.34)" />
                <stop offset="100%" stop-color="rgba(196,181,253,0.4)" />
              </linearGradient>
              <linearGradient id="mark-line" x1="0" y1="1" x2="1" y2="0">
                <stop offset="0%" stop-color="#7dd3fc" />
                <stop offset="58%" stop-color="#93b4ff" />
                <stop offset="100%" stop-color="#d8b4fe" />
              </linearGradient>
            </defs>
            <rect
              x="1"
              y="1"
              width="38"
              height="38"
              rx="12"
              fill="url(#mark-fill)"
              stroke="rgba(255,255,255,0.4)"
              stroke-width="1"
            />
            <path
              d="M9.5 26.5 16 19.4l5.1 4.2 8.9-10.4"
              fill="none"
              stroke="url(#mark-line)"
              stroke-width="2.4"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
            <circle cx="30" cy="13.2" r="2.6" fill="#bae6fd" />
          </svg>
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

        <p v-if="errorText" class="login-error">{{ errorText }}</p>

        <el-button
          type="primary"
          size="large"
          native-type="submit"
          class="login-submit"
          :loading="loading"
          :disabled="submitDisabled"
        >
          登录
        </el-button>
      </form>

      <footer class="login-foot">
        <span>账号由管理员分配，忘记密码请联系管理员重置</span>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.login-page {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 100vh;
  padding: 24px;
  overflow: hidden;
  background:
    radial-gradient(120% 120% at 12% 8%, #101a34 0%, #070b18 46%, #04060e 100%),
    #04060e;
  color: #e8eefc;
  isolation: isolate;
}

/* ---------------- 流动光晕背景 ---------------- */
.aurora {
  position: absolute;
  inset: -18%;
  pointer-events: none;
  filter: blur(64px);
  opacity: 0.92;
  z-index: 0;
}

.blob {
  position: absolute;
  border-radius: 50%;
  mix-blend-mode: screen;
  animation: drift 24s ease-in-out infinite alternate;
}

.blob-1 {
  width: 46vw;
  height: 46vw;
  left: 2%;
  top: 4%;
  background: radial-gradient(circle at 34% 34%, rgba(56, 189, 248, 0.62), rgba(56, 189, 248, 0) 64%);
  animation-duration: 26s;
}

.blob-2 {
  width: 40vw;
  height: 40vw;
  right: 0;
  top: 18%;
  background: radial-gradient(circle at 50% 50%, rgba(129, 140, 248, 0.58), rgba(129, 140, 248, 0) 66%);
  animation-duration: 21s;
  animation-delay: -6s;
}

.blob-3 {
  width: 38vw;
  height: 38vw;
  left: 26%;
  bottom: -8%;
  background: radial-gradient(circle at 46% 46%, rgba(16, 185, 129, 0.42), rgba(16, 185, 129, 0) 68%);
  animation-duration: 29s;
  animation-delay: -12s;
}

.blob-4 {
  width: 32vw;
  height: 32vw;
  right: 16%;
  bottom: 2%;
  background: radial-gradient(circle at 50% 50%, rgba(217, 70, 239, 0.34), rgba(217, 70, 239, 0) 70%);
  animation-duration: 34s;
  animation-delay: -4s;
}

.beam {
  position: absolute;
  left: -30%;
  top: 34%;
  width: 160%;
  height: 26vh;
  background: linear-gradient(
    92deg,
    transparent 0%,
    rgba(186, 230, 253, 0.16) 42%,
    rgba(255, 255, 255, 0.24) 50%,
    rgba(186, 230, 253, 0.14) 58%,
    transparent 100%
  );
  filter: blur(18px);
  transform: rotate(-14deg);
  animation: sweep 18s ease-in-out infinite;
}

@keyframes drift {
  0% {
    transform: translate3d(0, 0, 0) scale(1);
  }
  50% {
    transform: translate3d(4%, -5%, 0) scale(1.12);
  }
  100% {
    transform: translate3d(-4%, 4%, 0) scale(0.94);
  }
}

@keyframes sweep {
  0%,
  100% {
    transform: translate3d(-16%, 0, 0) rotate(-14deg);
    opacity: 0.35;
  }
  50% {
    transform: translate3d(16%, -6%, 0) rotate(-10deg);
    opacity: 0.7;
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

.liquid-defs {
  position: absolute;
  width: 0;
  height: 0;
  overflow: hidden;
}

/* 卡片后方色光：透过玻璃被模糊、被边缘折射 */
.halo {
  position: absolute;
  z-index: 1;
  width: min(720px, 82vw);
  height: min(720px, 82vw);
  border-radius: 50%;
  pointer-events: none;
  filter: blur(52px);
  background:
    radial-gradient(circle at 34% 30%, rgba(56, 189, 248, 0.3), transparent 56%),
    radial-gradient(circle at 70% 64%, rgba(139, 92, 246, 0.28), transparent 60%),
    radial-gradient(circle at 50% 84%, rgba(45, 212, 191, 0.18), transparent 62%);
  animation: halo-breathe 13s ease-in-out infinite;
}

@keyframes halo-breathe {
  0%,
  100% {
    transform: scale(0.94) translateY(4px);
    opacity: 0.5;
  }
  50% {
    transform: scale(1.06) translateY(-6px);
    opacity: 0.72;
  }
}

/* ---------------- 液态玻璃卡片（横向长方形） ---------------- */
.login-card {
  position: relative;
  width: min(760px, 94vw);
  min-height: 424px;
  padding: 40px 42px 24px;
  border-radius: 28px;
  display: grid;
  grid-template-columns: minmax(0, 1fr) 1px minmax(0, 1.02fr);
  grid-template-rows: 1fr auto;
  column-gap: 40px;
  z-index: 2;
  background:
    linear-gradient(
      152deg,
      rgba(255, 255, 255, 0.14) 0%,
      rgba(255, 255, 255, 0.04) 42%,
      rgba(255, 255, 255, 0.02) 66%,
      rgba(255, 255, 255, 0.08) 100%
    ),
    rgba(9, 14, 26, 0.18);
  backdrop-filter: blur(28px) saturate(155%) brightness(1.05);
  -webkit-backdrop-filter: blur(28px) saturate(155%) brightness(1.05);
  /* 无硬边描边：靠光影做玻璃厚度，只留一条极暗的外轮廓和背景分离 */
  box-shadow:
    0 44px 100px rgba(2, 6, 23, 0.6),
    0 10px 28px rgba(2, 6, 23, 0.35),
    0 0 0 1px rgba(6, 10, 20, 0.22),
    inset 0 1px 0 rgba(255, 255, 255, 0.34),
    inset 1px 0 0 rgba(255, 255, 255, 0.12),
    inset -1px 0 0 rgba(255, 255, 255, 0.08),
    inset 0 -1px 0 rgba(255, 255, 255, 0.1),
    inset 0 30px 60px -36px rgba(255, 255, 255, 0.3);
  animation: card-in 0.7s cubic-bezier(0.2, 0.8, 0.2, 1);
}

@keyframes card-in {
  from {
    transform: translateY(16px) scale(0.99);
  }
  to {
    transform: translateY(0) scale(1);
  }
}

/* 左上角镜面泛光：玻璃厚度的内侧亮边 */
.login-card::before {
  content: '';
  position: absolute;
  inset: 0;
  z-index: 0;
  border-radius: inherit;
  pointer-events: none;
  background: radial-gradient(560px circle at 10% -16%, rgba(255, 255, 255, 0.22), transparent 62%);
  opacity: 0.75;
}

/* 玻璃倒角：一周柔和的受光渐变，左上最亮、中段几乎透明、右下回亮 */
.glass-rim {
  position: absolute;
  inset: 0;
  z-index: 3;
  border-radius: inherit;
  padding: 0.8px;
  pointer-events: none;
  background: linear-gradient(
    147deg,
    rgba(214, 242, 255, 0.98) 0%,
    rgba(255, 255, 255, 0.42) 7%,
    rgba(255, 255, 255, 0.1) 20%,
    rgba(255, 255, 255, 0.02) 42%,
    rgba(226, 214, 255, 0.05) 58%,
    rgba(214, 226, 255, 0.16) 78%,
    rgba(186, 224, 255, 0.5) 100%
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

/* 色散：极淡的青/紫错位，模拟玻璃边缘的彩色折光 */
.glass-rim::after {
  content: '';
  position: absolute;
  inset: 0;
  border-radius: inherit;
  padding: 1px;
  background: linear-gradient(
    150deg,
    rgba(125, 211, 252, 0.55) 0%,
    rgba(125, 211, 252, 0.08) 18%,
    transparent 40%,
    transparent 66%,
    rgba(196, 181, 253, 0.32) 100%
  );
  -webkit-mask:
    linear-gradient(#000 0 0) content-box,
    linear-gradient(#000 0 0);
  mask:
    linear-gradient(#000 0 0) content-box,
    linear-gradient(#000 0 0);
  -webkit-mask-composite: xor;
  mask-composite: exclude;
  transform: translate(0.4px, 0.4px);
  opacity: 0.55;
}

/* 边缘焦散：贴着内缘的冷暖光被 SVG 位移贴图持续揉动，模拟玻璃对背景的折射 */
.glass-caustic {
  position: absolute;
  inset: 0;
  z-index: 2;
  border-radius: inherit;
  padding: 5px;
  pointer-events: none;
  opacity: 0.34;
  filter: url(#liquid-warp) blur(2px) saturate(130%);
  background: conic-gradient(
    from 205deg at 50% 50%,
    rgba(125, 211, 252, 0.55),
    rgba(255, 255, 255, 0.04) 16%,
    rgba(167, 139, 250, 0.34) 32%,
    rgba(255, 255, 255, 0.03) 50%,
    rgba(94, 234, 212, 0.38) 68%,
    rgba(255, 255, 255, 0.04) 84%,
    rgba(125, 211, 252, 0.55)
  );
  -webkit-mask:
    linear-gradient(#000 0 0) content-box,
    linear-gradient(#000 0 0);
  mask:
    linear-gradient(#000 0 0) content-box,
    linear-gradient(#000 0 0);
  -webkit-mask-composite: xor;
  mask-composite: exclude;
  animation: caustic-breathe 11s ease-in-out infinite;
}

@keyframes caustic-breathe {
  0%,
  100% {
    opacity: 0.3;
  }
  50% {
    opacity: 0.5;
  }
}

/* 边缘透镜：放大提亮卡片背后真实的色光，让厚边像真的有折射 */
.glass-lens {
  position: absolute;
  inset: 0;
  z-index: 2;
  border-radius: inherit;
  padding: 8px;
  pointer-events: none;
  opacity: 0.24;
  backdrop-filter: blur(0.6px) brightness(1.16) saturate(160%);
  -webkit-backdrop-filter: blur(0.6px) brightness(1.16) saturate(160%);
  -webkit-mask:
    linear-gradient(#000 0 0) content-box,
    linear-gradient(#000 0 0);
  mask:
    linear-gradient(#000 0 0) content-box,
    linear-gradient(#000 0 0);
  -webkit-mask-composite: xor;
  mask-composite: exclude;
}

/* 跟随指针的镜面高光 */
.glass-pointer {
  position: absolute;
  inset: 0;
  z-index: 1;
  border-radius: inherit;
  pointer-events: none;
  opacity: 0;
  transition: opacity 0.35s ease;
  mix-blend-mode: screen;
  background: radial-gradient(
    260px circle at var(--gx, 50%) var(--gy, 0%),
    rgba(255, 255, 255, 0.26),
    rgba(255, 255, 255, 0.05) 42%,
    transparent 68%
  );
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
  color: rgba(198, 219, 250, 0.62);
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
  color: rgba(206, 226, 255, 0.66);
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

.login-submit {
  width: 100%;
  height: 46px;
  margin-top: 2px;
  border: 1px solid rgba(255, 255, 255, 0.24);
  border-radius: 12px;
  font-weight: 600;
  letter-spacing: 2px;
  color: #f8fbff;
  background: linear-gradient(135deg, #3b82f6 0%, #6366f1 52%, #8b5cf6 100%);
  box-shadow:
    0 12px 26px rgba(59, 130, 246, 0.3),
    inset 0 1px 0 rgba(255, 255, 255, 0.34);
  transition:
    transform 0.16s ease,
    box-shadow 0.2s ease,
    filter 0.2s ease;
}

.login-submit:hover:not(.is-disabled) {
  transform: translateY(-1px);
  filter: saturate(118%);
  box-shadow:
    0 16px 32px rgba(79, 110, 247, 0.38),
    inset 0 1px 0 rgba(255, 255, 255, 0.4);
}

.login-submit:active:not(.is-disabled) {
  transform: translateY(0);
}

.login-submit.is-disabled {
  color: rgba(245, 250, 255, 0.7);
  background: rgba(255, 255, 255, 0.12);
  border-color: rgba(255, 255, 255, 0.12);
  box-shadow: none;
}

.login-foot {
  position: relative;
  z-index: 4;
  grid-column: 3;
  grid-row: 2;
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid rgba(255, 255, 255, 0.09);
  font-size: 11px;
  line-height: 1.6;
  text-align: center;
  color: rgba(196, 214, 244, 0.48);
}

/* 尊重系统「减少动态效果」偏好 */
@media (prefers-reduced-motion: reduce) {
  .blob,
  .beam,
  .halo,
  .glass-caustic,
  .login-card {
    animation: none;
  }
}

/* 窄屏折回单栏，避免两栏被压扁 */
@media (max-width: 820px) {
  .login-card {
    width: min(420px, 94vw);
    min-height: 0;
    grid-template-columns: 1fr;
    grid-template-rows: auto auto auto;
    row-gap: 20px;
    padding: 30px 22px 20px;
    border-radius: 22px;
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

  .login-foot {
    grid-column: 1;
    grid-row: 3;
    margin-top: 0;
  }

  .brand-text p {
    letter-spacing: 2px;
  }
}
</style>
