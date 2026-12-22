<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'

import { ElMessage } from 'element-plus'
import { CircleCheck, Warning } from '@element-plus/icons-vue'

import {
  getPublicVideoReview,
  publicVideoReviewVideoUrl,
  submitPublicVideoReviewFeedback,
  type VideoReviewDecision,
  type VideoReviewPublicData,
} from '@/api'
import BrandMark from '@/components/common/BrandMark.vue'

const route = useRoute()
const loading = ref(true)
const errorText = ref('')
const data = ref<VideoReviewPublicData | null>(null)
const passwordRequired = ref(false)
const passwordInput = ref('')
const passwordError = ref('')
const passwordChecking = ref(false)
const accessPassword = ref('')
const copyState = ref<'idle' | 'copied' | 'failed'>('idle')
let copyTimer: number | undefined

const token = computed(() => String(route.params.token || ''))
const videoItems = computed(() => data.value?.job.items || [])

const reviewer = ref('')
const decision = ref<VideoReviewDecision>('approve')
const comment = ref('')
const submitting = ref(false)
const feedbackError = ref('')

const copyLabel = computed(() => {
  if (copyState.value === 'copied') return '已复制链接'
  if (copyState.value === 'failed') return '请复制地址栏链接'
  return '复制链接'
})

function fmtTime(value: string): string {
  return value ? value.replace('T', ' ').slice(0, 16) : '—'
}

function fmtSize(bytes: number | undefined): string {
  const num = Number(bytes || 0)
  if (!num) return '—'
  return `${(num / 1024 / 1024).toFixed(2)} MB`
}

function videoUrl(file: string): string {
  return publicVideoReviewVideoUrl(token.value, file, accessPassword.value)
}

function decisionTagType(value: string): 'success' | 'danger' | 'info' {
  if (value === 'approve') return 'success'
  if (value === 'reject') return 'danger'
  return 'info'
}

async function writeClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    /* 兜底方案 */
  }
  try {
    const area = document.createElement('textarea')
    area.value = text
    area.setAttribute('readonly', '')
    area.style.position = 'fixed'
    area.style.top = '-9999px'
    area.style.opacity = '0'
    document.body.appendChild(area)
    area.select()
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

async function loadReview(password = ''): Promise<void> {
  try {
    const result = await getPublicVideoReview(token.value, password)
    data.value = result
    accessPassword.value = password
    passwordRequired.value = false
    passwordError.value = ''
    errorText.value = ''
    document.title = `${result.title || '视频审片'} · 审片`
  } catch (error) {
    const message = error instanceof Error ? error.message : '审片链接无法访问'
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
    await loadReview(value)
    if (!passwordRequired.value) passwordInput.value = ''
  } finally {
    passwordChecking.value = false
  }
}

async function submitFeedback(): Promise<void> {
  if (submitting.value) return
  feedbackError.value = ''
  const name = reviewer.value.trim()
  if (!name) {
    feedbackError.value = '请填写审片人称呼'
    return
  }
  if ((decision.value === 'reject' || decision.value === 'comment') && !comment.value.trim()) {
    feedbackError.value = decision.value === 'reject' ? '选择「需修改」时请填写修改意见' : '请填写审片意见'
    return
  }
  submitting.value = true
  try {
    const res = await submitPublicVideoReviewFeedback(
      token.value,
      { reviewer: name, decision: decision.value, comment: comment.value.trim() },
      accessPassword.value,
    )
    if (data.value) data.value = { ...data.value, feedback: res.feedback }
    try {
      window.localStorage.setItem('ad-agent:reviewer-name', name)
    } catch {
      /* ignore */
    }
    comment.value = ''
    ElMessage.success('审片意见已提交，分享人将看到你的反馈')
  } catch (error) {
    const message = error instanceof Error ? error.message : '提交失败'
    if (message.includes('密码')) {
      passwordRequired.value = true
      passwordError.value = message
      return
    }
    feedbackError.value = message
  } finally {
    submitting.value = false
  }
}

onMounted(async () => {
  try {
    reviewer.value = window.localStorage.getItem('ad-agent:reviewer-name') || ''
  } catch {
    /* ignore */
  }
  try {
    await loadReview()
  } finally {
    loading.value = false
  }
})

onBeforeUnmount(() => {
  if (copyTimer) window.clearTimeout(copyTimer)
})
</script>

<template>
  <div class="review-page">
    <header class="review-top">
      <div class="review-top-inner">
        <span class="review-brand">
          <BrandMark :size="22" decorative />
          Ad Agent · 视频审片
        </span>
        <div class="review-top-actions">
          <span class="review-readonly-tag">只读审片</span>
          <button
            type="button"
            class="review-copy-btn"
            :class="{ copied: copyState === 'copied' }"
            @click="copyPageLink"
          >
            {{ copyLabel }}
          </button>
        </div>
      </div>
    </header>

    <main class="review-main">
      <template v-if="loading">
        <div class="review-skeleton" aria-label="正在加载审片内容">
          <div class="review-skeleton-line w40"></div>
          <div class="review-skeleton-line w68"></div>
          <div class="review-skeleton-card"></div>
          <div class="review-skeleton-card"></div>
        </div>
      </template>

      <div v-else-if="passwordRequired" class="review-card review-state review-password-gate">
        <span class="review-lock-icon" aria-hidden="true">🔒</span>
        <p class="review-error-title">该审片链接已设置访问密码</p>
        <p class="review-error-text">请输入分享人提供的访问密码后查看成片并提交审片意见。</p>
        <div class="review-password-form">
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
            查看成片
          </el-button>
        </div>
        <p v-if="passwordError" class="review-password-error" role="alert">{{ passwordError }}</p>
      </div>

      <div v-else-if="errorText" class="review-card review-state">
        <span class="review-error-icon" aria-hidden="true">!</span>
        <p class="review-error-title">审片链接不可用</p>
        <p class="review-error-text">{{ errorText }}</p>
        <p class="review-error-hint">
          链接可能已过期、被分享人撤销或不存在；如果这是朋友发来的链接，请联系对方重新生成。
        </p>
      </div>

      <template v-else-if="data">
        <section class="review-hero">
          <p class="review-kicker">视频审片</p>
          <h1>{{ data.title }}</h1>
          <p v-if="data.note" class="review-note">{{ data.note }}</p>
          <div class="review-meta-row">
            <span class="review-meta-chip">{{ data.owner_name || '分享人' }} 分享</span>
            <span class="review-meta-chip">分享于 {{ fmtTime(data.created_at) }}</span>
            <span class="review-meta-chip">有效期至 {{ fmtTime(data.expires_at) }}</span>
            <span class="review-meta-chip">已查看 {{ data.views }} 次</span>
            <span class="review-meta-chip">{{ videoItems.length }} 条成片</span>
          </div>
        </section>

        <aside class="review-safety-note" role="note">
          <span class="review-safety-icon" aria-hidden="true">i</span>
          <p>这是只读审片页，成片与分镜为创建链接时的快照。请直接在下方选择「通过 / 需修改 / 评论」并留下意见，分享人会实时看到。</p>
        </aside>

        <div v-if="!videoItems.length" class="review-card review-state">
          <p class="review-error-title">暂无可审片成片</p>
          <p class="review-error-text">这个审片链接里还没有成功渲染的视频。</p>
        </div>

        <section v-for="(item, index) in videoItems" :key="item.file || index" class="review-card review-video-card">
          <div class="review-video-head">
            <div class="review-video-title">
              <span class="review-index">成片 {{ index + 1 }}</span>
              <h2>{{ item.name || item.file }}</h2>
              <el-tag v-if="item.aspect" size="small">{{ item.aspect }}</el-tag>
              <el-tag v-if="item.ok" size="small" type="success">成片校验通过</el-tag>
              <el-tag v-else size="small" type="danger">成片校验未通过</el-tag>
            </div>
            <div class="review-video-meta">
              <span v-if="item.render.width && item.render.height">{{ item.render.width }}×{{ item.render.height }}</span>
              <span v-if="item.render.target_duration">{{ Number(item.render.target_duration).toFixed(1) }}s</span>
              <span v-if="item.render.fps">{{ item.render.fps }}fps</span>
              <span v-if="item.render.size_bytes">{{ fmtSize(item.render.size_bytes) }}</span>
              <span v-if="item.render.voiceover_count">口播 {{ item.render.voiceover_count }} 镜</span>
            </div>
          </div>

          <div class="review-player-wrap">
            <video
              class="review-player"
              controls
              playsinline
              preload="metadata"
              :src="videoUrl(item.file)"
            >
              当前浏览器不支持视频播放，请更换浏览器或下载后查看。
            </video>
          </div>

          <div v-if="item.validation.errors.length || item.compliance_hits.length" class="review-alert-list">
            <p v-if="item.validation.errors.length" class="review-alert-row">
              <el-icon><Warning /></el-icon>
              <span>成片校验：{{ item.validation.errors.join('；') }}</span>
            </p>
            <p v-if="item.compliance_hits.length" class="review-alert-row danger">
              <el-icon><Warning /></el-icon>
              <span>
                广告法高风险词：
                <template v-for="(hit, hitIndex) in item.compliance_hits" :key="hitIndex">
                  {{ hitIndex ? '、' : '' }}「{{ hit.word }}」（{{ hit.field_label }}）
                </template>
              </span>
            </p>
          </div>

          <div class="review-check-grid">
            <div v-for="check in item.validation.checks" :key="check.name" class="review-check-item" :class="check.ok ? 'ok' : 'bad'">
              <el-icon v-if="check.ok"><CircleCheck /></el-icon>
              <el-icon v-else><Warning /></el-icon>
              <span>{{ check.name }}</span>
            </div>
          </div>

          <div v-if="item.storyboard.scenes.length" class="review-scenes">
            <h3>分镜脚本（{{ item.storyboard.scenes.length }} 镜 · 总时长 {{ Number(item.storyboard.total_duration || 0).toFixed(1) }}s）</h3>
            <ol class="review-scene-list">
              <li v-for="(scene, sceneIndex) in item.storyboard.scenes" :key="sceneIndex" class="review-scene-item">
                <div class="review-scene-head">
                  <strong>镜 {{ sceneIndex + 1 }}</strong>
                  <span>{{ Number(scene.duration || 0).toFixed(1) }}s</span>
                  <span v-if="scene.transition === 'fade'">淡入淡出</span>
                </div>
                <p v-if="scene.title" class="review-scene-title">{{ scene.title }}</p>
                <p v-if="scene.subtitle" class="review-scene-sub">字幕：{{ scene.subtitle }}</p>
                <p v-if="scene.voiceover" class="review-scene-vo">
                  口播：{{ scene.voiceover }}<template v-if="scene.voice">（{{ scene.voice }}）</template>
                </p>
              </li>
            </ol>
          </div>
        </section>

        <section class="review-card review-feedback-card">
          <div class="review-card-head">
            <div>
              <h2>提交审片意见</h2>
              <p>选择结论并填写具体修改建议，分享人会第一时间看到。</p>
            </div>
            <span class="review-feedback-count">{{ data.feedback.length }} 条意见</span>
          </div>
          <div class="review-feedback-form">
            <label class="review-field">
              <span>你的称呼</span>
              <el-input v-model="reviewer" maxlength="30" placeholder="如：运营-小林 / 客户-王总" />
            </label>
            <div class="review-field">
              <span>审片结论</span>
              <el-radio-group v-model="decision">
                <el-radio-button value="approve">通过</el-radio-button>
                <el-radio-button value="reject">需修改</el-radio-button>
                <el-radio-button value="comment">仅评论</el-radio-button>
              </el-radio-group>
            </div>
            <label class="review-field">
              <span>审片意见{{ decision === 'comment' || decision === 'reject' ? '（必填）' : '（可选）' }}</span>
              <el-input
                v-model="comment"
                type="textarea"
                :rows="3"
                maxlength="500"
                show-word-limit
                :placeholder="decision === 'reject' ? '请写明需要修改的镜头、文案或节奏，例如：第 2 镜字幕太长，建议缩短到 10 字内' : '补充你的审片意见（可选）'"
              />
            </label>
            <div v-if="feedbackError" class="review-error-box">{{ feedbackError }}</div>
            <div class="review-feedback-actions">
              <el-button type="primary" :loading="submitting" @click="submitFeedback">
                提交审片意见
              </el-button>
            </div>
          </div>

          <div class="review-feedback-list">
            <h3>历史审片意见</h3>
            <div v-if="!data.feedback.length" class="review-feedback-empty">还没有人提交意见，来写第一条吧。</div>
            <div v-for="item in data.feedback" :key="item.id" class="review-feedback-item">
              <div class="review-feedback-head">
                <strong>{{ item.reviewer }}</strong>
                <el-tag size="small" :type="decisionTagType(item.decision)">{{ item.decision_label }}</el-tag>
                <span class="review-feedback-time">{{ fmtTime(item.created_at) }}</span>
              </div>
              <p v-if="item.comment" class="review-feedback-text">{{ item.comment }}</p>
            </div>
          </div>
        </section>

        <p class="review-footnote">
          本页为只读审片快照，请仅转发给参与本次投放的评审人；分享人可随时撤销链接。
        </p>
      </template>
    </main>
  </div>
</template>

<style scoped>
.review-page {
  min-height: 100vh;
  background: var(--app-bg, #f5f6f8);
  color: var(--text, #1f2328);
}
.review-top {
  position: sticky;
  top: 0;
  z-index: 5;
  border-bottom: 1px solid var(--border, #e5e7eb);
  background: color-mix(in srgb, var(--panel, #fff) 88%, transparent);
  backdrop-filter: blur(10px);
}
.review-top-inner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  max-width: 980px;
  height: 56px;
  margin: 0 auto;
  padding: 0 20px;
}
.review-brand {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  font-size: 13px;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.review-top-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex: none;
}
.review-readonly-tag {
  padding: 3px 9px;
  border: 1px solid color-mix(in srgb, var(--brand, #2563eb) 28%, var(--border, #e5e7eb));
  border-radius: 999px;
  background: color-mix(in srgb, var(--brand, #2563eb) 8%, transparent);
  color: var(--brand, #2563eb);
  font-size: 11.5px;
  font-weight: 600;
  line-height: 1.4;
}
.review-copy-btn {
  min-height: 30px;
  padding: 0 12px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 999px;
  background: var(--panel, #fff);
  color: var(--text, #1f2328);
  font-size: 12px;
  cursor: pointer;
  transition: border-color 0.16s ease, color 0.16s ease;
}
.review-copy-btn:hover {
  border-color: var(--brand, #2563eb);
  color: var(--brand, #2563eb);
}
.review-copy-btn.copied {
  border-color: #16a34a;
  color: #16a34a;
}
.review-main {
  max-width: 980px;
  margin: 0 auto;
  padding: 28px 16px 72px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.review-card {
  padding: 20px 22px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 16px;
  background: var(--panel, #fff);
  box-shadow: 0 1px 2px rgba(16, 24, 40, 0.04);
}
.review-hero {
  padding: 6px 4px 2px;
}
.review-kicker {
  margin: 0 0 8px;
  color: var(--brand, #2563eb);
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.08em;
}
.review-hero h1 {
  margin: 0 0 10px;
  font-size: 26px;
  line-height: 1.3;
  overflow-wrap: anywhere;
}
.review-note {
  margin: 0 0 12px;
  color: var(--muted, #6b7280);
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.review-meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.review-meta-chip {
  padding: 4px 10px;
  border-radius: 999px;
  background: var(--panel, #fff);
  border: 1px solid var(--border, #e5e7eb);
  color: var(--muted, #6b7280);
  font-size: 11.5px;
}
.review-safety-note {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 10px 14px;
  border: 1px solid color-mix(in srgb, var(--brand, #2563eb) 22%, var(--border, #e5e7eb));
  border-radius: 12px;
  background: color-mix(in srgb, var(--brand, #2563eb) 5%, var(--panel, #fff));
  color: var(--muted, #6b7280);
  font-size: 12px;
  line-height: 1.6;
}
.review-safety-note p {
  margin: 0;
}
.review-safety-icon {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  margin-top: 1px;
  border-radius: 50%;
  background: var(--brand, #2563eb);
  color: #fff;
  font-size: 11px;
  font-weight: 700;
}
.review-video-card {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.review-video-head {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.review-video-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.review-video-title h2 {
  margin: 0;
  font-size: 16px;
  overflow-wrap: anywhere;
}
.review-index {
  padding: 2px 8px;
  border-radius: 6px;
  background: color-mix(in srgb, var(--brand, #2563eb) 10%, transparent);
  color: var(--brand, #2563eb);
  font-size: 11px;
  font-weight: 700;
}
.review-video-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  color: var(--muted, #6b7280);
  font-size: 12px;
}
.review-player-wrap {
  display: flex;
  justify-content: center;
  border-radius: 14px;
  background: #0b1020;
  padding: 12px;
  overflow: hidden;
}
.review-player {
  display: block;
  width: 100%;
  max-height: 70vh;
  border-radius: 10px;
  background: #000;
}
.review-alert-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  border-radius: 10px;
  background: #fffbeb;
  color: #92400e;
  font-size: 12px;
  line-height: 1.55;
}
.review-alert-row {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  margin: 0;
}
.review-alert-row .el-icon {
  flex: none;
  margin-top: 2px;
}
.review-alert-row.danger {
  color: #b91c1c;
}
.review-check-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
}
.review-check-item {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
}
.review-check-item.ok {
  color: #15803d;
}
.review-check-item.bad {
  color: #b91c1c;
}
.review-scenes {
  border-top: 1px dashed var(--border, #e5e7eb);
  padding-top: 12px;
}
.review-scenes h3 {
  margin: 0 0 8px;
  font-size: 13px;
}
.review-scene-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.review-scene-item {
  padding: 10px 12px;
  border: 1px solid var(--border-muted, #eef0f3);
  border-radius: 10px;
  background: var(--app-bg, #f8f9fb);
  font-size: 12px;
  line-height: 1.55;
}
.review-scene-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
  color: var(--muted, #6b7280);
  font-size: 11px;
}
.review-scene-head strong {
  color: var(--text, #1f2328);
  font-size: 12px;
}
.review-scene-title {
  margin: 0;
  font-size: 13px;
  font-weight: 650;
  overflow-wrap: anywhere;
}
.review-scene-sub,
.review-scene-vo {
  margin: 3px 0 0;
  color: var(--muted, #6b7280);
  overflow-wrap: anywhere;
}
.review-card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}
.review-card-head h2 {
  margin: 0 0 4px;
  font-size: 16px;
}
.review-card-head p {
  margin: 0;
  color: var(--muted, #6b7280);
  font-size: 12px;
  line-height: 1.55;
}
.review-feedback-count {
  flex: none;
  padding: 3px 9px;
  border-radius: 999px;
  background: var(--app-bg, #f5f6f8);
  color: var(--muted, #6b7280);
  font-size: 11.5px;
}
.review-feedback-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.review-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12px;
  color: var(--muted, #6b7280);
}
.review-feedback-actions {
  display: flex;
  justify-content: flex-end;
}
.review-error-box {
  padding: 8px 10px;
  border-radius: 10px;
  background: #fef2f2;
  color: #b91c1c;
  font-size: 12px;
  line-height: 1.55;
}
.review-feedback-list {
  margin-top: 20px;
  padding-top: 16px;
  border-top: 1px solid var(--border, #e5e7eb);
}
.review-feedback-list h3 {
  margin: 0 0 10px;
  font-size: 13px;
}
.review-feedback-empty {
  color: var(--muted, #6b7280);
  font-size: 12.5px;
  padding: 10px 0;
}
.review-feedback-item {
  padding: 10px 12px;
  border: 1px solid var(--border-muted, #eef0f3);
  border-radius: 10px;
  background: var(--app-bg, #f8f9fb);
}
.review-feedback-item + .review-feedback-item {
  margin-top: 8px;
}
.review-feedback-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
}
.review-feedback-time {
  color: var(--muted, #6b7280);
  font-size: 11px;
}
.review-feedback-text {
  margin: 6px 0 0;
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.review-footnote {
  margin: 4px 0 0;
  text-align: center;
  color: var(--muted, #6b7280);
  font-size: 11.5px;
  line-height: 1.6;
}
.review-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  color: var(--muted, #6b7280);
  font-size: 13px;
  padding: 40px 22px;
}
.review-lock-icon {
  font-size: 26px;
  margin-bottom: 10px;
}
.review-error-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 38px;
  height: 38px;
  margin-bottom: 12px;
  border-radius: 50%;
  background: #fee2e2;
  color: #dc2626;
  font-size: 18px;
  font-weight: 700;
}
.review-error-title {
  margin: 0 0 6px;
  font-size: 16px;
  font-weight: 600;
  color: var(--text, #1f2328);
}
.review-error-text {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
}
.review-error-hint {
  max-width: 440px;
  margin: 8px 0 0;
  font-size: 12px;
  line-height: 1.65;
}
.review-password-form {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 10px;
  width: 100%;
  max-width: 420px;
  margin-top: 18px;
}
.review-password-form .el-input {
  flex: 1 1 220px;
}
.review-password-error {
  margin: 10px 0 0;
  color: #dc2626;
  font-size: 12px;
}
.review-skeleton {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.review-skeleton-line,
.review-skeleton-card {
  border-radius: 12px;
  background: linear-gradient(90deg, #eef0f3 25%, #f7f8fa 37%, #eef0f3 63%);
  background-size: 400% 100%;
  animation: review-shimmer 1.4s ease infinite;
}
.review-skeleton-line {
  height: 16px;
}
.review-skeleton-line.w40 {
  width: 40%;
}
.review-skeleton-line.w68 {
  width: 68%;
}
.review-skeleton-card {
  height: 180px;
}
.review-skeleton-card:first-of-type {
  height: 320px;
}
@keyframes review-shimmer {
  0% {
    background-position: 100% 50%;
  }
  100% {
    background-position: 0 50%;
  }
}
@media (max-width: 640px) {
  .review-top-inner {
    padding: 0 12px;
  }
  .review-main {
    padding: 20px 12px 56px;
  }
  .review-hero h1 {
    font-size: 21px;
  }
  .review-card {
    padding: 16px 14px;
    border-radius: 14px;
  }
  .review-player-wrap {
    padding: 6px;
  }
  .review-card-head {
    flex-direction: column;
  }
}
</style>