<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'

import { CopyDocument, Link, Refresh, Share, View } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { createSessionShare, getShares, revokeShare } from '@/api/chat'
import type { SessionScope, ShareLinkItem } from '@/api/types'
import { useCapsuleIndicator } from '@/composables/useCapsuleIndicator'

const props = withDefaults(
  defineProps<{
    modelValue: boolean
    sessionId?: string
    sessionTitle?: string
    /** 管理员在「全部会话」中打开时允许切换到全部分享 */
    allowAll?: boolean
  }>(),
  { sessionId: '', sessionTitle: '', allowAll: false },
)

const emit = defineEmits<{ (event: 'update:modelValue', value: boolean): void }>()

const visible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

const scope = ref<SessionScope>('mine')
const shareScopeEl = ref<HTMLElement | null>(null)
const {
  indicator: scopeIndicator,
  pulse: scopePulse,
  measure: measureScopeIndicator,
  pulseIndicator: pulseScopeIndicator,
  observe: observeScopeTabs,
} = useCapsuleIndicator(shareScopeEl, '.share-scope-btn.active')
watch(scope, () => nextTick(() => measureScopeIndicator()))
const shares = ref<ShareLinkItem[]>([])
const statusFilter = ref<'all' | 'active' | 'inactive'>('all')
const shareFilterEl = ref<HTMLElement | null>(null)
const {
  indicator: filterIndicator,
  pulse: filterPulse,
  measure: measureFilterIndicator,
  pulseIndicator: pulseFilterIndicator,
  observe: observeFilterTabs,
} = useCapsuleIndicator(shareFilterEl, '.share-filter-btn.active')
watch(
  [shares, statusFilter],
  () =>
    nextTick(() => {
      if (shares.value.length) observeFilterTabs()
      measureFilterIndicator()
    }),
  { flush: 'post' },
)

function setStatusFilter(next: 'all' | 'active' | 'inactive'): void {
  if (statusFilter.value === next) return
  statusFilter.value = next
  nextTick(() => {
    measureFilterIndicator()
    pulseFilterIndicator()
  })
}
const loading = ref(false)
const errorText = ref('')
const creating = ref(false)
const createError = ref('')
const expiryDays = ref(7)
const createPassword = ref('')
const expandedToken = ref('')
const createdShare = ref<ShareLinkItem | null>(null)
const copiedToken = ref('')
const revokingToken = ref('')
let loadSeq = 0
let copyTimer: number | undefined

const activeCount = computed(
  () => shares.value.filter((item) => !item.revoked && !item.expired).length,
)
const inactiveCount = computed(() => shares.value.length - activeCount.value)
const filteredShares = computed(() => {
  if (statusFilter.value === 'active') {
    return shares.value.filter((item) => !item.revoked && !item.expired)
  }
  if (statusFilter.value === 'inactive') {
    return shares.value.filter((item) => item.revoked || item.expired)
  }
  return shares.value
})

/** 剩余有效时间提示：比绝对时间更容易一眼判断是否快过期 */
function expiryHint(item: ShareLinkItem): string {
  if (item.revoked || item.expired) return ''
  const end = new Date(item.expires_at).getTime()
  if (!Number.isFinite(end)) return ''
  const remain = end - Date.now()
  if (remain <= 0) return '即将到期'
  const days = Math.ceil(remain / 86400000)
  return days <= 1 ? '24 小时内到期' : `还剩 ${days} 天`
}

const EXPIRY_OPTIONS = [
  { value: 1, label: '1 天' },
  { value: 7, label: '7 天' },
  { value: 30, label: '30 天' },
]

function fmtTime(value: string): string {
  return value ? value.replace('T', ' ').slice(0, 16) : '—'
}

function shareUrl(item: ShareLinkItem): string {
  const path = item.path || `/share/${item.token}`
  return `${window.location.origin}${path.startsWith('/') ? path : `/${path}`}`
}

function statusOf(item: ShareLinkItem): { label: string; type: 'success' | 'warning' | 'info' } {
  if (item.revoked) return { label: '已撤销', type: 'info' }
  if (item.expired) return { label: '已过期', type: 'warning' }
  return { label: '有效', type: 'success' }
}

async function load(): Promise<void> {
  const seq = ++loadSeq
  loading.value = true
  errorText.value = ''
  try {
    const list = await getShares(scope.value)
    if (seq !== loadSeq) return
    shares.value = list
  } catch (error) {
    if (seq !== loadSeq) return
    errorText.value = error instanceof Error ? error.message : '加载分享列表失败'
    shares.value = []
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

function resetCopyHint(): void {
  copiedToken.value = ''
  if (copyTimer) window.clearTimeout(copyTimer)
}

onBeforeUnmount(() => {
  if (copyTimer) window.clearTimeout(copyTimer)
})

/** 优先用 Clipboard API；HTTP 内网/朋友访问等非安全上下文退回到 execCommand 复制 */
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

function toggleAccessLog(item: ShareLinkItem): void {
  expandedToken.value = expandedToken.value === item.token ? '' : item.token
}

function shortUa(ua: string): string {
  if (!ua) return '未知设备'
  const browser = /Edg\//.test(ua) ? 'Edge' : /Chrome\//.test(ua) ? 'Chrome' : /Firefox\//.test(ua) ? 'Firefox' : /Safari\//.test(ua) ? 'Safari' : ''
  const os = /Windows/.test(ua) ? 'Windows' : /iPhone|iPad/.test(ua) ? 'iOS' : /Android/.test(ua) ? 'Android' : /Mac OS X/.test(ua) ? 'macOS' : /Linux/.test(ua) ? 'Linux' : ''
  const label = [os, browser].filter(Boolean).join(' · ')
  return label || ua.slice(0, 40)
}

function selectShareInput(event: FocusEvent): void {
  const input = event.target as HTMLInputElement | null
  input?.select()
}

function setScope(next: SessionScope): void {
  if (scope.value === next) return
  scope.value = next
  statusFilter.value = 'all'
  nextTick(() => {
    measureScopeIndicator()
    pulseScopeIndicator()
  })
  void load()
}

function openShare(item: ShareLinkItem): void {
  if (item.revoked || item.expired) return
  window.open(shareUrl(item), '_blank', 'noopener,noreferrer')
}

async function copyLink(item: ShareLinkItem): Promise<void> {
  if (item.revoked || item.expired) return
  const url = shareUrl(item)
  if (!(await writeClipboard(url))) {
    ElMessage.warning('浏览器限制了自动复制，请点「打开」后复制地址栏链接')
    return
  }
  resetCopyHint()
  copiedToken.value = item.token
  copyTimer = window.setTimeout(() => {
    copiedToken.value = ''
  }, 1800)
  ElMessage.success('分享链接已复制')
}

async function createShare(): Promise<void> {
  if (!props.sessionId || creating.value) return
  creating.value = true
  createError.value = ''
  try {
    const password = createPassword.value.trim()
    const share = await createSessionShare(
      props.sessionId,
      expiryDays.value,
      props.sessionTitle || undefined,
      password || undefined,
    )
    createdShare.value = share
    createPassword.value = ''
    expandedToken.value = ''
    statusFilter.value = 'all'
    if (scope.value !== 'mine') {
      scope.value = 'mine'
    }
    await load()
    const copied = await writeClipboard(shareUrl(share))
    const suffix = password ? `，访客需输入访问密码查看` : ''
    ElMessage.success(
      copied
        ? `分享链接已生成并复制，${expiryDays.value} 天内有效${suffix}`
        : `分享链接已生成（${expiryDays.value} 天内有效${suffix}），请点「打开」或手动复制链接`,
    )
  } catch (error) {
    createError.value = error instanceof Error ? error.message : '生成分享链接失败'
  } finally {
    creating.value = false
  }
}

async function revoke(item: ShareLinkItem): Promise<void> {
  if (item.revoked || revokingToken.value) return
  try {
    await ElMessageBox.confirm(
      `撤销后，该链接将立即失效，访客打开会提示「分享链接已被撤销」。`,
      '撤销分享链接？',
      { type: 'warning', confirmButtonText: '撤销链接', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  revokingToken.value = item.token
  try {
    await revokeShare(item.token)
    if (createdShare.value?.token === item.token) {
      createdShare.value = null
    }
    ElMessage.success('分享链接已撤销')
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '撤销分享链接失败')
  } finally {
    revokingToken.value = ''
  }
}

watch(
  () => props.modelValue,
  (open) => {
    if (!open) {
      loadSeq += 1
      return
    }
    scope.value = 'mine'
    statusFilter.value = 'all'
    expiryDays.value = 7
    createPassword.value = ''
    expandedToken.value = ''
    createdShare.value = null
    createError.value = ''
    errorText.value = ''
    resetCopyHint()
    void load()
    nextTick(() => {
      measureScopeIndicator()
      observeScopeTabs()
      measureFilterIndicator()
      observeFilterTabs()
      document.fonts?.ready.then(() => {
        measureScopeIndicator()
        measureFilterIndicator()
      }).catch(() => {})
    })
  },
)
</script>

<template>
  <el-dialog
    v-model="visible"
    class="share-manager-dialog"
    :width="'min(680px, 94vw)'"
    top="6vh"
    append-to-body
    destroy-on-close
  >
    <template #header>
      <div class="share-dialog-title">
        <span class="share-dialog-icon" aria-hidden="true">
          <el-icon :size="16"><Share /></el-icon>
        </span>
        <div>
          <p class="share-dialog-heading">{{ sessionId ? '分享对话' : '分享管理' }}</p>
          <p class="share-dialog-sub">分享链接为只读快照，到期或撤销后立即失效</p>
        </div>
      </div>
    </template>

    <div class="share-dialog-body">
      <section v-if="sessionId" class="share-create-card">
        <div class="share-create-info">
          <p class="share-create-label">为当前对话生成分享链接</p>
          <p class="share-create-name" :title="sessionTitle">{{ sessionTitle || '未命名会话' }}</p>
        </div>
        <div class="share-create-actions">
          <el-select v-model="expiryDays" class="share-expiry-select" aria-label="链接有效期">
            <el-option
              v-for="option in EXPIRY_OPTIONS"
              :key="option.value"
              :label="`有效期 ${option.label}`"
              :value="option.value"
            />
          </el-select>
          <el-button type="primary" :loading="creating" @click="createShare">
            生成分享链接
          </el-button>
        </div>
        <el-input
          v-model="createPassword"
          class="share-password-create"
          size="small"
          type="password"
          show-password
          maxlength="32"
          clearable
          placeholder="访问密码（选填，留空则免密查看，最多 32 位）"
          aria-label="分享访问密码"
        />
      </section>

      <p v-if="createError" class="share-error" role="alert">{{ createError }}</p>

      <div v-if="createdShare" class="share-created-box">
        <div class="share-created-head">
          <span class="share-created-label">新链接已生成</span>
          <span class="share-created-expiry">
            {{ createdShare.protected ? '已设访问密码 · ' : '' }}有效期至 {{ fmtTime(createdShare.expires_at) }}
          </span>
        </div>
        <div class="share-link-row">
          <el-input
            :model-value="shareUrl(createdShare)"
            size="small"
            readonly
            aria-label="新生成的分享链接"
            @focus="selectShareInput"
          />
          <div class="share-link-actions">
            <el-button size="small" :icon="View" @click="openShare(createdShare)">打开</el-button>
            <el-button size="small" type="primary" plain :icon="Link" @click="copyLink(createdShare)">
              {{ copiedToken === createdShare.token ? '已复制' : '复制链接' }}
            </el-button>
          </div>
        </div>
      </div>

      <div class="share-list-head">
        <div ref="shareScopeEl" class="share-list-tabs" role="tablist" aria-label="分享范围">
          <span
            v-if="allowAll"
            class="share-scope-indicator"
            :class="{ ready: scopeIndicator.ready, moving: scopePulse }"
            aria-hidden="true"
            :style="{
              width: `${scopeIndicator.width}px`,
              height: `${scopeIndicator.height}px`,
              transform: `translate(${scopeIndicator.left}px, ${scopeIndicator.top}px)`,
            }"
          ></span>
          <button
            v-if="allowAll"
            type="button"
            role="tab"
            class="share-scope-btn"
            :class="{ active: scope === 'mine' }"
            :aria-selected="scope === 'mine'"
            @click="setScope('mine')"
          >
            <span class="share-scope-label">我的分享</span>
          </button>
          <button
            v-if="allowAll"
            type="button"
            role="tab"
            class="share-scope-btn"
            :class="{ active: scope === 'all' }"
            :aria-selected="scope === 'all'"
            @click="setScope('all')"
          >
            <span class="share-scope-label">全部账号</span>
          </button>
          <span v-if="!allowAll" class="share-list-title">我的分享</span>
        </div>
        <el-button size="small" :loading="loading" @click="load"><el-icon><Refresh /></el-icon>刷新</el-button>
      </div>

      <div
        v-if="shares.length"
        ref="shareFilterEl"
        class="share-filter-row"
        role="tablist"
        aria-label="按状态筛选分享"
      >
        <span
          class="share-filter-indicator"
          :class="{ ready: filterIndicator.ready, moving: filterPulse }"
          aria-hidden="true"
          :style="{
            width: `${filterIndicator.width}px`,
            height: `${filterIndicator.height}px`,
            transform: `translate(${filterIndicator.left}px, ${filterIndicator.top}px)`,
          }"
        ></span>
        <button
          type="button"
          role="tab"
          class="share-filter-btn"
          :class="{ active: statusFilter === 'all' }"
          :aria-selected="statusFilter === 'all'"
          @click="setStatusFilter('all')"
        >
          <span class="share-filter-label">全部</span>
          <span class="share-filter-count">{{ shares.length }}</span>
        </button>
        <button
          type="button"
          role="tab"
          class="share-filter-btn"
          :class="{ active: statusFilter === 'active' }"
          :aria-selected="statusFilter === 'active'"
          @click="setStatusFilter('active')"
        >
          <span class="share-filter-label">有效</span>
          <span class="share-filter-count">{{ activeCount }}</span>
        </button>
        <button
          type="button"
          role="tab"
          class="share-filter-btn"
          :class="{ active: statusFilter === 'inactive' }"
          :aria-selected="statusFilter === 'inactive'"
          :disabled="!inactiveCount"
          @click="setStatusFilter('inactive')"
        >
          <span class="share-filter-label">已失效</span>
          <span class="share-filter-count">{{ inactiveCount }}</span>
        </button>
      </div>

      <div v-if="errorText" class="share-error-box" role="alert">
        <span class="share-error-text">{{ errorText }}</span>
        <el-button size="small" :loading="loading" @click="load">重试</el-button>
      </div>

      <div v-loading="loading" class="share-list">
        <article
          v-for="item in filteredShares"
          :key="item.token"
          class="share-item"
          :class="{ inactive: item.revoked || item.expired }"
        >
          <div class="share-item-head">
            <div class="share-item-title-wrap">
              <span class="share-item-title" :title="item.title">{{ item.title || '投放分析报告' }}</span>
              <el-tag size="small" :type="statusOf(item).type" effect="light">
                {{ statusOf(item).label }}
              </el-tag>
              <el-tag v-if="item.protected" size="small" type="warning" effect="plain">访问密码</el-tag>
            </div>
            <span v-if="scope === 'all' && item.owner_name" class="share-item-owner">
              创建人 {{ item.owner_name }}
            </span>
          </div>
          <div class="share-item-meta">
            <span>{{ item.turn_count }} 轮对话</span>
            <span>浏览 {{ item.views }} 次</span>
            <span>创建 {{ fmtTime(item.created_at) }}</span>
            <span v-if="expiryHint(item)" class="share-item-expiry">{{ expiryHint(item) }}</span>
            <span v-else>到期 {{ fmtTime(item.expires_at) }}</span>
          </div>
          <div v-if="!item.revoked && !item.expired" class="share-item-actions">
            <el-button
              size="small"
              :icon="View"
              :aria-label="`打开分享 ${item.title || '投放分析报告'}`"
              @click="openShare(item)"
            >
              打开
            </el-button>
            <el-button
              size="small"
              :icon="Link"
              :aria-label="`复制分享链接 ${item.title || '投放分析报告'}`"
              @click="copyLink(item)"
            >
              {{ copiedToken === item.token ? '已复制' : '复制链接' }}
            </el-button>
            <el-button
              size="small"
              :aria-expanded="expandedToken === item.token"
              :aria-label="`查看访问记录 ${item.title || '投放分析报告'}`"
              @click="toggleAccessLog(item)"
            >
              访问记录（{{ item.access_log?.length || 0 }}）
            </el-button>
            <el-button
              size="small"
              type="danger"
              plain
              :loading="revokingToken === item.token"
              :aria-label="`撤销分享 ${item.title || '投放分析报告'}`"
              @click="revoke(item)"
            >
              <el-icon><CopyDocument /></el-icon>撤销
            </el-button>
          </div>
          <p v-else class="share-item-inactive">
            {{ item.revoked ? '已手动撤销，访客打开会提示链接已撤销。' : `已超过有效期，${fmtTime(item.expires_at)} 起自动失效。` }}
          </p>
          <div v-if="expandedToken === item.token" class="share-access-log">
            <div class="share-access-head">
              <span>最近访问记录</span>
              <span class="share-access-sub">仅保留最近 30 条 · 过期或撤销 7 天后自动清理</span>
            </div>
            <div v-if="item.access_log?.length" class="share-access-list">
              <div v-for="(log, index) in item.access_log.slice(0, 10)" :key="index" class="share-access-row">
                <span class="share-access-time">{{ fmtTime(log.at) }}</span>
                <span class="share-access-ip">{{ log.ip || '未知 IP' }}</span>
                <span class="share-access-ua" :title="log.ua">{{ shortUa(log.ua) }}</span>
              </div>
              <p v-if="item.access_log.length > 10" class="share-access-more">
                仅展示最近 10 条，共 {{ item.access_log.length }} 条
              </p>
            </div>
            <p v-else class="share-access-empty">还没有访问记录，分享出去后这里会显示每次访问的时间、IP 和设备。</p>
          </div>
        </article>

        <div v-if="!loading && !errorText && !shares.length" class="share-empty">
          <p class="share-empty-title">还没有分享链接</p>
          <p class="share-empty-hint">
            {{ sessionId ? '选择有效期后点击上方「生成分享链接」，即可把当前对话发给朋友查看。' : '在对话列表悬停任意对话，点击分享按钮即可生成只读链接。' }}
          </p>
        </div>
        <div
          v-else-if="!loading && !errorText && shares.length && !filteredShares.length"
          class="share-empty share-empty-compact"
        >
          <p class="share-empty-hint">当前筛选下没有分享链接，切换到「全部」查看。</p>
        </div>
      </div>
    </div>
  </el-dialog>
</template>

<style scoped>
.share-dialog-title {
  display: flex;
  align-items: center;
  gap: 10px;
}
.share-dialog-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border-radius: 9px;
  background: var(--brand-soft);
  color: var(--brand);
}
.share-dialog-heading {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text);
  line-height: 1.4;
}
.share-dialog-sub {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--muted);
}
.share-dialog-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
  max-height: min(68vh, 620px);
  overflow-y: auto;
  padding-right: 2px;
}
.share-create-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 14px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--panel);
}
.share-create-info {
  min-width: 0;
}
.share-create-label {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
}
.share-create-name {
  margin: 3px 0 0;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.share-create-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}
.share-expiry-select {
  width: 116px;
}
.share-created-box {
  padding: 12px 14px;
  border: 1px solid color-mix(in srgb, var(--brand) 26%, var(--border));
  border-radius: 12px;
  background: var(--brand-soft);
}
.share-created-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
}
.share-created-label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--brand);
}
.share-created-expiry {
  font-size: 11.5px;
  color: var(--muted);
}
.share-link-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.share-link-row :deep(.el-input) {
  flex: 1;
  min-width: 0;
  width: auto;
}
.share-link-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}
.share-link-actions .el-button {
  margin-left: 0;
}
.share-list-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
/* 分享范围切换：与全站胶囊横条切换同款滑块设计 */
.share-list-tabs {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: color-mix(in srgb, var(--muted) 8%, transparent);
}
.share-scope-indicator {
  position: absolute;
  top: 0;
  left: 0;
  z-index: 0;
  border-radius: 999px;
  background: var(--brand-soft);
  box-shadow:
    0 1px 5px color-mix(in srgb, var(--brand) 20%, transparent),
    inset 0 0 0 1px color-mix(in srgb, var(--brand) 16%, transparent);
  pointer-events: none;
  opacity: 0;
  will-change: transform, width;
  transform-origin: center;
  transition: none;
}
.share-scope-indicator.ready {
  opacity: 1;
  transition:
    transform 0.42s cubic-bezier(0.3, 1.45, 0.45, 1),
    width 0.36s cubic-bezier(0.3, 1.45, 0.45, 1),
    opacity 0.16s ease;
}
.share-scope-indicator.ready.moving {
  animation: share-scope-indicator-stretch 0.42s cubic-bezier(0.3, 1.2, 0.4, 1);
}
@keyframes share-scope-indicator-stretch {
  0% {
    scale: 0.94 1;
  }
  38% {
    scale: 1.08 1.06;
  }
  72% {
    scale: 1.02 1;
  }
  100% {
    scale: 1 1;
  }
}
.share-scope-btn {
  position: relative;
  z-index: 1;
  padding: 5px 12px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  line-height: 1.3;
  cursor: pointer;
  transition: color 0.22s ease;
}
.share-scope-btn:hover {
  color: var(--text);
}
.share-scope-btn.active {
  color: var(--brand);
  font-weight: 500;
}
.share-scope-label {
  display: inline-block;
  transform-origin: center;
}
.share-scope-btn.active .share-scope-label {
  animation: share-scope-label-pop 0.38s cubic-bezier(0.34, 1.56, 0.64, 1);
}
@keyframes share-scope-label-pop {
  0% {
    transform: scale(0.86);
    opacity: 0.45;
  }
  58% {
    transform: scale(1.1);
    opacity: 1;
  }
  100% {
    transform: scale(1);
    opacity: 1;
  }
}
@media (prefers-reduced-motion: reduce) {
  .share-scope-indicator.ready {
    transition: opacity 0.12s ease;
  }
  .share-scope-indicator.ready.moving,
  .share-scope-btn.active .share-scope-label {
    animation: none;
  }
}
.share-list-title {
  padding: 4px 8px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text);
}
.share-error {
  margin: 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: color-mix(in srgb, #dc2626 9%, transparent);
  color: #b91c1c;
  font-size: 12.5px;
}
.share-error-box {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid color-mix(in srgb, #dc2626 20%, var(--border));
  border-radius: 10px;
  background: color-mix(in srgb, #dc2626 7%, transparent);
  color: #b91c1c;
  font-size: 12.5px;
}
.share-error-text {
  min-width: 0;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
/* 分享状态筛选：与全站胶囊横条切换同款滑块设计 */
.share-filter-row {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  margin-top: -4px;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: color-mix(in srgb, var(--muted) 8%, transparent);
}
.share-filter-indicator {
  position: absolute;
  top: 0;
  left: 0;
  z-index: 0;
  border-radius: 999px;
  background: var(--brand-soft);
  box-shadow:
    0 1px 5px color-mix(in srgb, var(--brand) 20%, transparent),
    inset 0 0 0 1px color-mix(in srgb, var(--brand) 16%, transparent);
  pointer-events: none;
  opacity: 0;
  will-change: transform, width;
  transform-origin: center;
  transition: none;
}
.share-filter-indicator.ready {
  opacity: 1;
  transition:
    transform 0.42s cubic-bezier(0.3, 1.45, 0.45, 1),
    width 0.36s cubic-bezier(0.3, 1.45, 0.45, 1),
    opacity 0.16s ease;
}
.share-filter-indicator.ready.moving {
  animation: share-filter-indicator-stretch 0.42s cubic-bezier(0.3, 1.2, 0.4, 1);
}
@keyframes share-filter-indicator-stretch {
  0% {
    scale: 0.94 1;
  }
  38% {
    scale: 1.08 1.06;
  }
  72% {
    scale: 1.02 1;
  }
  100% {
    scale: 1 1;
  }
}
.share-filter-btn {
  position: relative;
  z-index: 1;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 10px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 500;
  line-height: 1.4;
  white-space: nowrap;
  cursor: pointer;
  transition: color 0.22s ease;
}
.share-filter-btn:hover:not(:disabled) {
  color: var(--text);
}
.share-filter-btn.active {
  color: var(--brand);
  font-weight: 500;
}
.share-filter-btn:disabled {
  opacity: 0.45;
  cursor: default;
}
.share-filter-label {
  display: inline-block;
  transform-origin: center;
}
.share-filter-btn.active .share-filter-label {
  animation: share-filter-label-pop 0.38s cubic-bezier(0.34, 1.56, 0.64, 1);
}
.share-filter-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 16px;
  padding: 0 4px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--muted) 12%, transparent);
  color: var(--muted);
  font-size: 10.5px;
  font-weight: 600;
  line-height: 16px;
  font-variant-numeric: tabular-nums;
  transition: background 0.22s ease, color 0.22s ease;
}
.share-filter-btn.active .share-filter-count {
  background: color-mix(in srgb, var(--brand) 15%, transparent);
  color: var(--brand);
}
@keyframes share-filter-label-pop {
  0% {
    transform: scale(0.86);
    opacity: 0.45;
  }
  58% {
    transform: scale(1.1);
    opacity: 1;
  }
  100% {
    transform: scale(1);
    opacity: 1;
  }
}
@media (prefers-reduced-motion: reduce) {
  .share-filter-indicator.ready {
    transition: opacity 0.12s ease;
  }
  .share-filter-indicator.ready.moving,
  .share-filter-btn.active .share-filter-label {
    animation: none;
  }
}
.share-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-height: 72px;
}
.share-item {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 12px 14px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--panel);
}
.share-item.inactive {
  background: color-mix(in srgb, var(--panel) 72%, var(--app-bg));
}
.share-item.inactive .share-item-title {
  color: var(--muted);
}
.share-item-expiry {
  color: var(--brand);
  font-weight: 600;
}
.share-item-inactive {
  margin: 0;
  padding-top: 6px;
  border-top: 1px solid var(--border-muted);
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--muted);
}
.share-empty-compact {
  padding: 16px;
}
.share-item-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.share-item-title-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.share-item-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text);
  font-size: 13.5px;
  font-weight: 600;
}
.share-item-owner {
  flex: none;
  max-width: 120px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11.5px;
  color: var(--muted);
}
.share-item-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  font-size: 12px;
  color: var(--muted);
}
.share-item-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding-top: 6px;
  border-top: 1px solid var(--border-muted);
}
.share-empty {
  padding: 26px 16px;
  border: 1px dashed var(--border);
  border-radius: 12px;
  text-align: center;
}
.share-empty-title {
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text);
}
.share-empty-hint {
  margin: 6px auto 0;
  max-width: 400px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--muted);
}

@media (max-width: 640px) {
  .share-create-card {
    flex-direction: column;
    align-items: stretch;
  }
  .share-create-actions {
    justify-content: space-between;
  }
  .share-expiry-select {
    flex: 1;
    width: auto;
  }
  .share-item-actions .el-button {
    min-height: 34px;
  }
  .share-item-actions {
    flex-wrap: wrap;
    justify-content: flex-start;
  }
  .share-item-actions .el-button {
    margin-left: 0;
  }
  .share-link-row {
    flex-direction: column;
    align-items: stretch;
  }
  .share-link-actions {
    justify-content: flex-end;
  }
  .share-link-actions .el-button {
    flex: 1;
  }
  .share-dialog-body {
    max-height: 72vh;
  }
}

.share-password-create {
  margin-top: 8px;
}
.share-access-log {
  margin-top: 8px;
  padding: 8px 10px;
  border: 1px dashed var(--border, #e5e7eb);
  border-radius: 9px;
  background: rgba(127, 127, 127, 0.04);
}
.share-access-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
  font-size: 12px;
  font-weight: 600;
}
.share-access-sub {
  font-size: 11px;
  font-weight: 400;
  color: var(--muted, #6b7280);
}
.share-access-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.share-access-row {
  display: grid;
  grid-template-columns: 118px 102px 1fr;
  gap: 8px;
  font-size: 12px;
  color: var(--muted, #6b7280);
}
.share-access-time {
  font-variant-numeric: tabular-nums;
}
.share-access-ip {
  font-variant-numeric: tabular-nums;
  color: var(--text, inherit);
}
.share-access-ua {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.share-access-more,
.share-access-empty {
  margin: 4px 0 0;
  font-size: 11px;
  color: var(--muted, #6b7280);
}
</style>