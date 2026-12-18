<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import { useRoute } from 'vue-router'

import { getPublicShare } from '@/api/chat'
import type { PublicShareResponse } from '@/api/types'
import BrandMark from '@/components/common/BrandMark.vue'
import ReportMarkdown from '@/components/chat/ReportMarkdown.vue'

const route = useRoute()
const loading = ref(true)
const errorText = ref('')
const data = ref<PublicShareResponse | null>(null)
const scrolled = ref(false)
const copyState = ref<'idle' | 'copied' | 'failed'>('idle')
const passwordRequired = ref(false)
const passwordInput = ref('')
const passwordError = ref('')
const passwordChecking = ref(false)
let copyTimer: number | undefined

const copyLabel = computed(() => {
  if (copyState.value === 'copied') return '已复制链接'
  if (copyState.value === 'failed') return '请复制地址栏链接'
  return '复制链接'
})

function fmtTime(value: string): string {
  return value ? value.replace('T', ' ').slice(0, 16) : '—'
}

function onScroll(): void {
  scrolled.value = window.scrollY > 360
}

function scrollToTop(): void {
  window.scrollTo({ top: 0, behavior: 'smooth' })
}

async function writeClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    /* 继续尝试兜底方案 */
  }
  try {
    const area = document.createElement('textarea')
    area.value = text
    area.setAttribute('readonly', '')
    area.style.position = 'fixed'
    area.style.top = '-9999px'
    area.style.left = '-9999px'
    area.style.opacity = '0'
    document.body.appendChild(area)
    area.focus()
    area.select()
    area.setSelectionRange(0, area.value.length)
    const ok = document.execCommand('copy')
    document.body.removeChild(area)
    return ok
  } catch {
    return false
  }
}

async function copyPageLink(): Promise<void> {
  const ok = await writeClipboard(window.location.href)
  copyState.value = ok ? 'copied' : 'failed'
  if (copyTimer) window.clearTimeout(copyTimer)
  copyTimer = window.setTimeout(() => {
    copyState.value = 'idle'
  }, 2000)
}

async function loadShare(password = ''): Promise<void> {
  const token = String(route.params.token || '')
  try {
    const result = await getPublicShare(token, password || undefined)
    data.value = result
    passwordRequired.value = false
    passwordError.value = ''
    errorText.value = ''
    document.title = `${result.title || '投放分析报告'} · 只读分享`
  } catch (error) {
    const message = error instanceof Error ? error.message : '分享链接无法访问'
    if (message.includes('访问密码')) {
      passwordRequired.value = true
      passwordError.value = message.includes('错误') ? message : ''
      errorText.value = ''
      return
    }
    passwordRequired.value = false
    errorText.value = message
  }
}

async function submitPassword(): Promise<void> {
  const value = passwordInput.value.trim()
  if (!value) {
    passwordError.value = '请输入访问密码'
    return
  }
  passwordChecking.value = true
  try {
    await loadShare(value)
    if (!passwordRequired.value) passwordInput.value = ''
  } finally {
    passwordChecking.value = false
  }
}

onMounted(async () => {
  window.addEventListener('scroll', onScroll, { passive: true })
  try {
    await loadShare()
  } finally {
    loading.value = false
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('scroll', onScroll)
  if (copyTimer) window.clearTimeout(copyTimer)
})
</script>

<template>
  <div class="share-page">
    <header class="share-top">
      <div class="share-top-inner">
        <span class="share-brand">
          <BrandMark :size="22" decorative />
          Ad Agent · 投放分析报告
        </span>
        <div class="share-top-actions">
          <span class="share-readonly-tag">只读快照</span>
          <button
            type="button"
            class="share-copy-btn"
            :class="{ copied: copyState === 'copied' }"
            @click="copyPageLink"
          >
            {{ copyLabel }}
          </button>
        </div>
      </div>
    </header>

    <main class="share-main">
      <template v-if="loading">
        <div class="share-skeleton" aria-label="正在加载分享内容">
          <div class="share-skeleton-line w40"></div>
          <div class="share-skeleton-line w68"></div>
          <div class="share-skeleton-card"></div>
          <div class="share-skeleton-card"></div>
        </div>
      </template>

      <div v-else-if="passwordRequired" class="share-card share-state share-password-gate">
        <span class="share-lock-icon" aria-hidden="true">🔒</span>
        <p class="share-error-title">该分享已设置访问密码</p>
        <p class="share-error-text">请输入分享人提供的访问密码后查看报告内容。</p>
        <div class="share-password-form">
          <el-input
            v-model="passwordInput"
            type="password"
            show-password
            size="large"
            maxlength="32"
            placeholder="请输入访问密码"
            aria-label="访问密码"
            @keyup.enter="submitPassword"
          />
          <el-button type="primary" size="large" :loading="passwordChecking" @click="submitPassword">
            查看报告
          </el-button>
        </div>
        <p v-if="passwordError" class="share-password-error" role="alert">{{ passwordError }}</p>
      </div>

      <div v-else-if="errorText" class="share-card share-state">
        <span class="share-error-icon" aria-hidden="true">!</span>
        <p class="share-error-title">分享链接不可用</p>
        <p class="share-error-text">{{ errorText }}</p>
        <p class="share-error-hint">
          链接可能已过期、被分享人撤销或不存在；如果这是朋友发来的链接，请联系对方重新生成。
        </p>
      </div>

      <template v-else-if="data">
        <section class="share-hero">
          <p class="share-kicker">投放分析报告</p>
          <h1>{{ data.title }}</h1>
          <div class="share-meta-row">
            <span class="share-meta-chip">分享于 {{ fmtTime(data.created_at) }}</span>
            <span class="share-meta-chip">有效期至 {{ fmtTime(data.expires_at) }}</span>
            <span class="share-meta-chip">已浏览 {{ data.views }} 次</span>
            <span class="share-meta-chip">{{ data.turns.length }} 轮对话</span>
          </div>
        </section>

        <aside class="share-safety-note" role="note">
          <span class="share-safety-icon" aria-hidden="true">!</span>
          <p>这是一份只读快照，包含报告中的经营数据，请仅转发给可信对象；分享人可随时在「分享管理」中撤销链接。</p>
        </aside>

        <div v-if="!data.turns.length" class="share-card share-state">
          <p class="share-error-title">暂无可查看的内容</p>
          <p class="share-error-text">这份分享里还没有对话记录。</p>
        </div>

        <article
          v-for="(turn, index) in data.turns"
          :key="index"
          class="share-card share-turn"
        >
          <div class="share-turn-head">
            <span class="share-turn-index">第 {{ index + 1 }} 轮</span>
            <time v-if="turn.created_at" class="share-time">{{ fmtTime(turn.created_at) }}</time>
          </div>
          <p class="share-q">
            <span class="share-q-label">问</span>
            <span class="share-q-text">{{ turn.question || '（空问题）' }}</span>
          </p>
          <div v-if="turn.answer" class="share-a">
            <ReportMarkdown :markdown="turn.answer" />
          </div>
          <p v-else class="share-a share-empty">（无回答记录）</p>
        </article>

        <p class="share-footnote">
          本页为分享时生成的只读快照，不会随原对话更新；到期或撤销后链接会自动失效。
        </p>
      </template>
    </main>

    <button
      v-if="scrolled"
      type="button"
      class="share-to-top"
      aria-label="回到顶部"
      title="回到顶部"
      @click="scrollToTop"
    >
      ↑
    </button>
  </div>
</template>

<style scoped>
.share-page {
  min-height: 100vh;
  background: var(--app-bg, #f5f6f8);
  color: var(--text, #1f2328);
}
.share-top {
  position: sticky;
  top: 0;
  z-index: 5;
  border-bottom: 1px solid var(--border, #e5e7eb);
  background: color-mix(in srgb, var(--panel, #fff) 88%, transparent);
  backdrop-filter: blur(10px);
}
.share-top-inner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  max-width: 900px;
  height: 56px;
  margin: 0 auto;
  padding: 0 20px;
}
.share-brand {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--text, #1f2328);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.share-top-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex: none;
}
.share-readonly-tag {
  padding: 3px 9px;
  border: 1px solid color-mix(in srgb, var(--brand, #2563eb) 28%, var(--border, #e5e7eb));
  border-radius: 999px;
  background: color-mix(in srgb, var(--brand, #2563eb) 8%, transparent);
  color: var(--brand, #2563eb);
  font-size: 11.5px;
  font-weight: 600;
  line-height: 1.4;
}
.share-copy-btn {
  min-height: 30px;
  padding: 0 12px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 999px;
  background: var(--panel, #fff);
  color: var(--text, #1f2328);
  font-size: 12px;
  cursor: pointer;
  transition: border-color 0.16s ease, color 0.16s ease, background 0.16s ease;
}
.share-copy-btn:hover {
  border-color: var(--brand, #2563eb);
  color: var(--brand, #2563eb);
}
.share-copy-btn.copied {
  border-color: #16a34a;
  color: #16a34a;
}
.share-main {
  max-width: 900px;
  margin: 0 auto;
  padding: 28px 16px 72px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.share-safety-note {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 10px 13px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 10px;
  background: color-mix(in srgb, var(--panel, #fff) 82%, var(--app-bg, #f5f6f8));
  color: var(--muted, #6b7280);
  font-size: 12.5px;
  line-height: 1.65;
}
.share-safety-icon {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 17px;
  height: 17px;
  margin-top: 1px;
  border-radius: 50%;
  background: color-mix(in srgb, var(--warning, #d97706) 16%, transparent);
  color: var(--warning, #d97706);
  font-size: 11px;
  font-weight: 700;
}
.share-safety-note p {
  margin: 0;
}
.share-hero {
  padding: 24px 24px 20px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 16px;
  background: var(--panel, #fff);
  box-shadow: 0 1px 2px rgba(16, 24, 40, 0.04);
}
.share-kicker {
  margin: 0 0 8px;
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.06em;
  color: var(--brand, #2563eb);
}
.share-hero h1 {
  margin: 0 0 14px;
  font-size: 23px;
  line-height: 1.4;
  overflow-wrap: anywhere;
}
.share-meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.share-meta-chip {
  padding: 4px 10px;
  border-radius: 999px;
  background: var(--app-bg, #f5f6f8);
  color: var(--muted, #6b7280);
  font-size: 11.5px;
  line-height: 1.5;
}
.share-card {
  padding: 18px 22px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 14px;
  background: var(--panel, #fff);
  box-shadow: 0 1px 2px rgba(16, 24, 40, 0.04);
}
.share-turn {
  padding: 18px 22px 20px;
}
.share-turn-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 10px;
}
.share-turn-index {
  padding: 2px 8px;
  border-radius: 6px;
  background: color-mix(in srgb, var(--brand, #2563eb) 9%, transparent);
  color: var(--brand, #2563eb);
  font-size: 11px;
  font-weight: 600;
}
.share-time {
  font-size: 11.5px;
  color: var(--muted, #6b7280);
}
.share-q {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin: 0 0 12px;
  font-size: 15px;
  font-weight: 600;
  line-height: 1.6;
}
.share-q-label {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  margin-top: 2px;
  border-radius: 7px;
  background: var(--brand, #2563eb);
  color: #fff;
  font-size: 11.5px;
  font-weight: 600;
}
.share-q-text {
  min-width: 0;
  overflow-wrap: anywhere;
}
.share-a {
  padding-left: 32px;
  font-size: 13.5px;
  line-height: 1.75;
}
.share-a :deep(p:first-child) {
  margin-top: 0;
}
.share-a :deep(p:last-child) {
  margin-bottom: 0;
}
.share-empty {
  color: var(--muted, #6b7280);
}
.share-footnote {
  margin: 4px 0 0;
  text-align: center;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--muted, #6b7280);
}
.share-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  color: var(--muted, #6b7280);
  font-size: 13px;
  padding: 40px 22px;
}
.share-error-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 38px;
  height: 38px;
  margin-bottom: 12px;
  border-radius: 50%;
  background: color-mix(in srgb, #dc2626 10%, transparent);
  color: #dc2626;
  font-size: 18px;
  font-weight: 700;
}
.share-error-title {
  margin: 0 0 6px;
  font-size: 16px;
  font-weight: 600;
  color: var(--text, #1f2328);
}
.share-error-text {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
}
.share-error-hint {
  margin: 8px 0 0;
  max-width: 420px;
  font-size: 12px;
  line-height: 1.65;
  color: var(--muted, #6b7280);
}
.share-skeleton {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.share-skeleton-line,
.share-skeleton-card {
  border-radius: 10px;
  background: linear-gradient(
    90deg,
    color-mix(in srgb, var(--border, #e5e7eb) 55%, transparent) 25%,
    color-mix(in srgb, var(--border, #e5e7eb) 90%, transparent) 37%,
    color-mix(in srgb, var(--border, #e5e7eb) 55%, transparent) 63%
  );
  background-size: 400% 100%;
  animation: share-shimmer 1.3s ease infinite;
}
.share-skeleton-line {
  height: 18px;
}
.share-skeleton-line.w40 {
  width: 40%;
}
.share-skeleton-line.w68 {
  width: 68%;
  height: 26px;
}
.share-skeleton-card {
  height: 150px;
  border-radius: 14px;
}
@keyframes share-shimmer {
  0% {
    background-position: 100% 50%;
  }
  100% {
    background-position: 0 50%;
  }
}
.share-to-top {
  position: fixed;
  right: 20px;
  bottom: 24px;
  z-index: 6;
  width: 40px;
  height: 40px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 50%;
  background: var(--panel, #fff);
  color: var(--text, #1f2328);
  font-size: 17px;
  line-height: 1;
  cursor: pointer;
  box-shadow: 0 6px 18px rgba(16, 24, 40, 0.14);
  transition: transform 0.16s ease, border-color 0.16s ease;
}
.share-to-top:hover {
  transform: translateY(-2px);
  border-color: var(--brand, #2563eb);
}
@media (max-width: 640px) {
  .share-top-inner {
    height: 52px;
    padding: 0 12px;
  }
  .share-brand {
    font-size: 12.5px;
  }
  .share-readonly-tag {
    display: none;
  }
  .share-main {
    padding: 18px 12px 64px;
    gap: 12px;
  }
  .share-hero {
    padding: 18px 16px 16px;
  }
  .share-hero h1 {
    font-size: 19px;
  }
  .share-card {
    padding: 16px;
  }
  .share-a {
    padding-left: 0;
  }
  .share-q {
    font-size: 14px;
  }
  .share-to-top {
    right: 12px;
    bottom: 16px;
    width: 38px;
    height: 38px;
  }
}
@media (prefers-reduced-motion: reduce) {
  .share-skeleton-line,
  .share-skeleton-card {
    animation: none;
  }
  .share-copy-btn,
  .share-to-top {
    transition: none;
  }
}
@media print {
  .share-top,
  .share-to-top {
    display: none;
  }
  .share-page {
    background: #fff;
  }
  .share-main {
    max-width: none;
    padding: 0;
  }
  .share-card,
  .share-hero {
    box-shadow: none;
    break-inside: avoid;
  }
}

.share-password-gate {
  max-width: 460px;
  margin: 48px auto 0;
}
.share-lock-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  border-radius: 50%;
  background: rgba(183, 121, 31, 0.12);
  font-size: 20px;
}
.share-password-form {
  display: flex;
  gap: 8px;
  width: 100%;
  max-width: 360px;
  margin: 14px auto 0;
}
.share-password-error {
  margin: 8px 0 0;
  font-size: 13px;
  color: #cf222e;
}
</style>