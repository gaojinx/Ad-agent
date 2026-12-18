<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

import { ArrowLeft, ArrowRight, Close } from '@element-plus/icons-vue'

interface TourStep {
  title: string
  body: string
  /** 依次尝试的目标选择器，命中第一个可见元素作为高亮锚点；为空则居中展示 */
  targets: string[]
  tags?: string[]
}

const emit = defineEmits<{ (e: 'close'): void }>()

const steps: TourStep[] = [
  {
    title: '欢迎使用 Ad Agent',
    body: '面向短视频投放的数据分析助手。接下来 4 步、约 20 秒，带你认识最常用的入口。',
    targets: [],
    tags: ['智能问数', '数据看板', '定时任务', '技能与知识库'],
  },
  {
    title: '从这里切换功能',
    body: '左侧导航可以进入智能问数、数据看板、定时任务和技能，管理员还会看到评估报告、知识库等入口。手机上点左上角的菜单按钮打开。',
    targets: ['[data-tour="nav-menu"]', '[data-tour="header-menu"]'],
  },
  {
    title: '直接提问，或点示例开始',
    body: '在输入框里用一句话描述你想看的数据，也可以直接点欢迎卡上的示例。支持上传表格、引用技能与指标，每次回答都会校验 SQL 并附带链路追踪。',
    targets: ['[data-tour="chat-composer"]', '[data-tour="nav-chat"]'],
  },
  {
    title: '通知、用量与账号都在右上角',
    body: '右上角可以切换主题、查看通知和近 7 天用量；登录后点账号头像还能修改密码或退出登录。',
    targets: ['[data-tour="header-status"]'],
  },
]

const index = ref(0)
const targetRect = ref<{ top: number; left: number; width: number; height: number } | null>(null)
const cardStyle = ref<{ left: number; top: number }>({ left: 0, top: 0 })
const positioned = ref(false)
const cardRef = ref<HTMLElement | null>(null)
const nextBtnRef = ref<HTMLButtonElement | null>(null)

const current = computed(() => steps[index.value] ?? steps[0])
const isLast = computed(() => index.value === steps.length - 1)
const hole = computed(() => {
  const rect = targetRect.value
  if (!rect) return null
  const pad = 6
  const vw = window.innerWidth
  const vh = window.innerHeight
  const x = Math.max(0, rect.left - pad)
  const y = Math.max(0, rect.top - pad)
  const right = Math.min(vw, rect.left + rect.width + pad)
  const bottom = Math.min(vh, rect.top + rect.height + pad)
  return { x, y, width: Math.max(0, right - x), height: Math.max(0, bottom - y) }
})

let previousFocus: HTMLElement | null = null
let previousBodyOverflow = ''
let resizeObserver: ResizeObserver | null = null
let rafId = 0

function isElementVisible(el: HTMLElement): boolean {
  if (!el.isConnected) return false
  const style = window.getComputedStyle(el)
  if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) {
    return false
  }
  const rect = el.getBoundingClientRect()
  // 移动端侧栏抽屉关闭时只是移到屏幕外，仍算 displayed，需按视口相交判断为不可见
  return (
    rect.width > 4 &&
    rect.height > 4 &&
    rect.right > 0 &&
    rect.left < window.innerWidth &&
    rect.bottom > 0 &&
    rect.top < window.innerHeight
  )
}

function findTarget(step: TourStep): HTMLElement | null {
  for (const selector of step.targets) {
    const el = document.querySelector<HTMLElement>(selector)
    if (el && isElementVisible(el)) return el
  }
  return null
}

function clamp(value: number, min: number, max: number): number {
  if (max < min) return min
  return Math.min(Math.max(value, min), max)
}

async function updatePosition(): Promise<void> {
  const step = current.value
  const el = findTarget(step)
  let rect: { top: number; left: number; width: number; height: number } | null = null
  if (el) {
    const elRect = el.getBoundingClientRect()
    // 目标完全滚出视口时不强行高亮，退回居中卡片说明，避免指引指向屏幕外
    if (elRect.bottom > 0 && elRect.top < window.innerHeight && elRect.right > 0 && elRect.left < window.innerWidth) {
      rect = { top: elRect.top, left: elRect.left, width: elRect.width, height: elRect.height }
    }
  }
  targetRect.value = rect

  await nextTick()
  const card = cardRef.value
  if (!card) return
  const vw = window.innerWidth
  const vh = window.innerHeight
  const margin = 12
  const gap = 14
  const cw = card.offsetWidth
  const ch = card.offsetHeight
  let left = (vw - cw) / 2
  let top = (vh - ch) / 2

  if (rect) {
    const spaceBelow = vh - (rect.top + rect.height) - gap - margin
    const spaceAbove = rect.top - gap - margin
    const spaceRight = vw - (rect.left + rect.width) - gap - margin
    const spaceLeft = rect.left - gap - margin
    const tallTarget = rect.height > rect.width * 0.7

    if (tallTarget && spaceRight >= cw) {
      // 侧栏这类纵向长条：优先放在右侧，垂直居中
      left = rect.left + rect.width + gap
      top = clamp(rect.top + rect.height / 2 - ch / 2, margin, vh - ch - margin)
    } else if (!tallTarget && spaceBelow >= ch) {
      left = clamp(rect.left + rect.width / 2 - cw / 2, margin, vw - cw - margin)
      top = rect.top + rect.height + gap
    } else if (spaceAbove >= ch) {
      left = clamp(rect.left + rect.width / 2 - cw / 2, margin, vw - cw - margin)
      top = rect.top - gap - ch
    } else if (spaceRight >= cw) {
      left = rect.left + rect.width + gap
      top = clamp(rect.top + rect.height / 2 - ch / 2, margin, vh - ch - margin)
    } else if (spaceLeft >= cw) {
      left = rect.left - gap - cw
      top = clamp(rect.top + rect.height / 2 - ch / 2, margin, vh - ch - margin)
    } else {
      // 四周都放不下时贴边展示，卡片自身限制最大高度可滚动
      left = clamp(rect.left + rect.width / 2 - cw / 2, margin, vw - cw - margin)
      top = clamp(spaceBelow > spaceAbove ? rect.top + rect.height + gap : rect.top - gap - ch, margin, vh - ch - margin)
    }
  }

  left = clamp(left, margin, vw - cw - margin)
  top = clamp(top, margin, vh - ch - margin)
  cardStyle.value = { left: Math.round(left), top: Math.round(top) }
  positioned.value = true
}

function scheduleUpdate(): void {
  window.cancelAnimationFrame(rafId)
  rafId = window.requestAnimationFrame(() => {
    void updatePosition()
  })
}

async function goTo(nextIndex: number): Promise<void> {
  if (nextIndex < 0 || nextIndex >= steps.length) return
  index.value = nextIndex
  positioned.value = false
  targetRect.value = null
  await nextTick()
  await updatePosition()
  cardRef.value?.focus({ preventScroll: true })
}

function goNext(): void {
  if (isLast.value) {
    emit('close')
    return
  }
  void goTo(index.value + 1)
}

function goPrev(): void {
  if (index.value > 0) void goTo(index.value - 1)
}

function skip(): void {
  emit('close')
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    skip()
    return
  }
  if (event.key === 'ArrowRight') {
    event.preventDefault()
    goNext()
    return
  }
  if (event.key === 'ArrowLeft') {
    event.preventDefault()
    goPrev()
    return
  }
  if (event.key === 'Tab') {
    const card = cardRef.value
    if (!card) return
    const focusable = Array.from(
      card.querySelectorAll<HTMLElement>('button:not([disabled]), [href], [tabindex]:not([tabindex="-1"])'),
    ).filter((el) => isElementVisible(el))
    if (!focusable.length) return
    const first = focusable[0]
    const last = focusable[focusable.length - 1]
    const active = document.activeElement as HTMLElement | null
    if (event.shiftKey) {
      if (active === first || active === card || !card.contains(active)) {
        event.preventDefault()
        last.focus()
      }
    } else if (active === last) {
      event.preventDefault()
      first.focus()
    }
  }
}

onMounted(() => {
  previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
  previousBodyOverflow = document.body.style.overflow
  document.body.style.overflow = 'hidden'
  window.addEventListener('keydown', onKeydown)
  window.addEventListener('resize', scheduleUpdate)
  window.addEventListener('scroll', scheduleUpdate, true)
  if (typeof ResizeObserver !== 'undefined' && cardRef.value) {
    resizeObserver = new ResizeObserver(scheduleUpdate)
    resizeObserver.observe(cardRef.value)
  }
  void nextTick(() => {
    void updatePosition()
    cardRef.value?.focus({ preventScroll: true })
  })
})

onBeforeUnmount(() => {
  window.cancelAnimationFrame(rafId)
  window.removeEventListener('keydown', onKeydown)
  window.removeEventListener('resize', scheduleUpdate)
  window.removeEventListener('scroll', scheduleUpdate, true)
  resizeObserver?.disconnect()
  document.body.style.overflow = previousBodyOverflow
  if (previousFocus && previousFocus.isConnected) previousFocus.focus({ preventScroll: true })
})
</script>

<template>
  <div class="onboarding-root" role="dialog" aria-modal="true" aria-labelledby="onboarding-title">
    <svg class="tour-mask" aria-hidden="true">
      <defs>
        <mask id="onboarding-mask">
          <rect width="100%" height="100%" fill="white" />
          <rect
            v-if="hole"
            :x="hole.x"
            :y="hole.y"
            :width="hole.width"
            :height="hole.height"
            rx="12"
            fill="black"
          />
        </mask>
      </defs>
      <rect width="100%" height="100%" fill="rgba(8, 12, 18, 0.6)" mask="url(#onboarding-mask)" />
    </svg>

    <div
      v-if="hole"
      class="tour-spotlight"
      :style="{
        left: `${hole.x}px`,
        top: `${hole.y}px`,
        width: `${hole.width}px`,
        height: `${hole.height}px`,
      }"
      aria-hidden="true"
    />

    <section
      ref="cardRef"
      class="tour-card"
      :class="{ positioned }"
      :style="{ left: `${cardStyle.left}px`, top: `${cardStyle.top}px` }"
      tabindex="-1"
      aria-describedby="onboarding-body"
    >
      <header class="tour-top">
        <div class="tour-progress" aria-hidden="true">
          <span v-for="(step, i) in steps" :key="step.title" :class="{ active: i <= index }" />
        </div>
        <span class="tour-counter">{{ index + 1 }} / {{ steps.length }}</span>
        <button type="button" class="tour-close" aria-label="跳过新手指引" title="跳过" @click="skip">
          <el-icon :size="15"><Close /></el-icon>
        </button>
      </header>

      <h2 id="onboarding-title" class="tour-title">{{ current.title }}</h2>
      <p id="onboarding-body" class="tour-body">{{ current.body }}</p>
      <div v-if="current.tags?.length" class="tour-tags">
        <span v-for="tag in current.tags" :key="tag">{{ tag }}</span>
      </div>

      <footer class="tour-footer">
        <button type="button" class="tour-skip" @click="skip">跳过指引</button>
        <div class="tour-actions">
          <button v-if="index > 0" type="button" class="tour-btn ghost" @click="goPrev">
            <el-icon :size="13"><ArrowLeft /></el-icon>
            上一步
          </button>
          <button
            ref="nextBtnRef"
            type="button"
            class="tour-btn primary"
            @click="goNext"
          >
            {{ isLast ? '开始使用' : '下一步' }}
            <el-icon v-if="!isLast" :size="13"><ArrowRight /></el-icon>
          </button>
        </div>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.onboarding-root {
  position: fixed;
  inset: 0;
  z-index: 4000;
  color: var(--text);
}

.tour-mask {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: auto;
}

.tour-spotlight {
  position: absolute;
  border: 2px solid var(--brand);
  border-radius: 12px;
  box-shadow: 0 0 0 3px rgba(68, 147, 248, 0.22);
  pointer-events: none;
  transition:
    left 0.18s ease,
    top 0.18s ease,
    width 0.18s ease,
    height 0.18s ease;
}

.tour-card {
  position: fixed;
  z-index: 1;
  width: min(380px, calc(100vw - 24px));
  max-height: calc(100vh - 24px);
  overflow-y: auto;
  padding: 16px 18px 14px;
  border: 1px solid var(--border);
  border-radius: 16px;
  background: var(--panel);
  box-shadow: 0 20px 60px rgba(0, 0, 0, 0.38);
  corner-shape: squircle;
  transition: opacity 0.16s ease;
}

.tour-card:not(.positioned) {
  visibility: hidden;
  opacity: 0;
}

.tour-card:focus {
  outline: none;
}

.tour-top {
  display: flex;
  align-items: center;
  gap: 10px;
}

.tour-progress {
  display: flex;
  flex: 1;
  align-items: center;
  gap: 4px;
}

.tour-progress span {
  height: 4px;
  flex: 1;
  border-radius: 999px;
  background: var(--border-muted);
  transition: background-color 0.2s ease;
}

.tour-progress span.active {
  background: var(--brand);
}

.tour-counter {
  flex: none;
  color: var(--muted);
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
}

.tour-close {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  padding: 0;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}

.tour-close:hover {
  background: var(--hover-bg);
  color: var(--text);
}

.tour-title {
  margin: 14px 0 0;
  color: var(--text);
  font-size: 17px;
  font-weight: 700;
  line-height: 1.4;
}

.tour-body {
  margin: 8px 0 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.7;
}

.tour-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 12px;
}

.tour-tags span {
  padding: 4px 9px;
  border: 1px solid var(--border-muted);
  border-radius: 999px;
  background: var(--app-bg);
  color: var(--text);
  font-size: 12px;
  line-height: 1.4;
}

.tour-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--border-muted);
}

.tour-skip {
  padding: 4px 2px;
  border: none;
  background: transparent;
  color: var(--muted);
  font-size: 12.5px;
  cursor: pointer;
}

.tour-skip:hover {
  color: var(--text);
}

.tour-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.tour-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-height: 34px;
  padding: 6px 13px;
  border: 1px solid transparent;
  border-radius: 9px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}

.tour-btn.ghost {
  border-color: var(--border);
  background: transparent;
  color: var(--text);
}

.tour-btn.ghost:hover {
  background: var(--hover-bg);
}

.tour-btn.primary {
  background: var(--brand);
  color: #fff;
}

.tour-btn.primary:hover {
  filter: brightness(1.08);
}

.tour-btn:focus-visible,
.tour-close:focus-visible,
.tour-skip:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 2px;
}

@media (max-width: 480px) {
  .tour-card {
    padding: 14px 14px 12px;
    border-radius: 14px;
  }

  .tour-title {
    margin-top: 12px;
    font-size: 16px;
  }

  .tour-footer {
    margin-top: 14px;
    padding-top: 10px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .tour-spotlight,
  .tour-card,
  .tour-progress span {
    transition: none;
  }
}
</style>