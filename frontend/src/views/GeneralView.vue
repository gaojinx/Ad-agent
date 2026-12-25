<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { ChatDotRound, Reading, Refresh, Setting } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import { useCapsuleIndicator } from '@/composables/useCapsuleIndicator'
import {
  usePreferencesStore,
  type SendKeyPreference,
  type TableDensityPreference,
} from '@/stores/preferences'
import { LANDING_PAGES, landingPath, type LandingPageKey } from '@/utils/landing'

const preferences = usePreferencesStore()

/* ---------- 发送方式：Enter 发送 / Ctrl + Enter 发送（与输入框「回答模式」同款胶囊滑块） ---------- */
const SEND_KEYS: { value: SendKeyPreference; label: string; hint: string }[] = [
  { value: 'enter', label: 'Enter 发送', hint: '单独按 Enter 发送，Ctrl / Cmd + Enter 换行' },
  { value: 'ctrl_enter', label: 'Ctrl + Enter 发送', hint: 'Enter 换行，Ctrl / Cmd + Enter 发送' },
]

const sendKey = computed<SendKeyPreference>({
  get: () => (preferences.prefs.send_key === 'ctrl_enter' ? 'ctrl_enter' : 'enter'),
  set: (value) => preferences.set({ send_key: value }),
})

const sendKeyCapsule = ref<HTMLElement | null>(null)
const {
  indicator: sendKeyIndicator,
  pulse: sendKeyPulse,
  measure: measureSendKeyIndicator,
  pulseIndicator: pulseSendKeyIndicator,
  observe: observeSendKeyIndicator,
} = useCapsuleIndicator(sendKeyCapsule, '.general-mode-btn.active')

const sendKeyHint = computed(
  () => SEND_KEYS.find((item) => item.value === sendKey.value)?.hint ?? '',
)

function selectSendKey(value: SendKeyPreference): void {
  if (sendKey.value === value) return
  sendKey.value = value
  void nextTick(() => {
    measureSendKeyIndicator()
    pulseSendKeyIndicator()
  })
}

function measureAllIndicators(): void {
  measureSendKeyIndicator()
  measureDefaultPageIndicator()
  measureDensityIndicator()
}

onMounted(() => {
  void nextTick(() => {
    measureSendKeyIndicator()
    observeSendKeyIndicator()
    measureDefaultPageIndicator()
    observeDefaultPageIndicator()
    measureDensityIndicator()
    observeDensityIndicator()
  })
  window.addEventListener('resize', measureAllIndicators)
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', measureAllIndicators)
})

watch(
  () => preferences.prefs.send_key,
  () => void nextTick(() => measureSendKeyIndicator()),
)

watch(
  () => preferences.prefs.default_page,
  () => void nextTick(() => measureDefaultPageIndicator()),
)

watch(
  () => preferences.prefs.table_density,
  () => void nextTick(() => measureDensityIndicator()),
)

/* ---------- 对话与阅读习惯（布尔开关，改动即保存） ---------- */
const autoScroll = computed({
  get: () => preferences.prefs.auto_scroll !== false,
  set: (value: boolean) => preferences.set({ auto_scroll: value }),
})

const reasoningExpanded = computed({
  get: () => preferences.prefs.reasoning_expanded === true,
  set: (value: boolean) => preferences.set({ reasoning_expanded: value }),
})

/* ---------- 默认首页：登录后优先打开哪个页面 ---------- */
const defaultPages = LANDING_PAGES

const defaultPage = computed<LandingPageKey>({
  get: () => {
    const saved = preferences.prefs.default_page
    return defaultPages.some((item) => item.value === saved) ? (saved as LandingPageKey) : 'chat'
  },
  set: (value) => preferences.set({ default_page: value }),
})

const defaultPagePath = computed(() => landingPath(defaultPage.value))

const defaultPageCapsule = ref<HTMLElement | null>(null)
const {
  indicator: defaultPageIndicator,
  pulse: defaultPagePulse,
  measure: measureDefaultPageIndicator,
  pulseIndicator: pulseDefaultPageIndicator,
  observe: observeDefaultPageIndicator,
} = useCapsuleIndicator(defaultPageCapsule, '.general-page-btn.active')

function selectDefaultPage(value: LandingPageKey): void {
  if (defaultPage.value === value) return
  defaultPage.value = value
  void nextTick(() => {
    measureDefaultPageIndicator()
    pulseDefaultPageIndicator()
  })
}

/* ---------- 数据表格显示（问数结果 / 看板明细统一口径） ---------- */
const TABLE_PAGE_SIZES = [20, 50, 100]
const TABLE_DENSITIES: Array<{ value: TableDensityPreference; label: string; hint: string }> = [
  { value: 'comfortable', label: '舒适', hint: '行高适中，阅读更轻松' },
  { value: 'compact', label: '紧凑', hint: '缩小行高，每屏展示更多行' },
]

const tablePageSize = computed<number>({
  get: () => {
    const saved = Number(preferences.prefs.table_page_size)
    return TABLE_PAGE_SIZES.includes(saved) ? saved : 50
  },
  set: (value: number) => preferences.set({ table_page_size: value }),
})

const tableDensity = computed<TableDensityPreference>({
  get: () => (preferences.prefs.table_density === 'compact' ? 'compact' : 'comfortable'),
  set: (value: TableDensityPreference) => preferences.set({ table_density: value }),
})

const densityCapsule = ref<HTMLElement | null>(null)
const {
  indicator: densityIndicator,
  pulse: densityPulse,
  measure: measureDensityIndicator,
  pulseIndicator: pulseDensityIndicator,
  observe: observeDensityIndicator,
} = useCapsuleIndicator(densityCapsule, '.general-density-btn.active')

function selectTableDensity(value: TableDensityPreference): void {
  if (tableDensity.value === value) return
  tableDensity.value = value
  void nextTick(() => {
    measureDensityIndicator()
    pulseDensityIndicator()
  })
}

/* ---------- 思考与核对行 ---------- */
const showTraceRows = computed({
  get: () => preferences.prefs.show_trace_rows !== false,
  set: (value: boolean) => preferences.set({ show_trace_rows: value }),
})

/* ---------- 动效 ---------- */
const reducedMotion = computed({
  get: () => preferences.prefs.reduced_motion === true,
  set: (value: boolean) => preferences.set({ reduced_motion: value }),
})

const systemReducedMotion = computed(
  () =>
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches,
)

/* ---------- 界面布局 ---------- */
const siderCollapsed = computed({
  get: () => Boolean(preferences.prefs.sider_collapsed),
  set: (value: boolean) => preferences.set({ sider_collapsed: value }),
})

/* ---------- 引导与默认值 ---------- */
function replayOnboarding(): void {
  window.dispatchEvent(new CustomEvent('ad-agent:start-onboarding'))
  ElMessage.success('已重新打开新手引导')
}

function restoreDefaults(): void {
  preferences.set({
    send_key: 'enter',
    auto_scroll: true,
    reasoning_expanded: false,
    default_page: 'chat',
    table_page_size: 50,
    table_density: 'comfortable',
    show_trace_rows: true,
    reduced_motion: false,
    sider_collapsed: false,
  })
  void nextTick(() => {
    measureAllIndicators()
    pulseSendKeyIndicator()
    pulseDefaultPageIndicator()
    pulseDensityIndicator()
  })
  ElMessage.success('已恢复通用设置默认值')
}
</script>

<template>
  <div class="settings-view">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>通用设置</h1>
          <p>输入与阅读习惯，按账号保存，改动立即生效。</p>
        </div>
        <div class="page-actions">
          <el-button :icon="Refresh" @click="restoreDefaults">恢复默认</el-button>
        </div>
      </header>

      <section class="settings-card general-card">
        <div class="settings-card-head">
          <h2>输入与发送</h2>
          <span class="muted">影响智能问数输入框的发送快捷键</span>
        </div>

        <div class="general-row">
          <div class="general-row-main">
            <strong class="general-row-title">
              <el-icon :size="15"><ChatDotRound /></el-icon>
              发送方式
            </strong>
            <span class="general-row-desc">{{ sendKeyHint }}</span>
          </div>
          <div ref="sendKeyCapsule" class="general-capsule" role="group" aria-label="发送方式">
            <span
              class="general-indicator"
              :class="{ ready: sendKeyIndicator.ready, moving: sendKeyPulse }"
              aria-hidden="true"
              :style="{
                width: `${sendKeyIndicator.width}px`,
                height: `${sendKeyIndicator.height}px`,
                transform: `translate(${sendKeyIndicator.left}px, ${sendKeyIndicator.top}px)`,
              }"
            ></span>
            <button
              v-for="item in SEND_KEYS"
              :key="item.value"
              type="button"
              class="general-mode-btn"
              :class="{ active: sendKey === item.value }"
              :aria-pressed="sendKey === item.value"
              @click="selectSendKey(item.value)"
            >
              <span class="general-mode-label">{{ item.label }}</span>
            </button>
          </div>
        </div>
      </section>

      <section class="settings-card general-card">
        <div class="settings-card-head">
          <h2>对话阅读</h2>
          <span class="muted">回答展示与滚动行为</span>
        </div>

        <div class="general-row">
          <div class="general-row-main">
            <strong class="general-row-title">回答时自动滚动到底部</strong>
            <span class="general-row-desc">生成过程中自动跟随最新内容；关闭后停留在当前位置，可手动点「回到最新」</span>
          </div>
          <el-switch v-model="autoScroll" aria-label="回答时自动滚动到底部" />
        </div>

        <div class="general-row">
          <div class="general-row-main">
            <strong class="general-row-title">默认展开思考过程</strong>
            <span class="general-row-desc">开启后「已深度思考」区块默认展开完整内容，无需逐条点击展开</span>
          </div>
          <el-switch v-model="reasoningExpanded" aria-label="默认展开思考过程" />
        </div>

        <div class="general-row">
          <div class="general-row-main">
            <strong class="general-row-title">显示「数据核对」明细行</strong>
            <span class="general-row-desc">回答结果上方自动列出前 5 行关键数据，点击可定位到表格；关闭后只保留完整结果表</span>
          </div>
          <el-switch v-model="showTraceRows" aria-label="显示数据核对明细行" />
        </div>
      </section>

      <section class="settings-card general-card">
        <div class="settings-card-head">
          <h2>默认首页</h2>
          <span class="muted">登录后与点击「回到首页」时优先打开的页面</span>
        </div>

        <div class="general-row">
          <div class="general-row-main">
            <strong class="general-row-title">打开系统后进入的页面</strong>
            <span class="general-row-desc">
              当前默认进入「{{ defaultPages.find((item) => item.value === defaultPage)?.label || '智能问数' }}」；带跳转参数的链接仍按参数打开
            </span>
          </div>
          <div ref="defaultPageCapsule" class="general-capsule general-capsule-wrap" role="group" aria-label="默认首页">
            <span
              class="general-indicator"
              :class="{ ready: defaultPageIndicator.ready, moving: defaultPagePulse }"
              aria-hidden="true"
              :style="{
                width: `${defaultPageIndicator.width}px`,
                height: `${defaultPageIndicator.height}px`,
                transform: `translate(${defaultPageIndicator.left}px, ${defaultPageIndicator.top}px)`,
              }"
            ></span>
            <button
              v-for="item in defaultPages"
              :key="item.value"
              type="button"
              class="general-page-btn"
              :class="{ active: defaultPage === item.value }"
              :aria-pressed="defaultPage === item.value"
              :title="item.hint"
              @click="selectDefaultPage(item.value)"
            >
              <span class="general-page-label">{{ item.label }}</span>
            </button>
          </div>
        </div>

        <div class="general-row">
          <div class="general-row-main">
            <strong class="general-row-title">默认地址预览</strong>
            <span class="general-row-desc">登录成功后自动跳转到 <code class="general-code">{{ defaultPagePath }}</code></span>
          </div>
          <el-tag size="small" effect="plain">{{ defaultPagePath }}</el-tag>
        </div>
      </section>

      <section class="settings-card general-card">
        <div class="settings-card-head">
          <h2>数据表格</h2>
          <span class="muted">问数结果表格每页行数与行间距</span>
        </div>

        <div class="general-row">
          <div class="general-row-main">
            <strong class="general-row-title">每页显示行数</strong>
            <span class="general-row-desc">结果超过 50 行才会分页；修改后新查询结果按新行数分页</span>
          </div>
          <el-select v-model="tablePageSize" size="small" class="general-select" aria-label="表格每页行数">
            <el-option v-for="size in TABLE_PAGE_SIZES" :key="size" :value="size" :label="`${size} 行 / 页`" />
          </el-select>
        </div>

        <div class="general-row">
          <div class="general-row-main">
            <strong class="general-row-title">表格密度</strong>
            <span class="general-row-desc">{{ TABLE_DENSITIES.find((item) => item.value === tableDensity)?.hint }}</span>
          </div>
          <div ref="densityCapsule" class="general-capsule" role="group" aria-label="表格密度">
            <span
              class="general-indicator"
              :class="{ ready: densityIndicator.ready, moving: densityPulse }"
              aria-hidden="true"
              :style="{
                width: `${densityIndicator.width}px`,
                height: `${densityIndicator.height}px`,
                transform: `translate(${densityIndicator.left}px, ${densityIndicator.top}px)`,
              }"
            ></span>
            <button
              v-for="item in TABLE_DENSITIES"
              :key="item.value"
              type="button"
              class="general-density-btn"
              :class="{ active: tableDensity === item.value }"
              :aria-pressed="tableDensity === item.value"
              :title="item.hint"
              @click="selectTableDensity(item.value)"
            >
              <span class="general-density-label">{{ item.label }}</span>
            </button>
          </div>
        </div>
      </section>

      <section class="settings-card general-card">
        <div class="settings-card-head">
          <h2>动效</h2>
          <span class="muted">界面过渡与动画</span>
        </div>

        <div class="general-row">
          <div class="general-row-main">
            <strong class="general-row-title">减少动画</strong>
            <span class="general-row-desc">
              关闭全站过渡与脉冲动效，适合低配电脑或不喜欢动效的场景{{ systemReducedMotion ? '；系统已开启减少动画' : '' }}
            </span>
          </div>
          <el-switch v-model="reducedMotion" aria-label="减少动画" />
        </div>
      </section>

      <section class="settings-card general-card">
        <div class="settings-card-head">
          <h2>界面布局</h2>
          <span class="muted">侧栏默认状态</span>
        </div>

        <div class="general-row">
          <div class="general-row-main">
            <strong class="general-row-title">折叠左侧导航栏</strong>
            <span class="general-row-desc">开启后进入页面默认收起侧栏，只保留图标；也可随时点侧栏顶部按钮展开</span>
          </div>
          <el-switch v-model="siderCollapsed" aria-label="折叠左侧导航栏" />
        </div>
      </section>

      <section class="settings-card general-card">
        <div class="settings-card-head">
          <h2>引导与帮助</h2>
          <span class="muted">重新查看产品操作引导</span>
        </div>

        <div class="general-row">
          <div class="general-row-main">
            <strong class="general-row-title">
              <el-icon :size="15"><Reading /></el-icon>
              新手引导
            </strong>
            <span class="general-row-desc">再次播放侧栏、输入框与看板的分步介绍</span>
          </div>
          <el-button :icon="Setting" @click="replayOnboarding">重新查看新手引导</el-button>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.general-card + .general-card {
  margin-top: 14px;
}

.general-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 0;
  border-top: 1px solid var(--border-muted);
}

.settings-card-head + .general-row {
  border-top: none;
  padding-top: 10px;
}

.general-row-main {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.general-row-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13.5px;
  font-weight: 600;
}

.general-row-title .el-icon {
  color: var(--muted);
}

.general-row-desc {
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.55;
}

/* 发送方式胶囊：与输入框「回答模式」、设置中心页签同款滑块动效 */
.general-capsule {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  flex: none;
  padding: 2px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: color-mix(in srgb, var(--muted) 8%, transparent);
}

.general-indicator {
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

.general-indicator.ready {
  opacity: 1;
  transition:
    transform 0.42s cubic-bezier(0.3, 1.45, 0.45, 1),
    width 0.36s cubic-bezier(0.3, 1.45, 0.45, 1),
    opacity 0.16s ease;
}

.general-indicator.ready.moving {
  animation: general-indicator-stretch 0.42s cubic-bezier(0.3, 1.2, 0.4, 1);
}

@keyframes general-indicator-stretch {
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

.general-mode-btn,
.general-page-btn,
.general-density-btn {
  position: relative;
  z-index: 1;
  padding: 6px 12px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
  transition: color 0.22s ease;
}

.general-mode-btn:hover,
.general-page-btn:hover,
.general-density-btn:hover {
  color: var(--text);
}

.general-mode-btn.active,
.general-page-btn.active,
.general-density-btn.active {
  color: var(--brand);
  font-weight: 500;
}

.general-mode-label,
.general-page-label,
.general-density-label {
  display: inline-block;
  transform-origin: center;
}

.general-mode-btn.active .general-mode-label,
.general-page-btn.active .general-page-label,
.general-density-btn.active .general-density-label {
  animation: general-label-pop 0.38s cubic-bezier(0.34, 1.56, 0.64, 1);
}

@keyframes general-label-pop {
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

:global(html.reduce-motion) .general-indicator.ready {
  transition: opacity 0.12s ease;
}

:global(html.reduce-motion) .general-indicator.ready.moving,
:global(html.reduce-motion) .general-mode-btn.active .general-mode-label,
:global(html.reduce-motion) .general-page-btn.active .general-page-label,
:global(html.reduce-motion) .general-density-btn.active .general-density-label {
  animation: none;
}

@media (prefers-reduced-motion: reduce) {
  .general-indicator.ready {
    transition: opacity 0.12s ease;
  }

  .general-indicator.ready.moving,
  .general-mode-btn.active .general-mode-label,
  .general-page-btn.active .general-page-label,
  .general-density-btn.active .general-density-label {
    animation: none;
  }
}

.general-capsule-wrap {
  flex-wrap: wrap;
  max-width: 100%;
  border-radius: 16px;
}

.general-capsule-wrap .general-indicator {
  border-radius: 999px;
}

.general-select {
  width: 120px;
}

.general-code {
  padding: 1px 5px;
  border-radius: 5px;
  background: var(--hover-bg);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
}

@media (max-width: 720px) {
  .general-row {
    flex-direction: column;
    align-items: stretch;
    gap: 10px;
  }

  .general-capsule {
    align-self: flex-start;
  }
}
</style>
